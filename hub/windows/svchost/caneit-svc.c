/*
 * CANE-IT service host.
 *
 * Runs a child process as a real Windows service without any console window:
 *   caneit-svc.exe <ServiceName>
 * reads <exe dir>\services\<ServiceName>.conf (UTF-8, key=value):
 *   exe=C:\Program Files\CANE-IT\Attendance Hub\runtime\python.exe
 *   args=-I -m app.server
 *   cwd=C:\Program Files\CANE-IT\Attendance Hub\app
 *   env=CANEIT_DATA_DIR=C:\ProgramData\CANE-IT\AttendanceHub   (repeatable)
 *   stopfile=C:\ProgramData\CANE-IT\AttendanceHub\runtime\stop.request
 *   log=C:\ProgramData\CANE-IT\AttendanceHub\logs\service.log
 *
 * - The child runs with CREATE_NO_WINDOW and its stdout/stderr go to the log.
 * - If the child exits, it is restarted with backoff (2s .. 60s).
 * - On service stop, the stop file is created so the app shuts down cleanly;
 *   after 25 s the whole job (child and its children) is terminated.
 * - Grandchildren may break away from the job (needed for self-update).
 *
 *   caneit-svc.exe --console <ServiceName>   runs in the foreground (diagnostics).
 */
#define WIN32_LEAN_AND_MEAN
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>
#include <stdio.h>
#include <stdlib.h>

#define MAX_ENV 32
#define LINE_MAX_CH 4096

static wchar_t g_name[256];
static wchar_t g_exe[MAX_PATH * 2];
static wchar_t g_args[LINE_MAX_CH];
static wchar_t g_cwd[MAX_PATH * 2];
static wchar_t g_stopfile[MAX_PATH * 2];
static wchar_t g_log[MAX_PATH * 2];
static wchar_t *g_env[MAX_ENV];
static int g_env_count = 0;

static SERVICE_STATUS_HANDLE g_status_handle = NULL;
static SERVICE_STATUS g_status;
static HANDLE g_stop_event = NULL;
static HANDLE g_job = NULL;
static BOOL g_console = FALSE;

static void log_line(const wchar_t *fmt, ...) {
    wchar_t message[2048];
    va_list ap;
    va_start(ap, fmt);
    _vsnwprintf(message, 2047, fmt, ap);
    message[2047] = 0;
    va_end(ap);
    SYSTEMTIME st;
    GetLocalTime(&st);
    wchar_t line[2300];
    _snwprintf(line, 2299, L"%04d-%02d-%02d %02d:%02d:%02d [caneit-svc %ls] %ls\r\n", st.wYear, st.wMonth, st.wDay,
               st.wHour, st.wMinute, st.wSecond, g_name, message);
    line[2299] = 0;
    char utf8[7000];
    int n = WideCharToMultiByte(CP_UTF8, 0, line, -1, utf8, sizeof(utf8), NULL, NULL);
    if (n <= 1) return;
    if (g_console) fputs(utf8, stdout);
    if (!g_log[0]) return;
    HANDLE h = CreateFileW(g_log, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, NULL,
                           OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
    if (h == INVALID_HANDLE_VALUE) return;
    DWORD written;
    WriteFile(h, utf8, (DWORD)(n - 1), &written, NULL);
    CloseHandle(h);
}

static void trim(wchar_t *s) {
    size_t len = wcslen(s);
    while (len && (s[len - 1] == L'\r' || s[len - 1] == L'\n' || s[len - 1] == L' ' || s[len - 1] == L'\t')) s[--len] = 0;
    size_t start = 0;
    while (s[start] == L' ' || s[start] == L'\t') start++;
    if (start) memmove(s, s + start, (wcslen(s + start) + 1) * sizeof(wchar_t));
}

static BOOL load_config(void) {
    wchar_t path[MAX_PATH * 2];
    GetModuleFileNameW(NULL, path, MAX_PATH * 2);
    wchar_t *slash = wcsrchr(path, L'\\');
    if (slash) *(slash + 1) = 0;
    wcscat(path, L"services\\");
    wcscat(path, g_name);
    wcscat(path, L".conf");

    FILE *f = _wfopen(path, L"rb");
    if (!f) return FALSE;
    char raw[LINE_MAX_CH * 3];
    while (fgets(raw, sizeof(raw), f)) {
        char *p = raw;
        if ((unsigned char)p[0] == 0xEF && (unsigned char)p[1] == 0xBB && (unsigned char)p[2] == 0xBF) p += 3;
        wchar_t line[LINE_MAX_CH];
        /* UTF-8; NSIS FileWrite produces ANSI, so fall back to the system code page. */
        if (!MultiByteToWideChar(CP_UTF8, MB_ERR_INVALID_CHARS, p, -1, line, LINE_MAX_CH) &&
            !MultiByteToWideChar(CP_ACP, 0, p, -1, line, LINE_MAX_CH)) continue;
        trim(line);
        if (!line[0] || line[0] == L'#' || line[0] == L';') continue;
        wchar_t *eq = wcschr(line, L'=');
        if (!eq) continue;
        *eq = 0;
        wchar_t *key = line, *value = eq + 1;
        trim(key);
        trim(value);
        if (!wcscmp(key, L"exe")) wcsncpy(g_exe, value, MAX_PATH * 2 - 1);
        else if (!wcscmp(key, L"args")) wcsncpy(g_args, value, LINE_MAX_CH - 1);
        else if (!wcscmp(key, L"cwd")) wcsncpy(g_cwd, value, MAX_PATH * 2 - 1);
        else if (!wcscmp(key, L"stopfile")) wcsncpy(g_stopfile, value, MAX_PATH * 2 - 1);
        else if (!wcscmp(key, L"log")) wcsncpy(g_log, value, MAX_PATH * 2 - 1);
        else if (!wcscmp(key, L"env") && g_env_count < MAX_ENV) g_env[g_env_count++] = _wcsdup(value);
    }
    fclose(f);
    return g_exe[0] != 0;
}

static void report(DWORD state, DWORD exit_code, DWORD wait_hint) {
    static DWORD checkpoint = 1;
    if (g_console || !g_status_handle) return;
    g_status.dwServiceType = SERVICE_WIN32_OWN_PROCESS;
    g_status.dwCurrentState = state;
    g_status.dwWin32ExitCode = exit_code;
    g_status.dwWaitHint = wait_hint;
    g_status.dwControlsAccepted = (state == SERVICE_START_PENDING) ? 0 : SERVICE_ACCEPT_STOP | SERVICE_ACCEPT_SHUTDOWN;
    g_status.dwCheckPoint = (state == SERVICE_RUNNING || state == SERVICE_STOPPED) ? 0 : checkpoint++;
    SetServiceStatus(g_status_handle, &g_status);
}

static DWORD WINAPI control_handler(DWORD control, DWORD type, LPVOID data, LPVOID ctx) {
    (void)type; (void)data; (void)ctx;
    if (control == SERVICE_CONTROL_STOP || control == SERVICE_CONTROL_SHUTDOWN) {
        report(SERVICE_STOP_PENDING, NO_ERROR, 30000);
        SetEvent(g_stop_event);
        return NO_ERROR;
    }
    if (control == SERVICE_CONTROL_INTERROGATE) return NO_ERROR;
    return ERROR_CALL_NOT_IMPLEMENTED;
}

static BOOL WINAPI console_handler(DWORD type) {
    (void)type;
    SetEvent(g_stop_event);
    return TRUE;
}

/* Builds a UTF-16 environment block = current environment + configured entries. */
static wchar_t *build_environment(void) {
    wchar_t *current = GetEnvironmentStringsW();
    size_t total = 0;
    for (wchar_t *p = current; *p; p += wcslen(p) + 1) total += wcslen(p) + 1;
    for (int i = 0; i < g_env_count; i++) total += wcslen(g_env[i]) + 1;
    wchar_t *block = (wchar_t *)calloc(total + 2, sizeof(wchar_t));
    wchar_t *out = block;
    for (wchar_t *p = current; *p; p += wcslen(p) + 1) {
        BOOL overridden = FALSE;
        for (int i = 0; i < g_env_count; i++) {
            wchar_t *eq = wcschr(g_env[i], L'=');
            size_t keylen = eq ? (size_t)(eq - g_env[i]) : 0;
            if (keylen && !_wcsnicmp(p, g_env[i], keylen) && p[keylen] == L'=') overridden = TRUE;
        }
        if (overridden) continue;
        wcscpy(out, p);
        out += wcslen(p) + 1;
    }
    for (int i = 0; i < g_env_count; i++) {
        wcscpy(out, g_env[i]);
        out += wcslen(g_env[i]) + 1;
    }
    *out = 0;
    FreeEnvironmentStringsW(current);
    return block;
}

static HANDLE open_log_for_child(void) {
    if (!g_log[0]) return INVALID_HANDLE_VALUE;
    SECURITY_ATTRIBUTES sa = {sizeof(sa), NULL, TRUE};
    return CreateFileW(g_log, FILE_APPEND_DATA, FILE_SHARE_READ | FILE_SHARE_WRITE | FILE_SHARE_DELETE, &sa,
                       OPEN_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
}

static void rotate_log(void) {
    if (!g_log[0]) return;
    WIN32_FILE_ATTRIBUTE_DATA info;
    if (!GetFileAttributesExW(g_log, GetFileExInfoStandard, &info)) return;
    ULONGLONG size = ((ULONGLONG)info.nFileSizeHigh << 32) | info.nFileSizeLow;
    if (size < 5ULL * 1024 * 1024) return;
    wchar_t old[MAX_PATH * 2 + 4];
    _snwprintf(old, MAX_PATH * 2 + 3, L"%ls.1", g_log);
    MoveFileExW(g_log, old, MOVEFILE_REPLACE_EXISTING);
}

static void run_loop(void) {
    DWORD backoff_ms = 2000;
    wchar_t *environment = build_environment();
    if (g_stopfile[0]) DeleteFileW(g_stopfile);

    g_job = CreateJobObjectW(NULL, NULL);
    JOBOBJECT_EXTENDED_LIMIT_INFORMATION limits;
    ZeroMemory(&limits, sizeof(limits));
    limits.BasicLimitInformation.LimitFlags = JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE | JOB_OBJECT_LIMIT_BREAKAWAY_OK;
    SetInformationJobObject(g_job, JobObjectExtendedLimitInformation, &limits, sizeof(limits));

    report(SERVICE_RUNNING, NO_ERROR, 0);
    log_line(L"Servicio iniciado.");

    while (WaitForSingleObject(g_stop_event, 0) != WAIT_OBJECT_0) {
        rotate_log();
        wchar_t cmdline[LINE_MAX_CH + MAX_PATH * 2 + 8];
        _snwprintf(cmdline, LINE_MAX_CH + MAX_PATH * 2 + 7, L"\"%ls\" %ls", g_exe, g_args);
        STARTUPINFOW si;
        PROCESS_INFORMATION pi;
        ZeroMemory(&si, sizeof(si));
        ZeroMemory(&pi, sizeof(pi));
        si.cb = sizeof(si);
        HANDLE log_handle = open_log_for_child();
        if (log_handle != INVALID_HANDLE_VALUE) {
            si.dwFlags = STARTF_USESTDHANDLES;
            si.hStdOutput = log_handle;
            si.hStdError = log_handle;
            si.hStdInput = NULL;
        }
        DWORD flags = CREATE_NO_WINDOW | CREATE_UNICODE_ENVIRONMENT | CREATE_SUSPENDED | CREATE_NEW_PROCESS_GROUP;
        BOOL ok = CreateProcessW(NULL, cmdline, NULL, NULL, log_handle != INVALID_HANDLE_VALUE, flags, environment,
                                 g_cwd[0] ? g_cwd : NULL, &si, &pi);
        if (log_handle != INVALID_HANDLE_VALUE) CloseHandle(log_handle);
        if (!ok) {
            log_line(L"No se pudo iniciar %ls (error %lu). Reintento en %lu s.", g_exe, GetLastError(), backoff_ms / 1000);
        } else {
            AssignProcessToJobObject(g_job, pi.hProcess);
            ResumeThread(pi.hThread);
            CloseHandle(pi.hThread);
            log_line(L"Proceso iniciado (PID %lu).", pi.dwProcessId);
            ULONGLONG started = GetTickCount64();
            HANDLE waits[2] = {g_stop_event, pi.hProcess};
            DWORD which = WaitForMultipleObjects(2, waits, FALSE, INFINITE);
            if (which == WAIT_OBJECT_0) {
                /* Graceful stop: ask the app to exit, then terminate after the timeout. */
                if (g_stopfile[0]) {
                    HANDLE h = CreateFileW(g_stopfile, GENERIC_WRITE, 0, NULL, CREATE_ALWAYS, FILE_ATTRIBUTE_NORMAL, NULL);
                    if (h != INVALID_HANDLE_VALUE) CloseHandle(h);
                }
                for (int i = 0; i < 25; i++) {
                    report(SERVICE_STOP_PENDING, NO_ERROR, 3000);
                    if (WaitForSingleObject(pi.hProcess, 1000) == WAIT_OBJECT_0) break;
                }
                if (WaitForSingleObject(pi.hProcess, 0) != WAIT_OBJECT_0) {
                    log_line(L"El proceso no terminó a tiempo; se finaliza.");
                    TerminateJobObject(g_job, 1);
                    WaitForSingleObject(pi.hProcess, 5000);
                }
                CloseHandle(pi.hProcess);
                break;
            }
            DWORD code = 0;
            GetExitCodeProcess(pi.hProcess, &code);
            CloseHandle(pi.hProcess);
            ULONGLONG ran = GetTickCount64() - started;
            if (ran > 120000) backoff_ms = 2000;
            if (code == 3) backoff_ms = 1000; /* the app asked for a restart */
            log_line(L"El proceso terminó con código %lu tras %llu s. Reinicio en %lu s.", code, ran / 1000, backoff_ms / 1000);
        }
        if (WaitForSingleObject(g_stop_event, backoff_ms) == WAIT_OBJECT_0) break;
        backoff_ms = backoff_ms * 2 > 60000 ? 60000 : backoff_ms * 2;
    }
    if (g_stopfile[0]) DeleteFileW(g_stopfile);
    CloseHandle(g_job);
    free(environment);
    log_line(L"Servicio detenido.");
}

static void WINAPI service_main(DWORD argc, LPWSTR *argv) {
    (void)argc; (void)argv;
    g_status_handle = RegisterServiceCtrlHandlerExW(g_name, control_handler, NULL);
    if (!g_status_handle) return;
    report(SERVICE_START_PENDING, NO_ERROR, 5000);
    run_loop();
    report(SERVICE_STOPPED, NO_ERROR, 0);
}

int wmain(int argc, wchar_t **argv) {
    int index = 1;
    if (argc > 1 && !wcscmp(argv[1], L"--console")) {
        g_console = TRUE;
        index = 2;
    }
    if (argc <= index) {
        fwprintf(stderr, L"Uso: caneit-svc.exe [--console] <NombreServicio>\n");
        return 2;
    }
    wcsncpy(g_name, argv[index], 255);
    if (!load_config()) {
        fwprintf(stderr, L"No se encontró la configuración services\\%ls.conf\n", g_name);
        return 3;
    }
    g_stop_event = CreateEventW(NULL, TRUE, FALSE, NULL);
    if (g_console) {
        SetConsoleCtrlHandler(console_handler, TRUE);
        run_loop();
        return 0;
    }
    SERVICE_TABLE_ENTRYW table[] = {{g_name, service_main}, {NULL, NULL}};
    if (!StartServiceCtrlDispatcherW(table)) return (int)GetLastError();
    return 0;
}

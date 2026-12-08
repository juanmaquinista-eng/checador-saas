/* Administrador de servicios CANE-IT: launcher with icon and UAC (requireAdministrator manifest).
 * Starts <install>\runtime\caneit-tray.exe (pythonw, no console) -E -s "<install>\app\caneit_manager.pyw". */
#ifndef UNICODE
#define UNICODE
#endif
#ifndef _UNICODE
#define _UNICODE
#endif
#include <windows.h>
#include <wchar.h>

int WINAPI wWinMain(HINSTANCE h, HINSTANCE p, PWSTR cmd, int show) {
    (void)h; (void)p; (void)cmd; (void)show;
    wchar_t base[MAX_PATH * 2], exe[MAX_PATH * 2], line[MAX_PATH * 6], cwd[MAX_PATH * 2];
    GetModuleFileNameW(NULL, base, MAX_PATH * 2);
    wchar_t *slash = wcsrchr(base, L'\\'); if (slash) *slash = 0;           /* ...\bin */
    slash = wcsrchr(base, L'\\'); if (slash) *slash = 0;                    /* install dir */
    _snwprintf(exe, MAX_PATH * 2, L"%s\\runtime\\caneit-tray.exe", base);
    _snwprintf(cwd, MAX_PATH * 2, L"%s\\app", base);
    _snwprintf(line, MAX_PATH * 6, L"\"%s\" -E -s \"%s\\app\\caneit_manager.pyw\"", exe, base);
    STARTUPINFOW si; PROCESS_INFORMATION pi;
    ZeroMemory(&si, sizeof(si)); ZeroMemory(&pi, sizeof(pi)); si.cb = sizeof(si);
    if (!CreateProcessW(exe, line, NULL, NULL, FALSE, CREATE_NO_WINDOW, NULL, cwd, &si, &pi)) {
        MessageBoxW(NULL, L"No se pudo abrir el Administrador de servicios. Vuelve a ejecutar el instalador de CANE-IT.",
                    L"CANE-IT", MB_ICONERROR);
        return 1;
    }
    CloseHandle(pi.hThread); CloseHandle(pi.hProcess);
    return 0;
}

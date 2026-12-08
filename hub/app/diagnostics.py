"""«Diagnóstico de CANE-IT»: one click collects everything support needs into a zip on the desktop.

It does not depend on the service, the web panel or the desktop manager, so it
works precisely when those do not start. It only reads: service state and
configuration, the Windows event log, antivirus detections, open ports, the
CANE-IT logs and an import test of the application with the bundled Python.
No passwords, keys or the database are included.
"""
from __future__ import annotations

import ctypes
import io
import json
import os
import platform
import subprocess
import sys
import time
import traceback
import zipfile
from datetime import datetime
from pathlib import Path

IS_WINDOWS = os.name == "nt"
NO_WINDOW = 0x08000000 if IS_WINDOWS else 0
SERVICES = ("CANEITAttendanceHub", "Cloudflared")
DATA_DIR = Path(os.environ.get("CANEIT_DATA_DIR") or Path(os.environ.get("ProgramData", "C:/ProgramData")) / "CANE-IT" / "AttendanceHub")
INSTALL_DIR = Path(__file__).resolve().parents[2]  # <install>\app\app\diagnostics.py
LOG_LIMIT = 3 * 1024 * 1024
SECRET_FILES = ("secret.key", "settings.key", ".key", ".db", ".db-wal", ".db-shm")


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "cp850", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def run(args: list[str], timeout: float = 60, **kwargs) -> str:
    started = time.monotonic()
    try:
        result = subprocess.run(args, capture_output=True, timeout=timeout, creationflags=NO_WINDOW,
                                stdin=subprocess.DEVNULL, **kwargs)
        out = _decode(result.stdout) + (("\n[stderr]\n" + _decode(result.stderr)) if result.stderr else "")
        return f"$ {' '.join(args)}\n(código {result.returncode}, {time.monotonic() - started:.1f} s)\n{out}\n"
    except Exception as exc:  # noqa: BLE001 - a diagnostic must never stop
        return f"$ {' '.join(args)}\nNo se pudo ejecutar: {exc!r} ({time.monotonic() - started:.1f} s)\n"


def _tail(path: Path, limit: int = LOG_LIMIT) -> bytes:
    with path.open("rb") as stream:
        stream.seek(0, 2)
        size = stream.tell()
        stream.seek(max(0, size - limit))
        return stream.read()


def _files_report() -> str:
    lines = []
    for rel in ("bin/caneit-svc.exe", "bin/services/CANEITAttendanceHub.conf", "runtime/caneit-hub.exe",
                "runtime/caneit-tray.exe", "runtime/python313.dll", "runtime/vcruntime140.dll",
                "runtime/Lib/site-packages/uvicorn/__init__.py", "app/caneit_server.py", "app/app/main.py",
                "app/app/__pycache__/main.cpython-313.pyc", "app/VERSION.txt"):
        path = INSTALL_DIR / rel
        if path.exists():
            lines.append(f"OK      {rel} ({path.stat().st_size:,} bytes)")
        else:
            lines.append(f"FALTA   {rel}")
    for rel in ("app.prev", "runtime.prev"):
        if (INSTALL_DIR / rel).exists():
            lines.append(f"AVISO   quedó {rel} (actualización interrumpida)")
    return "\n".join(lines) + "\n"


def _import_test() -> str:
    exe = INSTALL_DIR / "runtime" / "caneit-hub.exe"
    code = ("import time; t=time.perf_counter(); import app.main; "
            "print('Importación de la aplicación correcta en %.1f s' % (time.perf_counter()-t))")
    env = {**os.environ, "CANEIT_DATA_DIR": str(DATA_DIR), "CANEIT_INSTALL_DIR": str(INSTALL_DIR)}
    return run([str(exe), "-E", "-s", "-X", "utf8", "-c", code], timeout=180, cwd=str(INSTALL_DIR / "app"), env=env)


def _ports_report() -> str:
    ports = ["8443", "8780"]
    try:
        data = json.loads((DATA_DIR / "runtime" / "service.json").read_text(encoding="utf-8"))
        ports = [str(data.get("https_port", 8443)), str(data.get("local_http_port", 8780))]
    except (OSError, ValueError):
        pass
    try:
        raw = (DATA_DIR / "config" / "caneit.env").read_bytes()
        for line in raw.decode("utf-8", errors="replace").splitlines():
            if line.startswith("HTTPS_PORT="):
                ports.insert(0, line.split("=", 1)[1].strip())
    except OSError:
        pass
    out = run(["netstat.exe", "-ano", "-p", "TCP"])
    wanted = [l for l in out.splitlines() if any(f":{p} " in l for p in set(ports))]
    pids = sorted({l.split()[-1] for l in wanted if l.split() and l.split()[-1].isdigit()})
    report = f"Puertos revisados: {', '.join(sorted(set(ports)))}\n" + "\n".join(wanted) + "\n"
    for pid in pids:
        report += run(["tasklist.exe", "/FI", f"PID eq {pid}", "/FO", "LIST"])
    return report


def _defender() -> str:
    script = ("Get-MpThreatDetection | Sort-Object InitialDetectionTime -Descending | Select-Object -First 20 "
              "InitialDetectionTime,ThreatID,ActionSuccess,Resources | Format-List; "
              "Get-MpThreat | Select-Object ThreatName,SeverityID,IsActive | Format-List")
    return run(["powershell.exe", "-NoProfile", "-NonInteractive", "-WindowStyle", "Hidden", "-Command", script], timeout=90)


def _safe(function) -> str:
    """Each section is independent: one failure must not stop the whole diagnostic."""
    try:
        return function()
    except Exception:  # noqa: BLE001
        return "Esta sección falló:\n" + traceback.format_exc()


def collect() -> bytes:
    sections: list[tuple[str, str]] = []
    admin = bool(ctypes.windll.shell32.IsUserAnAdmin()) if IS_WINDOWS else False
    sections.append(("resumen.txt", (
        f"Diagnóstico CANE-IT Attendance Hub\nFecha: {datetime.now().isoformat(timespec='seconds')}\n"
        f"Equipo: {platform.node()}\nWindows: {platform.platform()}\nAdministrador: {'sí' if admin else 'no'}\n"
        f"Programa: {INSTALL_DIR}\nDatos: {DATA_DIR}\nPython: {sys.version}\n\n" + _safe(_files_report))))
    services = ""
    for name in SERVICES:
        services += run(["sc.exe", "queryex", name]) + run(["sc.exe", "qc", name]) + run(["sc.exe", "qfailure", name])
    sections.append(("servicios.txt", services))
    sections.append(("prueba-de-arranque.txt", _safe(_import_test)))
    sections.append(("puertos.txt", _safe(_ports_report)))
    sections.append(("eventos-servicios.txt", run([
        "wevtutil.exe", "qe", "System", "/q:*[System[Provider[@Name='Service Control Manager']]]", "/c:60", "/rd:true", "/f:text"])))
    sections.append(("eventos-aplicacion.txt", run([
        "wevtutil.exe", "qe", "Application", "/q:*[System[(Level=1 or Level=2)]]", "/c:40", "/rd:true", "/f:text"])))
    sections.append(("antivirus.txt", _safe(_defender)))
    sections.append(("firewall.txt", run(["netsh.exe", "advfirewall", "firewall", "show", "rule", "name=CANE-IT Attendance Hub"])))

    buffer = io.BytesIO()
    with zipfile.ZipFile(buffer, "w", zipfile.ZIP_DEFLATED) as archive:
        for name, text in sections:
            archive.writestr(name, text)
        for folder in ("logs", "runtime", "updates", "config"):
            base = DATA_DIR / folder
            if not base.exists():
                continue
            for path in sorted(base.glob("*")):
                if not path.is_file() or path.name.endswith(SECRET_FILES) or path.stat().st_size == 0:
                    continue
                try:
                    archive.writestr(f"{folder}/{path.name}", _tail(path))
                except OSError as exc:
                    archive.writestr(f"{folder}/{path.name}.error.txt", f"No se pudo leer: {exc}")
        conf = INSTALL_DIR / "bin" / "services" / "CANEITAttendanceHub.conf"
        if conf.exists():
            archive.writestr("bin/CANEITAttendanceHub.conf", conf.read_bytes())
    return buffer.getvalue()


def _desktop() -> Path:
    if IS_WINDOWS:
        buf = ctypes.create_unicode_buffer(520)
        if ctypes.windll.shell32.SHGetFolderPathW(None, 0x0010, None, 0, buf) == 0 and buf.value:
            return Path(buf.value)
    return Path.home() / "Desktop"


def _message(text: str, error: bool = False) -> None:
    if IS_WINDOWS:
        ctypes.windll.user32.MessageBoxW(None, text, "Diagnóstico de CANE-IT", 0x10 if error else 0x40)
    else:
        print(text)


def elevate_or_continue() -> bool:
    """Ask for administrator rights once (needed for antivirus and some events). True = this process continues."""
    if not IS_WINDOWS or ctypes.windll.shell32.IsUserAnAdmin() or "--no-elevate" in sys.argv:
        return True
    params = f'-E -s "{Path(sys.argv[0]).resolve()}" --no-elevate'
    result = ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(INSTALL_DIR / "app"), 1)
    return result <= 32  # UAC cancelled: collect what a normal user can read


def main() -> None:
    if not elevate_or_continue():
        return
    try:
        data = collect()
        target = _desktop()
        target.mkdir(parents=True, exist_ok=True)
        path = target / f"CANE-IT-diagnostico-{datetime.now():%Y%m%d-%H%M}.zip"
        path.write_bytes(data)
        if IS_WINDOWS:
            subprocess.Popen(["explorer.exe", "/select,", str(path)], creationflags=NO_WINDOW)
        _message(f"Listo. Se guardó el diagnóstico en tu escritorio:\n\n{path}\n\nEnvíalo a soporte de CANE-IT.")
    except Exception:  # noqa: BLE001
        _message("No se pudo generar el diagnóstico completo:\n\n" + traceback.format_exc()[-1500:], error=True)


if __name__ == "__main__":
    main()

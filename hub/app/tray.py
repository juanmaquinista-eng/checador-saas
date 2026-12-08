"""Tray icon for the server's desktop (runs with pythonw.exe: no console window).

Shows whether CANE-IT is healthy and gives quick access to the web panel, the
logs folder and a service restart (asks for administrator rights with UAC).
"""
from __future__ import annotations

import ctypes
import os
import sys
import threading
import time
import webbrowser
from pathlib import Path

import httpx
from PIL import Image, ImageDraw
import pystray

DATA_DIR = Path(os.environ.get("CANEIT_DATA_DIR") or Path(os.environ.get("ProgramData", "C:/ProgramData")) / "CANE-IT" / "AttendanceHub")
INSTALL_DIR = Path(__file__).resolve().parents[2]  # <install>\app\app\tray.py
SERVICE = "CANEITAttendanceHub"
COLORS = {"ok": (21, 150, 106), "fail": (214, 77, 94), "unknown": (200, 137, 34)}


def _ports() -> tuple[int, int]:
    import json
    try:
        data = json.loads((DATA_DIR / "runtime" / "service.json").read_text(encoding="utf-8"))
        return int(data.get("https_port", 8443)), int(data.get("local_http_port", 8780))
    except (OSError, ValueError):
        return 8443, 8780


def _icon(color: tuple[int, int, int]) -> Image.Image:
    image = Image.new("RGBA", (64, 64), (0, 0, 0, 0))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((2, 2, 62, 62), radius=14, fill=(16, 24, 39, 255))
    draw.text((12, 16), "CI", fill=(255, 255, 255, 255), font_size=28)
    draw.ellipse((42, 42, 60, 60), fill=color + (255,), outline=(16, 24, 39, 255), width=3)
    return image


class Tray:
    def __init__(self) -> None:
        self.status = "unknown"
        self.detail = "Comprobando…"
        self.icon = pystray.Icon("caneit", _icon(COLORS["unknown"]), "CANE-IT Attendance Hub", menu=self._menu())

    def _menu(self) -> pystray.Menu:
        return pystray.Menu(
            pystray.MenuItem(lambda _: f"Estado: {self.detail}", None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Abrir panel de administración", self.open_panel, default=True),
            pystray.MenuItem("Servicios y configuración", self.open_system),
            pystray.MenuItem("Ver bitácoras en el panel", self.open_logs),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("Administrador de servicios", self.open_manager),
            pystray.MenuItem("Reiniciar servicio CANE-IT", self.restart_service),
            pystray.MenuItem("Generar diagnóstico para soporte", self.diagnostics),
            pystray.MenuItem("Ocultar este icono", self.quit),
        )

    def open_panel(self, *_):
        https_port, _ = _ports()
        webbrowser.open(f"https://localhost:{https_port}/")

    def open_system(self, *_):
        https_port, _ = _ports()
        webbrowser.open(f"https://localhost:{https_port}/#control")

    def open_logs(self, *_):
        # 0.9.1: the logs folder is readable only by administrators; the panel shows them to users with permission.
        https_port, _ = _ports()
        webbrowser.open(f"https://localhost:{https_port}/#control")

    def open_manager(self, *_):
        # The manager asks for administrator rights itself (UAC).
        script = INSTALL_DIR / "app" / "caneit_manager.pyw"
        ctypes.windll.shell32.ShellExecuteW(None, "open", sys.executable, f'-E -s "{script}"', str(INSTALL_DIR / "app"), 1)

    def diagnostics(self, *_):
        script = INSTALL_DIR / "app" / "caneit_diagnostico.pyw"
        ctypes.windll.shell32.ShellExecuteW(None, "open", sys.executable, f'-E -s "{script}"', str(INSTALL_DIR / "app"), 1)

    def restart_service(self, *_):
        script = INSTALL_DIR / "app" / "caneit_svcctl.py"
        params = f'-E -s "{script}" restart {SERVICE}'
        # "runas" shows the UAC prompt; the tray executable is windowless (pythonw).
        ctypes.windll.shell32.ShellExecuteW(None, "runas", sys.executable, params, str(INSTALL_DIR / "app"), 0)
        self.detail = "Reiniciando…"
        self.icon.update_menu()

    def quit(self, *_):
        self.icon.stop()

    def poll(self) -> None:
        while True:
            _, local_port = _ports()
            try:
                response = httpx.get(f"http://127.0.0.1:{local_port}/api/health", timeout=4, trust_env=False)
                ok = response.status_code == 200
                version = response.json().get("version", "") if ok else ""
                status, detail = ("ok", f"en línea (v{version})") if ok else ("fail", f"error HTTP {response.status_code}")
            except Exception:
                status, detail = "fail", "detenido o iniciando"
            if status != self.status or detail != self.detail:
                self.status, self.detail = status, detail
                self.icon.icon = _icon(COLORS[status])
                self.icon.title = f"CANE-IT Attendance Hub: {detail}"
                self.icon.update_menu()
            time.sleep(10 if status == "ok" else 3)

    def run(self) -> None:
        threading.Thread(target=self.poll, daemon=True).start()
        self.icon.run()


def main() -> None:
    # One tray per user session.
    if os.name == "nt":
        mutex = ctypes.windll.kernel32.CreateMutexW(None, False, "Local\\CANEIT-AttendanceHub-Tray")
        if ctypes.windll.kernel32.GetLastError() == 183:  # ERROR_ALREADY_EXISTS
            return
        _ = mutex
    Tray().run()


if __name__ == "__main__":
    main()

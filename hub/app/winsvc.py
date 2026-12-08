"""Windows service control without console windows (sc.exe with CREATE_NO_WINDOW).

Also usable from the tray icon, elevated:  pythonw.exe -m app.winsvc restart CANEITAttendanceHub
"""
from __future__ import annotations

import os
import re
import subprocess
import sys
import time
from typing import Any

IS_WINDOWS = os.name == "nt"
API_SERVICE = "CANEITAttendanceHub"
TUNNEL_SERVICE = "Cloudflared"
NO_WINDOW = 0x08000000  # CREATE_NO_WINDOW
DETACHED = 0x00000008  # DETACHED_PROCESS
BREAKAWAY = 0x01000000  # CREATE_BREAKAWAY_FROM_JOB

STATES = {1: "stopped", 2: "starting", 3: "stopping", 4: "running", 5: "continuing", 6: "pausing", 7: "paused"}
LABELS = {"stopped": "Detenido", "starting": "Iniciando", "stopping": "Deteniendo", "running": "En ejecución",
          "paused": "En pausa", "missing": "No instalado", "unavailable": "No disponible en este sistema"}


def run_hidden(args: list[str], timeout: float = 60, **kwargs) -> subprocess.CompletedProcess:
    flags = NO_WINDOW if IS_WINDOWS else 0
    return subprocess.run(args, capture_output=True, timeout=timeout, creationflags=flags, **kwargs)


def spawn_detached(args: list[str], cwd: str | None = None) -> None:
    """Start a process that survives this service stopping (used by the self-update)."""
    flags = (NO_WINDOW | DETACHED | BREAKAWAY) if IS_WINDOWS else 0
    subprocess.Popen(args, cwd=cwd, creationflags=flags, close_fds=True,
                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def _decode(data: bytes) -> str:
    for encoding in ("utf-8", "cp850", "cp1252"):
        try:
            return data.decode(encoding)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", "replace")


def query(name: str) -> dict[str, Any]:
    if not IS_WINDOWS:
        return {"name": name, "state": "unavailable", "label": LABELS["unavailable"]}
    result = run_hidden(["sc.exe", "queryex", name], timeout=15)
    output = _decode(result.stdout)
    if result.returncode == 1060 or "1060" in output and "STATE" not in output.upper():
        return {"name": name, "state": "missing", "label": LABELS["missing"]}
    match = re.search(r":\s*(\d)\s+[A-Z_]+", output)
    state = STATES.get(int(match.group(1)), "unknown") if match else "unknown"
    pid_match = re.search(r"PID\s*:\s*(\d+)", output)
    start = _start_type(name)
    return {"name": name, "state": state, "label": LABELS.get(state, state),
            "pid": int(pid_match.group(1)) if pid_match and pid_match.group(1) != "0" else None,
            "start_type": start}


def _start_type(name: str) -> str | None:
    result = run_hidden(["sc.exe", "qc", name], timeout=15)
    output = _decode(result.stdout)
    if "AUTO_START" in output:
        return "auto"
    if "DEMAND_START" in output:
        return "manual"
    if "DISABLED" in output:
        return "disabled"
    return None


def _state(name: str) -> str:
    """Light query (one sc.exe call) used while waiting for a state change."""
    output = _decode(run_hidden(["sc.exe", "query", name], timeout=15).stdout)
    match = re.search(r":\s*(\d)\s+[A-Z_]+", output)
    return STATES.get(int(match.group(1)), "unknown") if match else "unknown"


def _wait(name: str, target: str, timeout: float) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if _state(name) == target:
            return True
        time.sleep(0.5)
    return False


def control(name: str, action: str, timeout: float = 45) -> dict[str, Any]:
    if not IS_WINDOWS:
        raise RuntimeError("El control de servicios solo está disponible en Windows.")
    if action not in ("start", "stop", "restart"):
        raise ValueError("Acción no válida.")
    if action in ("stop", "restart") and _state(name) != "stopped":
        run_hidden(["sc.exe", "stop", name], timeout=30)
        if not _wait(name, "stopped", timeout):
            raise RuntimeError(f"El servicio {name} no se detuvo a tiempo.")
    if action in ("start", "restart"):
        result = run_hidden(["sc.exe", "start", name], timeout=30)
        if result.returncode not in (0, 1056):  # 1056: already running
            raise RuntimeError(f"No se pudo iniciar {name}: {_decode(result.stdout).strip()[-300:]}")
        if not _wait(name, "running", timeout):
            raise RuntimeError(f"El servicio {name} no quedó en ejecución.")
    return query(name)


def set_start_type(name: str, start: str) -> None:
    if not IS_WINDOWS:
        raise RuntimeError("Solo disponible en Windows.")
    value = {"auto": "auto", "manual": "demand", "disabled": "disabled"}[start]
    run_hidden(["sc.exe", "config", name, "start=", value], timeout=15)


def main(argv: list[str]) -> int:
    if len(argv) != 3 or argv[1] not in ("start", "stop", "restart"):
        return 2
    try:
        control(argv[2], argv[1])
        return 0
    except Exception:
        return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv))

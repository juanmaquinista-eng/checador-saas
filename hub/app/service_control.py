"""Service manager shared by the web panel and the desktop app «Administrador de servicios CANE-IT».

Everything runs sc.exe / cloudflared.exe hidden (no console windows). The web panel
runs *inside* the main service, so it cannot stop or uninstall that service; the
desktop app runs as a separate elevated process and can do everything.
"""
from __future__ import annotations

import os
import re
import time
from pathlib import Path
from typing import Any

from app import winsvc
from app.config import DATA_DIR, INSTALL_DIR, data_path

CLOUDFLARED_URL = "https://github.com/cloudflare/cloudflared/releases/latest/download/cloudflared-windows-amd64.exe"
TUNNEL_TOKEN = "cloudflare_tunnel_token"
RELATED = re.compile(r"biostar|suprema|postgres|mariadb|mysql", re.I)

CATALOG: dict[str, dict[str, str]] = {
    "api": {"name": winsvc.API_SERVICE, "title": "CANE-IT Attendance Hub",
            "description": "Portal web, API móvil, sincronización con BioStar X, respaldos y licencias."},
    "tunnel": {"name": winsvc.TUNNEL_SERVICE, "title": "Cloudflare Tunnel",
               "description": "Acceso remoto seguro para celulares fuera de la red (opcional)."},
}
START_LABELS = {"auto": "Automático", "manual": "Manual", "disabled": "Deshabilitado"}


class ServiceError(RuntimeError):
    pass


# ------------------------------------------------------------------ discovery
_related_cache: tuple[float, list[dict[str, Any]]] = (0.0, [])


def related_services() -> list[dict[str, Any]]:
    """Other services on this server that CANE-IT depends on (BioStar X, its database…).

    Listing every Windows service is slow, so the list is kept for one minute.
    """
    global _related_cache
    if not winsvc.IS_WINDOWS:
        return []
    if time.monotonic() - _related_cache[0] < 60:
        return [dict(row) for row in _related_cache[1]]
    found = _scan_related()
    _related_cache = (time.monotonic(), found)
    return [dict(row) for row in found]


def _scan_related() -> list[dict[str, Any]]:
    result = winsvc.run_hidden(["sc.exe", "query", "type=", "service", "state=", "all"], timeout=30)
    output = winsvc._decode(result.stdout)
    found = []
    for block in re.split(r"\r?\n\s*\r?\n", output):
        name = re.search(r"SERVICE_NAME:\s*(.+)", block)
        display = re.search(r"DISPLAY_NAME:\s*(.+)", block)
        if not name:
            continue
        label = (display.group(1) if display else name.group(1)).strip()
        if RELATED.search(name.group(1)) or RELATED.search(label):
            found.append({"key": "ext:" + name.group(1).strip(), "name": name.group(1).strip(), "title": label,
                          "description": "Servicio relacionado detectado en este servidor.", "related": True})
    return found[:12]


def last_start_seconds() -> float | None:
    """How long the last start of the main service took (written by app/server.py)."""
    import json
    from app.config import data_path
    try:
        value = json.loads(data_path("runtime/service.json").read_text(encoding="utf-8")).get("ready_seconds")
        return float(value) if value is not None else None
    except (OSError, ValueError, TypeError):
        return None


def list_services(include_related: bool = True) -> list[dict[str, Any]]:
    rows = []
    for key, meta in CATALOG.items():
        info = winsvc.query(meta["name"])
        row = {"key": key, **meta, **info, "related": False,
               "start_label": START_LABELS.get(info.get("start_type") or "", "")}
        if key == "api":
            row["ready_seconds"] = last_start_seconds()
        rows.append(row)
    if include_related:
        for meta in related_services():
            info = winsvc.query(meta["name"])
            rows.append({**meta, **info, "start_label": START_LABELS.get(info.get("start_type") or "", "")})
    return rows


def resolve(key: str) -> str:
    if key in CATALOG:
        return CATALOG[key]["name"]
    if key.startswith("ext:"):
        name = key[4:]
        if not re.fullmatch(r"[A-Za-z0-9_.$ -]{1,256}", name) or name not in {s["name"] for s in related_services()}:
            raise ServiceError("Ese servicio no es administrable desde CANE-IT.")
        return name
    raise ServiceError("Servicio desconocido.")


# ------------------------------------------------------------------ actions
def control(key: str, action: str) -> dict[str, Any]:
    try:
        return winsvc.control(resolve(key), action)
    except ValueError as exc:
        raise ServiceError(str(exc)) from exc


def set_start_type(key: str, mode: str) -> dict[str, Any]:
    if mode not in START_LABELS:
        raise ServiceError("Tipo de inicio no válido.")
    name = resolve(key)
    winsvc.set_start_type(name, mode)
    return winsvc.query(name)


def install(key: str, *, token: str | None = None) -> dict[str, Any]:
    if not winsvc.IS_WINDOWS:
        raise ServiceError("Solo disponible en Windows.")
    if key == "api":
        return install_api_service()
    if key == "tunnel":
        if not token:
            raise ServiceError("Configura primero el token del túnel de Cloudflare.")
        binary = find_cloudflared() or download_cloudflared()
        install_tunnel_service(binary, token)
        return winsvc.query(winsvc.TUNNEL_SERVICE)
    raise ServiceError("Solo se pueden instalar los servicios de CANE-IT.")


def uninstall(key: str) -> dict[str, Any]:
    if not winsvc.IS_WINDOWS:
        raise ServiceError("Solo disponible en Windows.")
    if key == "api":
        name = winsvc.API_SERVICE
        if winsvc.query(name)["state"] not in ("stopped", "missing"):
            winsvc.control(name, "stop")
        winsvc.run_hidden(["sc.exe", "delete", name], timeout=30)
        return winsvc.query(name)
    if key == "tunnel":
        binary = find_cloudflared()
        if binary:
            winsvc.run_hidden([str(binary), "service", "uninstall"], timeout=90)
        else:
            winsvc.run_hidden(["sc.exe", "stop", winsvc.TUNNEL_SERVICE], timeout=30)
            winsvc.run_hidden(["sc.exe", "delete", winsvc.TUNNEL_SERVICE], timeout=30)
        return winsvc.query(winsvc.TUNNEL_SERVICE)
    raise ServiceError("Solo se pueden desinstalar los servicios de CANE-IT.")


def install_api_service() -> dict[str, Any]:
    name = winsvc.API_SERVICE
    host = INSTALL_DIR / "bin" / "caneit-svc.exe"
    conf = INSTALL_DIR / "bin" / "services" / f"{name}.conf"
    if not host.exists() or not conf.exists():
        raise ServiceError("Faltan archivos del programa. Vuelve a ejecutar el instalador de CANE-IT.")
    bin_path = f'"{host}" {name}'
    verb = "create" if winsvc.query(name)["state"] == "missing" else "config"
    result = winsvc.run_hidden(["sc.exe", verb, name, "binPath=", bin_path, "start=", "auto",
                                "DisplayName=", "CANE-IT Attendance Hub"], timeout=30)
    if result.returncode != 0:
        raise ServiceError(winsvc._decode(result.stdout).strip()[-300:] or "Windows no pudo completar la operación (sc.exe).")
    winsvc.run_hidden(["sc.exe", "description", name, "Portal web, API móvil e integración con BioStar X de CANE-IT."])
    winsvc.run_hidden(["sc.exe", "failure", name, "reset=", "86400", "actions=", "restart/5000/restart/15000/restart/60000"])
    return winsvc.control(name, "start")


# ------------------------------------------------------------------ cloudflared
def cloudflared_candidates() -> list[Path]:
    paths = [INSTALL_DIR / "bin" / "cloudflared.exe", data_path("bin/cloudflared.exe")]
    for env in ("ProgramFiles(x86)", "ProgramFiles"):
        if os.environ.get(env):
            paths.append(Path(os.environ[env]) / "cloudflared" / "cloudflared.exe")
    return paths


def find_cloudflared() -> Path | None:
    return next((p for p in cloudflared_candidates() if p.exists()), None)


def verify_cloudflared_signature(path: Path) -> None:
    """Authenticode check: valid signature issued to Cloudflare (hidden PowerShell, no window)."""
    if not winsvc.IS_WINDOWS:
        return
    script = (f"$s = Get-AuthenticodeSignature -LiteralPath '{str(path)}'; "
              "Write-Output ($s.Status.ToString() + '|' + $s.SignerCertificate.Subject)")
    result = winsvc.run_hidden(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], timeout=60)
    output = result.stdout.decode("utf-8", "replace").strip()
    status, _, subject = output.partition("|")
    if status != "Valid" or "Cloudflare" not in subject:
        raise ServiceError(f"La firma digital de cloudflared.exe no es válida ({output[:200] or 'sin respuesta'}).")


def download_cloudflared() -> Path:
    import httpx
    target = data_path("bin/cloudflared.exe")
    target.parent.mkdir(parents=True, exist_ok=True)
    temp = target.with_suffix(".download")
    try:
        with httpx.stream("GET", CLOUDFLARED_URL, timeout=120, follow_redirects=True) as response:
            if response.status_code != 200:
                raise ServiceError(f"No se pudo descargar cloudflared (HTTP {response.status_code}).")
            with temp.open("wb") as stream:
                for chunk in response.iter_bytes():
                    stream.write(chunk)
    except httpx.HTTPError as exc:
        raise ServiceError(f"No se pudo descargar cloudflared: {exc}") from exc
    verify_cloudflared_signature(temp)
    os.replace(temp, target)
    return target


def install_tunnel_service(binary: Path, token: str) -> None:
    if winsvc.query(winsvc.TUNNEL_SERVICE)["state"] != "missing":
        winsvc.run_hidden([str(binary), "service", "uninstall"], timeout=90)
    result = winsvc.run_hidden([str(binary), "service", "install", token], timeout=120)
    if result.returncode != 0:
        detail = (result.stderr or result.stdout).decode("utf-8", "replace").strip()[-400:]
        raise ServiceError(detail or f"cloudflared terminó con código {result.returncode}")
    winsvc.run_hidden(["sc.exe", "failure", winsvc.TUNNEL_SERVICE, "reset=", "86400", "actions=",
                       "restart/5000/restart/15000/restart/60000"])


# ------------------------------------------------------------------ logs
LOG_SOURCES = {
    "service": ("logs/service.log", "Servicio de Windows"),
    "app": ("logs/caneit-app.jsonl", "Aplicación"),
    "update": ("logs/update.log", "Actualizaciones"),
}


def tail(source: str, lines: int = 200) -> list[str]:
    if source not in LOG_SOURCES:
        raise ServiceError("Bitácora desconocida.")
    path = data_path(LOG_SOURCES[source][0])
    if not path.exists():
        return []
    with path.open("rb") as stream:
        stream.seek(0, os.SEEK_END)
        size = stream.tell()
        stream.seek(max(0, size - 256 * 1024))
        data = stream.read().decode("utf-8", "replace")
    return data.splitlines()[-lines:]


def data_dir() -> Path:
    return DATA_DIR

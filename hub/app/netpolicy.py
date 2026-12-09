"""0.9.1 · Where a request comes from: the loopback listener (tunnel / tray), the local network or the internet."""
from __future__ import annotations

from fastapi import Request

from app.config import settings


def _on_local_listener(request: Request) -> bool:
    """True for requests that reached the loopback HTTP listener (cloudflared, tray). See server.LocalListener."""
    return (getattr(request, "scope", None) or {}).get("caneit_listener") == "local"


def _loopback(request: Request) -> bool:
    return (request.client.host if request.client else "") in ("127.0.0.1", "::1")


PROXY_MARKS = ("cf-ray", "cf-connecting-ip", "x-forwarded-for", "forwarded")


def client_ip(request: Request) -> str | None:
    host = request.client.host if request.client else None
    if (_on_local_listener(request) or host in ("127.0.0.1", "::1")) and request.headers.get("cf-connecting-ip"):
        return request.headers["cf-connecting-ip"][:64].strip()  # through the Cloudflare tunnel
    return host


def _is_https(request: Request) -> bool:
    if request.url.scheme == "https":
        return True
    # cloudflared reaches the loopback HTTP listener; Cloudflare's edge already terminated TLS.
    return (_on_local_listener(request) or _loopback(request)) and '"https"' in request.headers.get("cf-visitor", "")


TUNNEL_PREFIXES = ("/api/mobile/v1/", "/static/activar.js", "/legal/", "/static/legal.css", "/static/vendor/fonts/")
TUNNEL_EXACT = {"/activar", "/app/android", "/api/health", "/branding/logo"}


def _via_tunnel(request: Request) -> bool:
    """0.9.1: a request is from the tunnel when it reached the loopback listener carrying proxy headers.

    0.9.0 looked at the client address, but on that listener uvicorn replaces it with the X-Forwarded-For value
    that Cloudflare always sends, so the check never matched and «solo la app» let the whole panel through.
    """
    if not (_on_local_listener(request) or _loopback(request)):
        return False
    return any(h in request.headers for h in PROXY_MARKS)


def _public_client(request: Request) -> bool:
    """The caller is on the internet (not loopback, private, link-local or carrier NAT)."""
    import ipaddress
    if _via_tunnel(request):
        return True
    try:
        return ipaddress.ip_address((client_ip(request) or "").split("%")[0]).is_global
    except ValueError:
        return False


def _tunnel_path_allowed(path: str) -> bool:
    return path in TUNNEL_EXACT or path.startswith(TUNNEL_PREFIXES)


def internet_blocked(request: Request) -> bool:
    """0.9.1: from the internet only the phone API and the activation page answer, unless the administrator
    turned on «Permitir el panel desde internet» (and, through the tunnel, turned off «solo la app»)."""
    if _tunnel_path_allowed(request.url.path):
        return False
    if _via_tunnel(request) and settings.mobile_tunnel_app_only:
        return True
    return _public_client(request) and not settings.panel_allow_internet



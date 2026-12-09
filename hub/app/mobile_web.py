"""0.9.0 · Public pages for the phone: /activar (the link inside the QR) and the Android download.

/activar is what a phone's normal camera opens when it scans the QR, and what «Activar en este teléfono» opens
from the e-mail. The code stays in the URL fragment: the page reads it with JavaScript and hands it to the app
through the app's own link (caneitasistencia://activar?...). It is never sent to this server by the page.
"""
from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import FileResponse, HTMLResponse
from sqlalchemy.orm import Session

from app.config import data_path, settings
from app.db import get_db

router = APIRouter()
STATIC_DIR = Path(__file__).parent / "static"
APK_NAME = "CANE-IT-Asistencia.apk"


def android_apk() -> Path | None:
    """An APK uploaded to the data folder wins over the one shipped with the installer."""
    for candidate in (data_path(f"downloads/{APK_NAME}"), Path(__file__).parent / "downloads" / APK_NAME):
        if candidate.is_file():
            return candidate
    return None


@router.get("/activar", include_in_schema=False)
def activation_page():
    page = (STATIC_DIR / "activar.html").read_text(encoding="utf-8")
    return HTMLResponse(page, headers={"Cache-Control": "no-store", "Referrer-Policy": "no-referrer"})


@router.get("/api/mobile/v1/download-links")
def download_links(db: Session = Depends(get_db)):
    from app.mobile_enroll import ANDROID_PACKAGE, APP_SCHEME, _company
    from app.setup_wizard import branding
    brand = branding(db)
    return {
        "company": _company(db), "has_logo": bool(brand.get("has_logo")), "logo_url": brand["logo_url"], "primary_color": brand.get("primary_color"),
        "android": settings.mobile_android_url or ("/app/android" if android_apk() else None),
        "android_is_store": bool(settings.mobile_android_url),
        "ios": settings.mobile_ios_url or None,
        "scheme": APP_SCHEME, "android_package": ANDROID_PACKAGE,
    }


@router.get("/app/android", include_in_schema=False)
def android_download():
    path = android_apk()
    if not path:
        raise HTTPException(404, "La app para Android todavía no está disponible en este servidor.")
    return FileResponse(path, media_type="application/vnd.android.package-archive", filename=APK_NAME,
                        headers={"Cache-Control": "no-cache"})

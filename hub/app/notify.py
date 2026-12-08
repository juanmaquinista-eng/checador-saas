"""Outbound alerts: HTTPS webhook (Teams, Slack, Google Chat) and e-mail (SMTP)."""
from __future__ import annotations

import asyncio
import logging
import smtplib
import ssl
from email.message import EmailMessage

import httpx

from app.config import settings

LOGGER = logging.getLogger("caneit.attendance.notify")


def email_configured() -> bool:
    return bool(settings.smtp_host and settings.alert_email_to and (settings.smtp_from or settings.smtp_username))


def smtp_configured() -> bool:
    """SMTP is usable for messages to a specific person (password reset links)."""
    return bool(settings.smtp_host and (settings.smtp_from or settings.smtp_username))


def _send_email_sync(subject: str, body: str, to: str | None = None,
                     attachment: tuple[str, str, bytes] | None = None) -> None:
    message = EmailMessage()
    message["Subject"] = subject
    message["From"] = settings.smtp_from or settings.smtp_username
    message["To"] = to or ", ".join(a.strip() for a in settings.alert_email_to.replace(";", ",").split(",") if a.strip())
    message.set_content(body)
    if attachment:  # (file name, MIME type, bytes)
        maintype, _, subtype = attachment[1].partition("/")
        message.add_attachment(attachment[2], maintype=maintype, subtype=subtype, filename=attachment[0])
    context = ssl.create_default_context()
    if settings.smtp_port == 465:
        with smtplib.SMTP_SSL(settings.smtp_host, settings.smtp_port, context=context, timeout=20) as smtp:
            if settings.smtp_username:
                smtp.login(settings.smtp_username, settings.smtp_password)
            smtp.send_message(message)
        return
    with smtplib.SMTP(settings.smtp_host, settings.smtp_port, timeout=20) as smtp:
        if settings.smtp_starttls:
            smtp.starttls(context=context)
        if settings.smtp_username:
            smtp.login(settings.smtp_username, settings.smtp_password)
        smtp.send_message(message)


async def send_email(subject: str, body: str, to: str | None = None,
                     attachment: tuple[str, str, bytes] | None = None) -> None:
    await asyncio.to_thread(_send_email_sync, subject, body, to, attachment)


async def send_webhook(text_body: str, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
    async with httpx.AsyncClient(timeout=10, transport=transport) as client:
        response = await client.post(settings.alert_webhook_url, json={"text": text_body, "content": text_body})
        response.raise_for_status()


async def notify(subject: str, body: str, *, transport: httpx.AsyncBaseTransport | None = None) -> dict[str, str]:
    """Send through every configured channel. Never raises; returns the result per channel."""
    results: dict[str, str] = {}
    if settings.alert_webhook_url.startswith("https://"):
        try:
            await send_webhook(f"{subject}\n{body}", transport=transport)
            results["webhook"] = "enviado"
        except Exception as exc:
            results["webhook"] = f"error: {type(exc).__name__}: {str(exc)[:160]}"
            LOGGER.warning("No se pudo enviar la alerta por webhook: %s", exc)
    if email_configured():
        try:
            await send_email(subject, body)
            results["email"] = "enviado"
        except Exception as exc:
            results["email"] = f"error: {type(exc).__name__}: {str(exc)[:160]}"
            LOGGER.warning("No se pudo enviar la alerta por correo: %s", exc)
    return results

# CANE-IT Attendance Hub 0.9.3

Plataforma de checadas móviles integrada con Suprema BioStar X. Corre en un servidor Windows del cliente. La licencia
es un archivo firmado que no necesita internet. Los empleados checan con la app **CANE-IT Asistencia** (Android/iPhone),
que se activa con un código QR de un solo uso enviado por correo.

## Instalación en Windows
Ejecuta `CANE-IT-AttendanceHub-Setup-0.9.3.exe` y sigue el asistente; al terminar se abre la configuración web.
Detalles en la guía PDF que acompaña al instalador (`windows/guia/guia.html`).

## Desarrollo
```bash
python -m venv .venv && .venv/bin/pip install -r requirements-dev.txt
SECRET_KEY=$(python -c "import secrets;print(secrets.token_urlsafe(48))") \
BOOTSTRAP_ADMIN_PASSWORD='Cambiar-123!' uvicorn app.main:app --reload
python -m pytest -q
```
Con `CANEIT_DATA_DIR=<carpeta>` la app se comporta como instalada (`python caneit_server.py`): genera llave,
certificado y base en esa carpeta y abre el asistente en `https://localhost:8443/setup`.

## Construir el instalador
`windows/build.sh <python-nuget/tools> <wheels-win_amd64> <salida>` (Linux con `nsis`, `mingw-w64` y Node + Playwright
para la guía PDF).

## Estructura
- `app/`: FastAPI (portal, API móvil `/api/mobile/v1`, integración BioStar X, licencias, respaldos, panel Sistema).
- `app/mobile_enroll.py`, `app/mobile_web.py`: invitaciones con código QR, activación del teléfono, página `/activar` y descarga de la app.
- `app/downloads/CANE-IT-Asistencia.apk`: app para Android que se ofrece en `/app/android` (una copia en `<carpeta de datos>\downloads\` tiene prioridad).
- `app/server.py`: servidor HTTPS + HTTP de loopback usado por el servicio de Windows.
- `windows/`: instalador NSIS, servicio nativo `caneit-svc.c`, guía e iconos.
- `vendor/emisor-licencias.html`: emisor de licencias del proveedor, funciona sin internet (no se entrega al cliente).
- `scripts/license_tool.py`: lo mismo en línea de comandos (genkey, issue, show-request, inspect).
- `docs/historico/`: documentación de versiones anteriores.

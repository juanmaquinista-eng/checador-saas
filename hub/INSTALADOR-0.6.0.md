# CANE-IT Attendance Hub 0.6.0: instalador profesional para Windows

## Qué cambia para el cliente
- Un solo archivo `CANE-IT-AttendanceHub-Setup-0.6.0.exe` (21 MB) con asistente gráfico en español. Trae Python y
  todas las dependencias; no se instala nada más.
- Ya no hay archivos .bat ni ventanas de PowerShell. Todo se configura en el navegador.
- Servicio de Windows real «CANE-IT Attendance Hub» (`CANEITAttendanceHub`): arranque automático, reinicio si falla y
  ninguna ventana de consola. Lo hospeda `bin\caneit-svc.exe`, un programa nativo propio.
- HTTPS integrado (sin Caddy): certificado propio generado al instalar o uno de la empresa subido desde el panel.
- Asistente web de primera configuración en `https://localhost:8443/setup`: administrador, empresa y logotipo,
  BioStar X con prueba en vivo, Cloudflare Tunnel, licencia y primera sincronización.
- Nueva sección **Servicios y configuración**: servicios, bitácoras en vivo, identidad y reglas, puerto y
  certificado, túnel de Cloudflare (por token), respaldos con restauración, alertas por correo y webhook, y
  actualizaciones con respaldo y regreso automático a la versión anterior.
- Icono junto al reloj con el estado (verde/rojo) y accesos rápidos.
- (0.6.1) App «Administrador de servicios CANE-IT»: ventana propia (Microsoft Edge en modo aplicación, sin barra de
  direcciones) que corre aparte del servicio, por eso puede detener, iniciar, instalar y desinstalar también el servicio
  principal. Pide permisos de administrador al abrirse y solo escucha en 127.0.0.1 con una llave de un solo uso.
- Se desinstala desde «Aplicaciones instaladas» y pregunta si conservar los datos.

## Dónde queda cada cosa
| Qué | Ruta |
|---|---|
| Programa (solo lectura) | `C:\Program Files\CANE-IT\Attendance Hub` |
| Datos: base, respaldos, bitácoras, llaves | `C:\ProgramData\CANE-IT\AttendanceHub` (solo SYSTEM y administradores) |
| Configuración | En la base de datos; contraseñas y token cifrados (`security\settings.key`) |
| Bitácora del servicio | `logs\service.log`; aplicación en `logs\caneit-app.jsonl` |

Puertos: HTTPS 8443 (configurable) para la red local, y `127.0.0.1:8780` solo para cloudflared y el icono.

## Cómo se construye (vendor)
`windows/build.sh <python-nuget/tools> <wheels win_amd64> <salida>` en Linux con makensis y mingw-w64.
Los wheels se bajan con `pip download --platform win_amd64 --python-version 3.13 --only-binary=:all:`.

## Pendiente de probar en Windows real
1. Instalación, servicio, firewall y apertura del asistente en Windows 10/11 o Server.
2. Icono de bandeja, reinicio con UAC y desinstalación conservando y sin conservar datos.
3. Actualización desde el panel (necesita un instalador 0.6.1 para probar) y restauración de respaldos.
4. Instalación del túnel por token (descarga de cloudflared desde GitHub y verificación de firma).
5. Lo pendiente de 0.5.0: códigos de evento y T&A con dispositivo virtual en el BioStar X del cliente.

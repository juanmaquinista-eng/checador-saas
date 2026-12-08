# CANE-IT Attendance Hub 0.5.0: cumplimiento del documento de arquitectura

Tomé como base el documento «Arquitectura técnica · Versión 0.3.9». Esta tabla resume, punto por punto, qué
hace el código hoy. Lo marcado **Probado** tiene pruebas automáticas (166 en total). Lo marcado **Piloto** solo
se puede confirmar en un servidor Windows y un BioStar X reales.

## Matriz de estado (sección 14 del documento)

| Área | Estado en 0.5.0 | Evidencia |
|---|---|---|
| Cloudflare Tunnel | Implementado | `setup_cloudflare_tunnel_windows.ps1`, pruebas de configuración · **Piloto** |
| Access por IP de sucursal | Implementado (panel) | El panel exige el JWT de Access. La app móvil usa un hostname aparte, ver abajo · **Piloto** |
| Caddy + Origin CA | Implementado | `noTLSVerify: false` probado · **Piloto** |
| FastAPI en loopback | Implementado | Ya venía de 0.3.x · **Piloto** |
| JWT / Argon2 | Implementado | Login, bloqueo por intentos, tokens móviles revocables · **Probado** |
| Roles y permisos | **Nuevo**: supervisores con alcance | Pruebas negativas por endpoint · **Probado** |
| Geocercas / GPS | Implementado | Radio, precisión, días y horario · **Probado** |
| Orden de operaciones | **Nuevo** | Entrada → comida → regreso → salida · **Probado** |
| Anomalías | **Nuevo** | Desplazamiento imposible y cambio de teléfono · **Probado** |
| Sincronización de empleados | Implementado | Fuente única BioStar X, sin duplicados · **Probado** (simulado) · **Piloto** |
| Importación de eventos | Implementado | Dispositivo virtual + Event Log API · **Piloto** (licencia) |
| Cola / reintentos / conciliación | Implementado (outbox transaccional) | **Probado** |
| PostgreSQL | **Nuevo**: migración asistida | `MIGRAR-A-POSTGRESQL.bat` · **Piloto** |
| Migraciones versionadas + rollback | **Nuevo** | Respaldo previo y transacción real · **Probado** |
| Respaldos automáticos | **Nuevo** | Diario, retención y restauración con `db_tool.py` · **Probado** |
| Observabilidad | **Nuevo** | Bitácora JSON con rotación, `X-Request-ID`, panel de salud y webhook · **Probado** |
| Privacidad | **Nuevo** | Aviso, aceptación, retención y exportación ARCO · **Probado** |
| Instalador Windows | Implementado | Instalación limpia, actualización y desinstalación con preservación · **Piloto** |

## Supervisores

- El administrador crea al supervisor en **Supervisores** y le asigna departamentos o grupos de usuarios de
  BioStar X.
- El supervisor ve solo a esa gente: directorio, checadas, reportes, alertas y teléfonos. Si tiene permiso,
  habilita la checada móvil y libera teléfonos. También existe un perfil de solo consulta.
- No entra a configuración, integración, licencias, salud ni respaldos. El servidor lo valida en cada
  endpoint; no basta con ocultar los botones.

## Orden de checadas

| Última checada | Permitido después |
|---|---|
| ninguna / salida | entrada |
| entrada | salida o inicio de comida |
| inicio de comida | regreso de comida |
| regreso de comida | salida o inicio de comida |

Si alguien olvida checar su salida, tras `SHIFT_MAX_HOURS` (16 h) puede volver a checar entrada. El motivo del
rechazo queda en la bitácora de intentos.

## Respaldos y PostgreSQL

- Hay un respaldo automático diario a las `BACKUP_HOUR` (2:00) en `backups/`, y otro antes de cada actualización
  de la base. Se conservan `BACKUP_RETENTION_DAYS` días y siempre quedan al menos los últimos 3.
- `RESPALDAR-BASE.bat` crea un respaldo al momento. Para restaurar, detén CANE-IT y ejecuta
  `.venv\Scripts\python.exe scripts\db_tool.py restore --file <archivo>`. Antes de reemplazarla, guarda una
  copia de la base actual.
- Para pasar a PostgreSQL: instala PostgreSQL 15+, crea una base vacía, detén CANE-IT y ejecuta
  `MIGRAR-A-POSTGRESQL.bat`. El script copia y verifica todo, y luego te indica la línea `DATABASE_URL` que
  debes poner en `.env`. La base SQLite original no se toca.

## Salud y alertas

En **Salud y respaldos** se revisan cada capa: base de datos, disco, API, Caddy, túnel, BioStar X, la cola hacia
BioStar X, la sincronización de empleados, la lectura de eventos, los respaldos y la licencia. La revisión corre
cada 5 minutos. Si configuras `ALERT_WEBHOOK_URL` (HTTPS de Teams, Slack o Google Chat), llega un aviso solo
cuando una capa empieza a fallar o se recupera.

La bitácora está en `logs/caneit-app.jsonl`, con rotación de 10 MB × 10 archivos. Cada línea lleva el
`request_id`, que también se devuelve en el encabezado `X-Request-ID` y permite seguir una solicitud de punta a
punta. Las contraseñas y los tokens se ocultan antes de escribirse.

## Privacidad

- El aviso inicial es una **plantilla**. Cada cliente debe revisarlo con su área legal y editarlo en **Salud y
  respaldos**. Cada versión nueva vuelve a pedir la aceptación de todos los empleados.
- Ningún empleado puede checar sin haber aceptado el aviso, ni en la web ni en la app.
- La ubicación exacta se borra a los `LOCATION_RETENTION_DAYS` (365) días. La checada no se borra: se conservan
  quién, cuándo, qué geocerca y a qué distancia. Los intentos rechazados se borran a los
  `REJECTED_ATTEMPT_RETENTION_DAYS` (180) días.
- Exportación por empleado, para solicitudes ARCO: `GET /api/admin/privacy/employees/{id}/export`.

## Celulares con datos móviles (riesgo de la sección 5)

Con la política de Access por IP, un teléfono con LTE/5G no llega al servidor. En 0.5.0, el asistente
`CONFIGURAR-CLOUDFLARE.bat` pide un **segundo hostname opcional** (por ejemplo `movil.empresa.com`):

- Ese hostname solo publica `/api/mobile/v1/*`. Cualquier otra ruta responde 404 desde el propio cloudflared,
  así que el panel nunca queda expuesto ahí.
- La API móvil se protege con usuario y contraseña, bloqueo por intentos, un teléfono por empleado, tokens que
  rotan, 120 solicitudes por minuto por IP y todas las reglas de geocerca, horario y orden.
- Recomendado: en Cloudflare → Security → WAF, crear una regla de *Rate limiting* para ese hostname.
- El panel administrativo sigue igual: Access + IP de sucursales + JWT validado en el origen.

## Pendiente de piloto (no se puede probar fuera del cliente)

1. Instalación limpia y actualización desde 0.3.9 en Windows 10/11.
2. Que el módulo T&A de BioStar X tome las checadas del dispositivo virtual, y que los códigos de evento
   correspondan a los checadores del cliente.
3. Pruebas de Cloudflare Access desde una IP autorizada, una no autorizada y una red celular (hostname móvil).
4. Restaurar un respaldo real y migrar a PostgreSQL con datos del cliente.

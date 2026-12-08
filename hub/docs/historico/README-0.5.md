# CANE-IT | Middleware de asistencia móvil para Suprema BioStar X

**Versión:** 0.3.9 · **Estado:** laboratorio Windows con HTTPS obligatorio, Cloudflare Tunnel para sucursales, certificados TLS durante instalación, directorio BioStar X, permisos móviles y cola durable de eventos  
**Idioma de interfaz:** español  
**Backend:** CPython 3.11–3.15, FastAPI, Pydantic 2, SQLAlchemy 2  
**Base de datos de despliegue:** PostgreSQL + PostGIS (la versión actual calcula distancias en el backend mediante Haversine)  
**Interfaz:** panel web adaptable a escritorio, tablet y móvil; no es todavía una aplicación nativa publicada en App Store / Google Play.

## Pruebas en Windows (perfil recomendado para este proyecto)

La versión 0.3.9 incorpora HTTPS obligatorio en Windows y Cloudflare Tunnel para publicar el servicio sin puertos entrantes. Incluye certificado Cloudflare Origin CA, JWT de Cloudflare Access validado en el origen, allowlist de IP WAN por sucursal, servicio Cloudflared y diagnóstico. También conserva los perfiles ACME/CA interna/PEM para otros escenarios. También incluye alta de administrador, configuración BioStar X desde GUI, permisos móviles, cola durable, conciliación, administración de servicios, desinstalación y restauración. Para probar la interfaz y el middleware localmente no se necesita Docker ni PostgreSQL:

Ejecuta `INSTALAR-WINDOWS.bat`; el asistente solicita crear el administrador y configura obligatoriamente HTTPS/Caddy. Después ejecuta `INICIAR-WINDOWS.bat`.

Accede mediante la URL HTTPS que muestra el instalador (ACME público, CA interna, PEM o Cloudflare Tunnel + Origin CA). Para el escenario de sucursales, Cloudflare Access limita el acceso a las IP WAN autorizadas. Uvicorn permanece en `127.0.0.1:8000` como upstream privado y no debe abrirse directamente en el navegador ni en el Firewall. La primera instalación solicita el usuario, nombre completo y contraseña del administrador. La contraseña se captura sin mostrarla y debe tener al menos 8 caracteres, una mayúscula, letras, números y un carácter especial. Si el instalador detecta un administrador existente, conserva sus credenciales. El `.env` local guarda la contraseña inicial codificada en Base64 (no cifrada) y el instalador restringe sus permisos NTFS. Para ejecutar las pruebas automatizadas en Windows, abre otra ventana de PowerShell y ejecuta `PROBAR-WINDOWS.bat` o `.\scripts\test_windows.ps1`.

Consulta [README-WINDOWS.md](README-WINDOWS.md) para requisitos, troubleshooting y pasos completos; [WINDOWS-ADMIN-SETUP-0.3.7.md](WINDOWS-ADMIN-SETUP-0.3.7.md) explica el alta inicial del administrador; [WINDOWS-BIOSTAR-CONFIG-GUI-0.3.6.md](WINDOWS-BIOSTAR-CONFIG-GUI-0.3.6.md) explica cómo configurar el servidor desde la interfaz, y [WINDOWS-BIOSTAR-OUTBOX-0.3.3.md](WINDOWS-BIOSTAR-OUTBOX-0.3.3.md) describe la transferencia de eventos. Las pruebas del proyecto deben ejecutarse desde Windows conforme al flujo anterior; el paquete también incluye tests unitarios y API sin llamadas reales a Nominatim.

## HTTPS obligatorio en Windows (0.3.9)

En Windows, todo el tráfico de navegador y cliente hacia el middleware usa HTTPS. Caddy termina TLS, envía `X-Forwarded-Proto` y hace reverse proxy hacia Uvicorn, que escucha únicamente en loopback. Este diseño mantiene la API fuera de la red y evita una segunda exposición del puerto de aplicación. Caddy establece por defecto `X-Forwarded-Proto`/`X-Forwarded-For` y omite valores de esos encabezados que lleguen falsificados desde el cliente; Uvicorn solo confía en el proxy `127.0.0.1`. [Documentación de encabezados del proxy inverso de Caddy](https://caddyserver.com/docs/caddyfile/directives/reverse_proxy).

El asistente Windows ofrece cuatro perfiles: ACME público; CA interna; certificado PEM; o Cloudflare Tunnel + Origin CA (recomendado para acceso desde sucursales específicas sin abrir puertos entrantes). Caddy automatiza la obtención y renovación de certificados públicos cuando DNS y puertos son alcanzables. La CA interna debe distribuirse a los dispositivos que accedan al sitio. [HTTPS automático de Caddy](https://caddyserver.com/docs/automatic-https), [desafíos ACME](https://caddyserver.com/docs/automatic-https#dns-challenge) y [CA interna](https://caddyserver.com/docs/automatic-https#local-https).

La instalación crea reglas de Firewall solo para los puertos de Caddy. La API privada no recibe regla de entrada. En producción, el backend devuelve HTTP 426 para solicitudes HTTP que no sean el endpoint local `/api/health`; HSTS se emite solo cuando la petición llega a FastAPI con esquema HTTPS. La configuración y datos TLS se conservan durante la desinstalación en modo de preservación.

Guías paso a paso: [WINDOWS-HTTPS-0.3.9.md](WINDOWS-HTTPS-0.3.9.md), [WINDOWS-CLOUDFLARE-0.3.9.md](WINDOWS-CLOUDFLARE-0.3.9.md) y [DNS-MIGRATION-CLOUDFLARE-0.3.9.md](DNS-MIGRATION-CLOUDFLARE-0.3.9.md).

## Cloudflare Tunnel para sucursales (0.3.9)

El perfil recomendado para publicar el sistema desde Windows es **Cloudflare Tunnel + Cloudflare Origin CA**. Cloudflare Access permite únicamente las IP WAN públicas de sucursales y `cloudflared` vuelve a validar el JWT (Team name + AUD) antes de enviar tráfico a Caddy. No se abren puertos entrantes en router/Firewall. El dominio debe estar activo en Cloudflare y la app Self-hosted/Allow IP ranges debe quedar creada antes de que el instalador publique el CNAME.

Consulta [WINDOWS-CLOUDFLARE-0.3.9.md](WINDOWS-CLOUDFLARE-0.3.9.md) y [DNS-MIGRATION-CLOUDFLARE-0.3.9.md](DNS-MIGRATION-CLOUDFLARE-0.3.9.md). Las WAN de sucursales deben ser públicas y estables; LTE/5G o redes fuera de allowlist serán denegadas.

## 1. Objetivo

Proporcionar un middleware separado de BioStar X que reciba checadas móviles, valide en el servidor la identidad del empleado, la geocerca, el horario y la precisión de ubicación, registre evidencias y sincronice los eventos aceptados con BioStar X cuando la integración esté habilitada.

El middleware conserva su propia bitácora de asistencia. Por ello, una interrupción o indisponibilidad de BioStar X no borra una checada que ya fue validada localmente. Los eventos no sincronizados quedan visibles para revisión.

## 2. Arquitectura

```text
Navegador móvil / futura app nativa
              |
          HTTPS / REST
              |
        FastAPI Middleware
      /        |          \
  Seguridad  Geofence   Attendance
      |        |          |
      +---- PostgreSQL ---+
              |
       BioStar X Connector
         /          \
        /            \
POST /api/v2/     Outbox persistente
users/search      + worker por lotes
    |                  |
Directorio espejo  POST /api/events/import
 (solo lectura)    POST /api/events/search
                        |
                   Virtual Device X
                  (registro de eventos)
```

### Componentes

- **Autenticación:** tokens JWT de vida corta; contraseñas con hash Argon2; roles administrador, supervisor y empleado.
- **Geocercas:** centro, radio, usuarios autorizados, días permitidos y ventana horaria.
- **Motor de asistencia:** entrada, salida, inicio de comida y regreso de comida.
- **Auditoría:** registro de cambios administrativos, checadas aceptadas e intentos rechazados.
- **Conector BioStar X:** sesión `bs-session-id`, verificación TLS, importación por lotes y lectura de conciliación.
- **Outbox de eventos:** cada checada y su fila de transferencia se guardan en una sola transacción local; el worker utiliza reservas temporales, reintentos progresivos y conciliación para evitar reenvíos ciegos.
- **Interfaz gráfica:** resumen, personal, GIS, checadas e integración.
- **GIS:** mapas Leaflet/OpenStreetMap, búsqueda explícita de direcciones, geocodificación inversa, ubicación del administrador, vista previa del radio, edición de geocercas y consulta de checadas por sucursal, empleado y periodo.

## 3. Requisitos

- Para laboratorio: Windows 10/11, Python 3.11 a 3.15 de 64 bits (el requisito `tzdata` incluye la base de zonas horarias IANA para Windows) y Microsoft Edge o Google Chrome.
- Para despliegue productivo: Docker Engine y Docker Compose plugin; servidor con soporte para PostgreSQL/PostGIS y proxy HTTPS. La instalación local Windows utiliza SQLite y no sustituye la arquitectura de producción.
- Certificado TLS válido en el proxy inverso que publique la aplicación.
- BioStar X accesible desde el middleware por HTTPS.
- En BioStar X: usuario de servicio con permisos mínimos necesarios.
- Para importar eventos: licencia **BioStar X Event Log API**.

## 4. Instalación con Docker Compose

1. Copia el proyecto al servidor.
2. Crea el archivo de configuración:

   ```bash
   cp .env.example .env
   ```

3. Edita `.env`. Sustituye todas las claves de ejemplo. Genera `SECRET_KEY` con:

   ```bash
   python -c "import secrets; print(secrets.token_urlsafe(64))"
   ```

4. Ajusta la zona horaria. Para Chihuahua:

   ```env
   APP_TIMEZONE=America/Chihuahua
   ```

5. Configura la conexión con PostgreSQL. `POSTGRES_PASSWORD` y la contraseña de `DATABASE_URL` deben coincidir.
6. Configura BioStar X, manteniendo `BIOSTAR_SYNC_ENABLED=false` durante la primera instalación.
7. Inicia los servicios:

   ```bash
   docker compose up -d --build
   docker compose logs -f middleware
   ```

8. Publica `127.0.0.1:8000` detrás de Nginx, Caddy o un proxy corporativo con TLS. No expongas el puerto 8000 directamente a Internet. En el instalador Windows, Caddy se configura automáticamente como único punto de entrada HTTPS.
9. Ingresa al portal por HTTPS. La cuenta inicial corresponde a `BOOTSTRAP_ADMIN_USERNAME` y a `BOOTSTRAP_ADMIN_PASSWORD` o `BOOTSTRAP_ADMIN_PASSWORD_B64` (utilizada por el instalador Windows).

El primer arranque crea al administrador inicial si todavía no existe un administrador. La contraseña inicial debe contener al menos 8 caracteres, una mayúscula, letras, un número y un carácter especial no blanco. En Windows, el instalador solicita y confirma la contraseña. La forma Base64 usada en `.env` es codificación, no cifrado; se aplican permisos NTFS restringidos al archivo. En producción, conserva secretos en un gestor apropiado.

Para respaldar la base de datos, programa `pg_dump` sobre el servicio de PostgreSQL y valida periódicamente la restauración. Por ejemplo: `docker compose exec -T db pg_dump -U attendance attendance > attendance-backup.sql`. El respaldo debe almacenarse cifrado y fuera del servidor principal.

## 5. Configuración BioStar X

CANE-IT utiliza dos flujos independientes con BioStar X:

- **Directorio de empleados (solo lectura):** importa la identidad y el estado de los empleados. BioStar X sigue siendo la fuente maestra; CANE-IT no cambia usuarios, contraseñas, PIN, tarjetas, biometría, grupos ni permisos de puertas.
- **Eventos de asistencia (escritura):** importa checadas aceptadas mediante un dispositivo virtual. Este flujo permanece desactivado hasta validar la instalación, los códigos T&A y la licencia requerida.

| Variable | Descripción |
|---|---|
| `BIOSTAR_BASE_URL` | URL base HTTPS de BioStar X, sin `/api` al final |
| `BIOSTAR_USERNAME` | Usuario de servicio de BioStar X |
| `BIOSTAR_PASSWORD` | Contraseña del usuario de servicio |
| `BIOSTAR_VERIFY_TLS` | Mantener `true`; no desactivar la validación TLS |
| `BIOSTAR_TIMEOUT_SECONDS` | Tiempo máximo de cada solicitud |
| `BIOSTAR_USER_SYNC_ENABLED` | Habilita la sincronización periódica del directorio |
| `BIOSTAR_USER_SYNC_INTERVAL_MINUTES` | Periodicidad automática, de 5 a 1,440 minutos (predeterminado: 15) |
| `BIOSTAR_USER_GROUP_ID` | ID numérico del grupo consultado por `POST /api/v2/users/search`; valida el grupo que incluya a tu personal |
| `BIOSTAR_SYNC_ENABLED` | Habilita el envío de eventos de asistencia a BioStar X; es independiente del directorio |
| `BIOSTAR_VIRTUAL_DEVICE_ID` | ID único de dispositivo virtual, rango 100001–999999 |
| `BIOSTAR_DEVICE_GROUP_ID` | Grupo existente al que se asociará el dispositivo virtual |
| `BIOSTAR_TNA_KEYS_JSON` | Mapeo opcional de tipo de checada a clave T&A |

### Sincronizar el directorio de empleados

1. Crea en BioStar X una cuenta de servicio con permisos mínimos de consulta de usuarios. No uses una cuenta administradora personal.
2. En `.env`, configura `BIOSTAR_BASE_URL`, `BIOSTAR_USERNAME`, `BIOSTAR_PASSWORD` y conserva `BIOSTAR_VERIFY_TLS=true`.
3. Establece `BIOSTAR_USER_GROUP_ID` con el grupo correcto. La colección Postman oficial documenta `POST /api/v2/users/search` con `limit=0` y filtro de grupo. `limit=0` solicita todos los registros del grupo consultado; no presupongas que el ID `1` incluye a todos los empleados de tu organización sin comprobar tu estructura.
4. Reinicia el middleware. Inicia sesión como administrador y abre **Directorio de empleados BioStar X**.
5. Pulsa **Sincronizar ahora** para la primera importación. Revisa el total, altas, cambios, sin cambios y errores. El historial queda guardado en CANE-IT.
6. La sincronización periódica está habilitada por defecto, si hay credenciales completas. Se ejecuta después de transcurrido el intervalo configurado (15 minutos por defecto). Puedes desactivarla con `BIOSTAR_USER_SYNC_ENABLED=false`; la sincronización manual sigue disponible.

La sincronización solo actualiza los campos de directorio permitidos y el nombre visible de una cuenta CANE-IT ya vinculada. No se almacenan PIN, contraseñas de BioStar X, tarjetas ni plantillas biométricas. El espejo local incluye ID, nombre, correo, teléfono, departamento, puesto, grupo, estado y vigencia.

**Alcance y seguridad:** un usuario deshabilitado, vencido o con fecha de inicio futura en BioStar X no puede checar en CANE-IT después de que ese estado se reciba en la siguiente sincronización. Los registros que no aparezcan en una respuesta no se deshabilitan ni eliminan automáticamente: esto evita suspensiones masivas si el usuario de servicio pierde permisos o se configura un grupo equivocado. Revisa el grupo consultado y el historial de sincronización.

### Crear y autorizar una cuenta móvil

1. En el directorio, localiza al empleado y pulsa **Crear cuenta**.
2. Define un nombre de usuario y una contraseña inicial exclusivos de CANE-IT (mínimo 12 caracteres). No son las credenciales de BioStar X.
3. Selecciona los tipos de movimiento permitidos: entrada, salida, inicio de comida y regreso de comida.
4. Asigna una o varias geocercas activas.
5. Define, opcionalmente, fecha y hora de inicio y vencimiento de la autorización.
6. Marca **Habilitar checadas móviles** y guarda. Si el usuario no está vigente en BioStar X o no tiene geocerca autorizada, el servidor rechazará la activación.

Para una cuenta existente, **Configurar** permite ajustar los permisos o establecer una nueva contraseña. El botón **Suspender cuenta** desactiva el inicio de sesión CANE-IT sin cambiar el estado físico del empleado en BioStar X. Los cambios de cuentas y permisos quedan registrados en auditoría.

### Envío de eventos de asistencia a BioStar X

Este es un flujo aparte. Primero valida la integración del directorio. Después:

1. Confirma el ID de un grupo de dispositivos válido.
2. Crea el dispositivo virtual desde la interfaz del middleware.
3. Comprueba en BioStar X que el dispositivo virtual esté registrado.
4. Ejecuta una checada piloto y revisa el evento en BioStar X.
5. Configura `BIOSTAR_VIRTUAL_DEVICE_ID`, confirma el ID de grupo y los valores reales de T&A en tu instalación.
6. Mantén `BIOSTAR_SYNC_ENABLED=false` hasta probar un evento. Cuando habilites `BIOSTAR_SYNC_ENABLED=true` y reinicies CANE-IT, las nuevas checadas se guardarán primero en `punches` y en `event_outbox`; el worker las enviará por lotes.
7. Revisa **Integración → Cola de eventos**. `Aceptado` indica que la API respondió correctamente; `Verificado` indica que `/api/events/search` encontró el evento. `Resultado incierto` nunca se reenvía automáticamente.

**Importante sobre Time & Attendance:** la importación documenta eventos `4088` (Access Granted) y `6400` (Access Denied), además del campo opcional `tna_key`. La importación requiere la licencia **Event Log API**. La documentación de Suprema indica que los dispositivos virtuales pueden importar y consultar eventos, pero no se pueden seleccionar como dispositivos en la configuración nativa de T&A. Por ello CANE-IT conserva la bitácora y los cálculos de asistencia como registro maestro; no se promete que los eventos virtuales alimenten automáticamente los cálculos nativos de BioStar X.

Ejemplo de mapeo opcional (solo después de confirmar los IDs de transacción T&A reales):

```env
BIOSTAR_TNA_KEYS_JSON={"entry":"1","exit":"2","break_start":"3","break_end":"4"}
```

No uses estos valores de ejemplo sin validarlos en tu instancia.

## 6. Operación de la interfaz

### Directorio y cuentas móviles

- Consultar y sincronizar manualmente el directorio de BioStar X; también puede ejecutarse una sincronización periódica.
- Buscar empleados por nombre, ID, departamento y correo; consultar la fecha y el resultado de sincronizaciones recientes.
- Crear credenciales independientes de CANE-IT y vincularlas al ID de BioStar X.
- Habilitar o suspender checadas móviles, elegir tipos de movimiento, geocercas permitidas y vigencia.
- Suspender el acceso a CANE-IT sin modificar privilegios de acceso físico en BioStar X.
- Las contraseñas se almacenan como hash Argon2 y nunca se muestran.

### Geocercas

- Crear geocerca haciendo clic en el mapa o introduciendo coordenadas.
- Definir radio entre 20 y 5,000 metros.
- Restringir por IDs internos de empleados (vacío significa todos).
- Configurar días y horario. Se admiten turnos nocturnos que cruzan medianoche.
- La zona horaria que usa el servidor se define con `APP_TIMEZONE`.

### Checadas

- Entrada, salida, inicio de comida y regreso de comida.
- El servidor establece la hora oficial; no confía en la hora del teléfono. La ubicación se solicita al momento de pulsar una checada; esta versión no realiza rastreo continuo en segundo plano.
- Exportación CSV desde el panel de administración.
- Intentos rechazados quedan registrados para auditoría.

## 7. Endpoints principales

| Método | Ruta | Acceso | Función |
|---|---|---|---|
| `POST` | `/api/auth/login` | Público | Iniciar sesión |
| `GET` | `/api/auth/me` | Autenticado | Usuario de sesión |
| `GET` | `/api/dashboard` | Autenticado | Indicadores |
| `GET` | `/api/admin/biostar/employees` | Administrador | Consultar directorio local y estado de vinculación |
| `POST` | `/api/admin/biostar/sync` | Administrador | Ejecutar sincronización manual del directorio |
| `GET` | `/api/admin/biostar/sync-runs` | Administrador | Historial de sincronizaciones |
| `POST` | `/api/admin/biostar/employees/{id}/mobile-account` | Administrador | Crear cuenta CANE-IT independiente y permisos iniciales |
| `PUT` | `/api/admin/biostar/employees/{id}/mobile-access` | Administrador | Actualizar permisos y/o contraseña móvil |
| `GET/POST` | `/api/admin/users` | Administrador | Listar / crear cuentas locales (ruta heredada) |
| `GET/POST` | `/api/admin/geofences` | Autenticado / administrador | Consultar / crear geocercas |
| `PUT/DELETE` | `/api/admin/geofences/{id}` | Administrador | Editar / desactivar geocerca |
| `POST` | `/api/mobile/punch` | Empleado | Registrar checada |
| `GET` | `/api/admin/punches` | Autenticado | Consultar checadas propias o globales según rol |
| `GET` | `/api/admin/attempts` | Administrador | Consultar intentos rechazados |
| `POST` | `/api/admin/integrations/biostar/test` | Administrador | Probar autenticación BioStar X |
| `POST` | `/api/admin/integrations/biostar/virtual-device` | Administrador | Crear dispositivo virtual |
| `GET` | `/api/admin/integrations/biostar/outbox/summary` | Administrador | Resumen de transferencias pendientes, aceptadas y verificadas |
| `GET` | `/api/admin/integrations/biostar/outbox` | Administrador | Consultar cola de eventos |
| `POST` | `/api/admin/integrations/biostar/outbox/process` | Administrador | Procesar cola y conciliar resultados |
| `POST` | `/api/admin/integrations/biostar/outbox/{id}/reconcile` | Administrador | Verificar un evento aceptado o incierto |
| `POST` | `/api/admin/integrations/biostar/outbox/{id}/retry` | Administrador | Reencolar un evento; requiere confirmación si el resultado fue ambiguo |
| `GET` | `/api/admin/export.csv` | Administrador | Exportar checadas |
| `GET` | `/api/gis/config` | Autenticado | Configuración pública de mapas |
| `GET` | `/api/admin/gis/search` | Administrador | Buscar direcciones (acción explícita, sin autocompletado) |
| `GET` | `/api/admin/gis/reverse` | Administrador | Coordenadas a dirección aproximada |
| `GET` | `/api/admin/gis/activity` | Administrador | Filtrar checadas por geocerca, empleado y periodo |

En desarrollo, Swagger está disponible en `/api/docs`. Se desactiva en `APP_ENV=production`.

## Módulo GIS de la versión 0.2.4

La interfaz administra geocercas sobre OpenStreetMap. El mapa utiliza Leaflet y la plantilla de mosaicos estándar `https://tile.openstreetmap.org/{z}/{x}/{y}.png`, con atribución visible y enlace a la licencia. El encabezado `Referrer-Policy` es `strict-origin-when-cross-origin` para no bloquear el `Referer` requerido por el servicio de mosaicos.

La búsqueda de direcciones y la geocodificación inversa se ejecutan desde el backend a través de Nominatim. No se usa autocompletado: el administrador escribe una consulta y pulsa **Buscar dirección**. Las respuestas se guardan en la tabla `geocode_cache`; las peticiones se serializan con un intervalo mínimo de 1.1 segundos por proceso. La interfaz permite seleccionar resultados, clic sobre el mapa, usar ubicación del navegador, ajustar el radio, editar geocercas y filtrar checadas por sucursal, empleado y periodo.

La vista de actividad representa posiciones de checadas ya registradas; no es rastreo en vivo. La geocodificación inversa devuelve una dirección aproximada, no una validación postal o catastral.

**Uso responsable de los servicios públicos:** los mosaicos y Nominatim son servicios comunitarios sin garantía de disponibilidad. Nominatim limita el uso público a una solicitud por segundo y no permite autocompletado. Por ello, no se realizan búsquedas por tecla ni cargas masivas. Antes de ofrecer la plataforma como SaaS de alto volumen, cambia a un proveedor geográfico comercial o aloja tu propia instancia de Nominatim. Configura la identificación de la aplicación y un contacto válido en `GIS_GEOCODING_USER_AGENT`.

Variables de configuración GIS y guía de Windows: consulta [README-WINDOWS.md](README-WINDOWS.md) y `.env.windows.example`.

## 8. Seguridad actual y controles pendientes

### Implementado en este MVP

- TLS obligatorio para la URL de BioStar X y verificación de certificados activa por defecto.
- Secretos solo mediante variables de entorno; no se devuelven a la interfaz.
- Contraseñas con Argon2.
- JWT con expiración y roles.
- Limitación básica de intentos fallidos de inicio de sesión por proceso.
- Validación conservadora de coordenadas, radio y precisión GPS: exige que la distancia al centro más el margen de precisión reportado no exceda el radio.
- Registro de intentos rechazados y auditoría administrativa.
- Clave de idempotencia para evitar duplicar una checada por reenvío del mismo cliente.
- Cabeceras defensivas, política CSP y bloqueo de caché.
- Contenedor ejecutado con usuario no privilegiado.
- Base de datos persistente con volumen Docker.

### Requiere endurecimiento antes de despliegue masivo

- Sustituir el limitador de inicio de sesión en memoria por Redis o un gateway compartido si hay varias réplicas.
- Añadir MFA para administradores, rotación de secretos y gestión centralizada de claves.
- Integrar Apple App Attest / DeviceCheck y Google Play Integrity desde aplicaciones nativas. El navegador no puede ofrecer las mismas garantías.
- Añadir monitoreo, alertas, copias de seguridad automáticas y pruebas de restauración.
- Definir retención y borrado de coordenadas y evidencias conforme a la política de privacidad aplicable.
- Realizar pruebas de penetración, revisión de dependencias y pruebas de carga.
- Configurar proxy inverso con TLS, firewall, VPN administrativa y restricción de red hacia BioStar X.

## 9. Limitaciones conocidas y advertencias

1. **No es todavía una app nativa.** La interfaz web es adaptable a iOS y Android y permite obtener ubicación desde el navegador en un contexto HTTPS. Para distribución y controles de integridad más fuertes se debe desarrollar una app Flutter que consuma este middleware.
2. **GPS no equivale a prueba absoluta de presencia.** El middleware rechaza precisiones insuficientes y el indicador `mock_location` cuando un cliente compatible lo reporta; un navegador manipulado puede falsificar esos datos. En producción se recomienda combinar app nativa con atestación, señales de riesgo y, en instalaciones sensibles, QR dinámico o Wi-Fi corporativo.
3. **La sincronización externa no tiene idempotencia transaccional garantizada por el ejemplo de API de Suprema.** Un timeout ambiguo puede requerir consultar BioStar X antes de reenviar manualmente, para evitar duplicados.
4. **El evento importado es de registro de eventos.** No se afirma que todos los tipos de movimiento llenen automáticamente el reporte de T&A. El mapeo de `tna_key` y los resultados de TA deben probarse con la configuración real.
5. **La administración de usuarios de BioStar X es de solo lectura.** CANE-IT importa el directorio y administra cuentas y permisos móviles independientes; no crea, edita ni elimina los usuarios ni los privilegios físicos de Suprema.
6. **Migraciones:** el MVP crea tablas al arrancar. Antes de actualizaciones de esquema en producción debe añadirse Alembic y un procedimiento de migración y respaldo.

## 10. Pruebas

Instala dependencias en un entorno virtual y define variables obligatorias:

```bash
python -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
export SECRET_KEY="$(python -c 'import secrets; print(secrets.token_urlsafe(64))')"
export BOOTSTRAP_ADMIN_PASSWORD='Prueba-Segura-2026-Para-Laboratorio'
export DATABASE_URL='sqlite:///./test-attendance.db'
pytest -q
```

Las pruebas incluidas cubren distancia geográfica, ventanas horarias regulares/nocturnas y construcción del payload UTC para importación de eventos. No sustituyen una prueba de integración contra una instancia real de BioStar X.

## 11. Próximas mejoras recomendadas (0.4.0)

- App nativa Flutter iOS/Android con ubicación en el momento de la checada; ubicación en segundo plano solo si existe una necesidad justificada y consentimiento explícito.
- Integridad de dispositivo con Apple App Attest / Google Play Integrity.
- MFA, recuperación de contraseña y administración/revocación de sesiones.
- Roles y permisos granulares por sucursal y departamento.
- Turnos por empleado, tolerancias de entrada/salida, retardos, horas extras y calendario festivo.
- Cola durable de sincronización de eventos con reintentos controlados y conciliación.
- Mapeo comprobado de `tna_key` y pruebas de reporte T&A en la instalación piloto.
- Migraciones Alembic, Redis, observabilidad y respaldo automatizado.

---

## Referencias técnicas de Suprema

- BioStar X API Reference: <https://docs.supremainc.com/en/developer/bsxapi>
- Colección Postman: <https://docs.supremainc.com/specs/bsxapi-postman-collection.json>
- Autenticación documentada: `POST /api/login`; la sesión se recibe en la cabecera `bs-session-id`.
- Importación de eventos documentada: `POST /api/events/import`.


## Directorio BioStar X y asistencia móvil — versión 0.3.0

### Fuente de empleados

BioStar X es la fuente maestra. CANE-IT consulta el endpoint documentado `POST /api/v2/users/search`, que usa los campos `limit`, `search_text`, `user_group_id` y `order_by`. La sincronización es de solo lectura y no altera los usuarios ni los privilegios de acceso físico de Suprema. El ID de grupo define el alcance del directorio; valida que sea el grupo que incluya al personal que quieres importar.

El espejo local guarda únicamente datos de directorio necesarios para identificar al empleado y evaluar su estado: ID, nombre, correo, teléfono, departamento, puesto, grupo, nivel de operador, estado deshabilitado/vencido y vigencia. No persiste PIN, contraseñas, tarjetas ni plantillas biométricas.

### Sincronización

La sincronización manual está disponible en **Empleados → Sincronizar ahora**. Para habilitar la periódica, agrega al archivo `.env`:

```ini
BIOSTAR_USER_SYNC_ENABLED=true
BIOSTAR_USER_SYNC_INTERVAL_MINUTES=15
BIOSTAR_USER_GROUP_ID=1
```

El servicio realiza la primera sincronización automática después de transcurrido el intervalo indicado desde el arranque. Para el primer uso se recomienda ejecutar una sincronización manual y validar el grupo de usuarios consultado. El valor `1` corresponde al grupo raíz usado en el ejemplo de la colección Postman de Suprema; comprueba que corresponda a tu instalación.

### Credenciales independientes

Cada cuenta móvil se crea desde un empleado sincronizado. El administrador define un nombre de usuario y una contraseña CANE-IT; esta contraseña se almacena con Argon2 y nunca se envía a BioStar X.

### Política de checadas

Para habilitar asistencia remota se requiere: cuenta CANE-IT activa, empleado activo/vigente en el directorio sincronizado, política móvil habilitada, al menos una geocerca asignada, al menos un tipo de checada permitido y vigencia válida. También se aplican las restricciones existentes de horario y asignación de geocercas.

**Importante:** el estado de BioStar X se conoce al momento de la última sincronización. Si un empleado se deshabilita en Suprema, el bloqueo se aplicará en la siguiente sincronización periódica o manual. Para un bloqueo inmediato, ejecuta una sincronización manual.

### Endpoints internos principales

- `POST /api/admin/biostar/sync` — ejecuta sincronización manual.
- `GET /api/admin/biostar/employees` — consulta el directorio local y estado de cuentas móviles.
- `GET /api/admin/biostar/sync-runs` — historial de sincronizaciones.
- `POST /api/admin/biostar/employees/{biostar_user_id}/mobile-account` — provisiona cuenta y política inicial.
- `PUT /api/admin/biostar/employees/{biostar_user_id}/mobile-access` — actualiza permisos y permite cambiar contraseña.

Todas estas operaciones requieren rol de administrador.


## Administración de servicios en Windows (0.3.1)

Ejecuta `ADMINISTRAR-SERVICIOS.bat` para iniciar, detener, reiniciar, cambiar el puerto, consultar el estado o ver los registros. El servicio se ejecuta en segundo plano con un runner que permite solicitar apagado ordenado a Uvicorn. Los accesos directos `INICIAR-WINDOWS.bat`, `DETENER-WINDOWS.bat` y `REINICIAR-WINDOWS.bat` cubren las operaciones comunes.

La configuración del puerto reside en `data/runtime/service.json`, los PID en `data/runtime/service.pid.json` y los logs en `logs/`. El administrador nunca mata un proceso solo porque ocupa un puerto: verifica que utilice el Python del `.venv` de esta instalación y que ejecute el servicio CANE-IT. Si el puerto está ocupado por otro programa, propone cambiarlo sin detener ese proceso.


## Transferencia de asistencia a BioStar X (v0.3.3)

La versión 0.3.3 implementa una cola durable de salida (*transactional outbox*). Al aceptar una checada, el middleware guarda el registro y la fila `event_outbox` en la misma transacción SQLite/PostgreSQL. El empleado no espera la conexión con BioStar X.

El worker envía lotes a `POST /api/events/import` mediante un dispositivo virtual. Después consulta `POST /api/events/search` con filtros de usuario, dispositivo y ventana UTC para confirmar que el evento quedó en los registros de BioStar X. La clave `tna_key` se obtiene de `BIOSTAR_TNA_KEYS_JSON` y debe configurarse con las claves reales del sitio; no copies valores de ejemplo sin validarlos.

Estados de la cola: `queued`, `processing`, `retry`, `accepted`, `uncertain`, `verified`, `failed` y `duplicate_review`. Una pérdida de conexión previa al POST es reintentable; un timeout, una respuesta 5xx o un corte después del envío se consideran inciertos y primero se concilian. No hay reenvío automático cuando el resultado es ambiguo. El reenvío manual de un evento ambiguo requiere que un administrador confirme que revisó BioStar X y que el evento no existe.

Variables principales:

```env
BIOSTAR_SYNC_ENABLED=false
BIOSTAR_VIRTUAL_DEVICE_ID=100001
BIOSTAR_OUTBOX_INTERVAL_SECONDS=8
BIOSTAR_OUTBOX_BATCH_SIZE=20
BIOSTAR_OUTBOX_MAX_ATTEMPTS=8
BIOSTAR_OUTBOX_RETRY_BASE_SECONDS=15
BIOSTAR_OUTBOX_RETRY_MAX_SECONDS=900
BIOSTAR_OUTBOX_VERIFY_DELAY_SECONDS=8
BIOSTAR_OUTBOX_VERIFICATION_WINDOW_SECONDS=3
BIOSTAR_TNA_KEYS_JSON={}
```

La importación de eventos requiere la licencia BioStar X **Event Log API**. La búsqueda para conciliación usa el endpoint de consulta de eventos. Un estado `verified` confirma que el evento se ve en los registros de BioStar X, pero no certifica que haya sido procesado por el motor nativo T&A. La documentación de Suprema señala que los dispositivos virtuales no pueden seleccionarse para configurar el T&A nativo.

En la interfaz abre **Cola de eventos** para revisar pendientes, aceptados sin verificar, inciertos, verificados, fallidos y posibles duplicados. El botón **Procesar cola ahora** también permite conciliar eventos anteriores mientras los envíos nuevos están desactivados.

## Desinstalación Windows (v0.3.2; se conserva en 0.3.3)

`DESINSTALAR-WINDOWS.bat` ofrece dos opciones: desinstalar el programa conservando `.env` y la base de datos local en Documentos, o eliminar completamente los archivos y datos locales tras confirmar `ELIMINAR TODO`. `RESTAURAR-DATOS.bat` permite recuperar datos preservados en una instalación nueva. No se desinstala Python global ni se modifican servicios externos.


## Administración de puertos Windows 0.3.4

La disponibilidad de un puerto se valida intentando reservar el socket IPv4 loopback con uso exclusivo. La detección de PID es complementaria, no la fuente única de verdad. El administrador puede diagnosticar el puerto y proponer otro puerto libre sin terminar procesos ajenos.


## Administrador de puertos Windows 0.3.4

La disponibilidad se valida intentando reservar el mismo socket IPv4 loopback con `ExclusiveAddressUse` antes del inicio. La enumeración de PID mediante `Get-NetTCPConnection` y `netstat` complementa la prueba de socket. El estado diferencia entre servicio detenido y puerto no reservable. Si el puerto está ocupado, el administrador puede diagnosticarlo y buscar un puerto alternativo sin terminar procesos ajenos.


## Windows 0.3.5 — Seguimiento del PID real del servidor

La versión 0.3.5 corrige la identificación de procesos Python 3.15 cuando `ExecutablePath` apunta al intérprete base y la línea de comandos conserva el lanzador `.venv`. El administrador sigue la identidad exacta de `windows_service_runner.py`, detecta el PID que realmente escucha en TCP y lo separa del PID lanzador. El diagnóstico también muestra el proceso padre cuando Windows permite consultarlo.


## Configuración de conexión BioStar X desde GUI (v0.3.6)

La sección **Integración BioStar X** permite establecer desde el navegador la URL base HTTPS (incluido el puerto), cuenta de servicio, contraseña, validación TLS, timeout, grupo de usuarios, sincronización automática del directorio, dispositivo virtual, grupo de dispositivos y claves T&A. Se puede probar la conexión con los datos del formulario antes de guardarlos. El guardado actualiza `.env` de forma atómica y aplica los ajustes al proceso en ejecución.

La contraseña no se devuelve al navegador. Para evitar expansión accidental de expresiones `${...}` por el parser dotenv, el formulario la persiste en `BIOSTAR_PASSWORD_B64`; Base64 es codificación y no cifrado. Restringe el acceso NTFS a la carpeta de instalación. Consulta [WINDOWS-BIOSTAR-CONFIG-GUI-0.3.6.md](WINDOWS-BIOSTAR-CONFIG-GUI-0.3.6.md).


## HTTPS obligatorio en Windows — versión 0.3.9

El detalle de los cuatro perfiles TLS, puertos, certificados y reglas de Firewall está en [WINDOWS-HTTPS-0.3.9.md](WINDOWS-HTTPS-0.3.9.md). Para el despliegue de sucursales con Cloudflare Tunnel, sigue además [WINDOWS-CLOUDFLARE-0.3.9.md](WINDOWS-CLOUDFLARE-0.3.9.md) y [DNS-MIGRATION-CLOUDFLARE-0.3.9.md](DNS-MIGRATION-CLOUDFLARE-0.3.9.md).

# Cambios

## 1.0.0 (en curso) — 2026-12-09 · Términos, avisos y constancia de aceptación

- **Textos legales en borrador** (`app/data/legal/`, para revisión de un abogado): términos y condiciones con contrato de encargo de datos (Anexo A), aviso de privacidad de la plataforma, política de cookies y política de reembolso. Páginas públicas en `/legal/terminos`, `/legal/privacidad`, `/legal/cookies` y `/legal/reembolso`; enlaces en el inicio de sesión y en /activar.
- **Datos legales del proveedor** (*Servicios y configuración → Empresa y reglas*, solo plataforma) y **de cada empresa** (razón social, domicilio y contacto ARCO, en *Privacidad y retención*). Nadie puede aceptar un texto con datos pendientes ni publicar un aviso propio con «[...]» sin llenar. Una empresa nunca hereda los datos legales de la plataforma.
- **Dos casillas separadas, cada una con su enlace:** los usuarios del panel de cada empresa aceptan términos y aviso de la plataforma antes de usar el panel (el servidor lo exige); los empleados aceptan términos y el aviso de su empresa antes de su primera checada (web y app 1.3.0).
- **Constancia trazable:** cada aceptación guarda persona (nombre y correo de ese momento), fecha, IP, navegador, canal, versión y SHA-256 del texto exacto; el texto se guarda sin cambios en `legal_texts` (migración 0012). «Descargar constancias de aceptación» (CSV) en *Salud y respaldos*; la plataforma ve todas las empresas.
- **Aviso de empleados nuevo:** incluye todos los elementos del art. 15 de la LFPDPPP (2025) y dice quién guarda los datos: el servidor de la empresa, o la plataforma como encargada (y su hospedaje) en el servicio en la nube. Cada cambio del texto es una versión nueva que se vuelve a aceptar.
- **La plataforma edita los textos** (*Servicios y configuración → Empresa y reglas → Textos legales que ven los clientes*): cada publicación es una versión nueva que se guarda y que los clientes aceptan otra vez; se puede restaurar el borrador original. Solo el administrador de la plataforma.
- **Cloudflare delante de la plataforma:** figura como proveedor en el aviso de la plataforma, como subencargado en el Anexo A, en la plantilla del aviso de los empleados (en la nube) y con sus cookies de seguridad (`__cf_bm`, `cf_clearance`, `_cfuvid`, estrictamente necesarias) en la política de cookies.
- **Menos datos:** el directorio ya no pide ni copia de BioStar X el teléfono del empleado (no se usaba).
- **App 1.3.0:** casillas separadas, lectura de términos y aviso dentro de la app y «Licencias de terceros» con la licencia OFL de las letras incluidas.

## 0.9.3 — 2026-11-30 · Foto de evidencia (selfie) en las checadas de la app

- **Nueva regla «Foto de evidencia (selfie) al checar»** en *Reglas de checada*: Desactivada (de fábrica), Opcional u Obligatoria, y **«Días que se guardan las fotos de evidencia»** (90 de fábrica, 0 = no se borran).
- **App 1.2.0:** toma la foto en vivo con la **cámara frontal** (sin galería), la reduce a ~480 px y 40–80 KB sin metadatos, y firma `caneit-punch-v2`: el texto de 0.9.2 más el **SHA-256 de la foto**. El Hub verifica la firma con la foto recibida; una foto cambiada después de firmar se rechaza.
- **Guardado cifrado:** cada foto es un archivo AES-256-GCM en `evidence/AAAA/MM/` ligado a su huella; la llave `security/evidence.key` viaja en el respaldo completo. La tabla nueva `punch_photos` guarda huella, tamaño, medidas y si la firmó el teléfono. Una checada rechazada (geocerca, horario, firma) no conserva foto; un reintento de la misma checada no la duplica.
- **Obligatoria:** sin foto la checada se rechaza y queda en *Intentos rechazados* («Sin foto de evidencia»); la app 1.1.0 recibe 426 «actualiza a 1.2.0» y el perfil pide la versión mínima 1.2.0. La checada desde el navegador queda bloqueada.
- **Panel:** columna «Foto» con «Ver foto» en *Checadas* y en *Alertas de checada*, con la marca «Firmada por el teléfono». Permiso nuevo **Checadas → Ver foto de evidencia** (Administrador y Recursos Humanos de fábrica). Cada consulta se registra en la bitácora (`punch.photo_viewed`). El CSV agrega la columna «Foto de evidencia». *Empresa y reglas* muestra cuántas fotos hay guardadas y dónde.
- **Privacidad:** la plantilla del aviso menciona la fotografía y su conservación cuando la regla está activa, y cambia de versión para que los empleados la acepten de nuevo. Con aviso propio, el panel advierte si no menciona la fotografía. La retención nocturna borra las fotos vencidas y conserva el registro. La exportación ARCO lista las fotos de cada checada.
- **BioStar X:** sin cambios. Su API de importación de eventos (`POST /api/events/import`) solo acepta `dev_id`, `evt`, `datetime`, `user_id` y `tna_key`, así que la foto vive en el Hub.
- La instalación incluye la app **1.2.1** (revisada en Android 7.0 instalada: con el permiso de cámara negado ya no se queda girando, foto a 480p para teléfonos sencillos y sin copias de la foto en el teléfono). Funciona con la versión mínima 1.2.0.

## 0.9.2 — 2026-11-30 · Blindaje tras la auditoría técnica externa

- **Checadas firmadas por el teléfono (app 1.1.0):** al activarse, la app crea una llave EC P-256 en el hardware seguro del teléfono (Android Keystore/StrongBox, Secure Enclave en iPhone) que solo se usa tras huella, rostro o PIN. Cada checada se firma (ECDSA-SHA256 sobre sesión, clave de idempotencia, tipo y coordenadas) y el Hub **verifica la firma antes de procesarla**. Antes, «biometric» era solo una palabra que enviaba la app.
  - Migración 0006: llave pública, tipo y fecha en `mobile_sessions`.
  - Nuevo `POST /api/mobile/v1/device-key`: los teléfonos activados con 1.0.0 registran su llave al actualizar, sin código nuevo (una sola vez por sesión).
  - Con «Pedir huella, rostro o PIN del teléfono al checar» (activado de fábrica) se rechazan checadas sin firma (426 «actualiza a 1.1.0») o con firma inválida (403), y quedan en *Intentos rechazados* y en la bitácora de seguridad. Teléfonos sin bloqueo de pantalla se registran como tales.
- **Respaldos solo cifrados:** «Respaldar ahora» crea un respaldo completo cifrado (y su copia fuera del servidor); sin contraseña responde 409. Al entrar, un administrador sin contraseña de respaldos debe definirla. Se corrige que en 0.9.1 el respaldo diario cifrado no se ejecutaba una vez configurada la contraseña; si falta, *Salud y respaldos* lo muestra como error.
- **Modo «IP pública con puerto abierto»** marcado como **no recomendado** en el panel, el asistente y la guía.
- **Página /activar en iPhone:** el código ya no viaja en el enlace `caneitasistencia://` (otra app podría registrar el mismo esquema). El enlace abre la app con la dirección escrita y el empleado captura el código que muestra la página. En Android sigue el enlace directo, que solo puede abrir el paquete `mx.caneit.asistencia`.
- La instalación incluye la app 1.1.0.

## 0.9.1 — 2026-11-30 · Correcciones de la auditoría de seguridad

- **Túnel de Cloudflare (crítico):** «Por internet, responder solo a la app» ahora se detecta por la conexión de entrada (puerto local 8780 del túnel) y no por la IP, que Cloudflare reemplazaba con X-Forwarded-For. Viene **activado de fábrica**. Por el túnel solo contestan la API de la app, `/activar`, la descarga de la app, el logotipo y una salud mínima.
- **Panel solo en la red local:** una IP pública que llegue al puerto 8443 recibe 404 salvo que se active «Permitir el panel desde internet» (nuevo, apagado). `/api/setup/status`, `/api/health` y el saludo de la app ya no muestran versión, identificador del equipo ni IPs internas a internet.
- **Entidad certificadora local:** el certificado del servidor lo firma una CA propia limitada (Name Constraints) a los nombres del servidor y a redes privadas; se instala como de confianza en el servidor y se puede descargar desde la red local. La llave del certificado se conserva, así que los teléfonos ya activados siguen funcionando. Al desinstalar se retira.
- **Confirmación de acciones sensibles:** usuarios, roles, restablecimientos, licencia, certificado, túnel, BioStar X, configuración, respaldos (descargar, crear, restaurar) y actualización piden de nuevo contraseña y código de dos pasos (válido 5 minutos).
- **Actualizar el programa** solo desde el propio servidor.
- **Sesiones:** el token de la app ya no sirve en el panel y viceversa; cerrar sesión invalida el token en el servidor.
- **Bloqueos por usuario + IP:** los intentos fallidos bloquean esa combinación; la cuenta completa solo se bloquea con 5 veces el límite. El inicio de sesión de la app con contraseña queda apagado de fábrica (solo QR) y, si se activa, usa los mismos bloqueos.
- **Restablecer contraseña:** con la app de verificación solo desde el servidor; por correo pide además el código de dos pasos si la cuenta lo tiene. El dueño de la cuenta recibe un aviso por correo.
- **Alcance de datos:** la exportación CSV, la actividad del mapa, la exportación de privacidad y el reintento de sincronización respetan los departamentos y grupos del usuario. Las celdas CSV que empiezan con `=`, `+`, `-` o `@` se neutralizan.
- **Licencia:** el límite de empleados se aplica también al checar (los primeros dados de alta conservan el acceso).
- **Respaldos:** el asistente tiene un paso obligatorio «Respaldos» (contraseña y carpeta fuera del servidor). Con contraseña ya no se guardan copias diarias sin cifrar y se borran las anteriores. Cifrado de respaldos más fuerte (scrypt 2^17; los anteriores se siguen restaurando). *Salud y respaldos* avisa si no hay copia cifrada fuera del servidor o si el disco no tiene BitLocker.
- **Activación de la app:** el empleado recibe un correo cuando su código activa un teléfono. La invitación vence a las 24 horas. Se quita el tope global de intentos (permitía bloquear todas las activaciones) y se agrega un límite por red.
- «Probar dirección» requiere permiso de edición de sistema. Las bitácoras solo las leen administradores; el icono de la bandeja las abre en el panel.

## 0.9.0 — 2026-11-30 · App móvil CANE-IT Asistencia: activación con código QR

- **Activación sin configurar nada.** Al crear la cuenta móvil de un empleado se le envía un correo con un **código QR de un solo uso** que vence a las 72 horas (configurable de 1 a 168).
  - El QR lleva la dirección del servidor, el código y, si el certificado es el autofirmado de CANE-IT, su huella digital para que la app lo fije.
  - El correo trae el botón «Activar en este teléfono» para quien lo lee en el celular, y el código escrito para capturarlo a mano.
  - Sin correo configurado o sin email del empleado, el panel muestra el QR para imprimirlo o enseñarlo.
- **Directorio BioStar X:** botón «Invitar a la app» / «Nuevo código QR». La columna «Cuenta CANE-IT» muestra «Invitación pendiente», «App en (modelo)», «Invitación vencida» o «Invitación cancelada». La contraseña de la cuenta móvil ya es opcional.
- **Seguridad del código:**
  - Solo se guarda su huella SHA-256.
  - Sirve una vez y en un solo teléfono. Si la respuesta se pierde, el mismo teléfono puede reintentar durante 15 minutos.
  - 10 intentos fallidos por dirección bloquean 15 minutos, con un tope global.
  - Activar un teléfono nuevo cierra las sesiones del anterior.
- **Sesiones del teléfono:** el token de renovación dura 180 días y rota en cada uso. Si una respuesta se pierde, el teléfono puede usar una vez el token anterior. Si un token ya reemplazado aparece después de que el teléfono confirmó el nuevo (una copia), se cierra la sesión.
- **Dirección pública para la app** en *Servicios y configuración → HTTPS y acceso remoto* y en el paso «Acceso remoto» del asistente.
  - Se elige el modo: Cloudflare Tunnel con dominio propio (recomendado), IP pública o DDNS, o red local.
  - «Probar dirección» confirma que la dirección llega a este mismo servidor y que el certificado coincide.
- **«Por internet, responder solo a la app»:** con Cloudflare Tunnel, desde internet solo contestan la API de la app, la página de activación y la descarga de la app. El panel queda solo en la red local.
- **Huella o PIN al checar:** opción «Pedir huella, rostro o PIN del teléfono al checar» (activada de fábrica). Una checada sin confirmación se marca para revisión.
- El certificado autofirmado conserva su llave al renovarse, así la huella que fijaron los teléfonos sigue siendo válida.
- Página `/activar` (la que abre la cámara normal del teléfono al leer el QR) y descarga de la app para Android en `/app/android`. El instalador incluye la app para Android 1.0.0.
- Migración 0005 (SQLite y PostgreSQL): tabla de invitaciones y columnas nuevas de sesiones móviles.
- **Guía:** la sección 5 se reescribe: cómo elegir el direccionamiento, Cloudflare Tunnel paso a paso, invitar empleados y lo que hace el empleado.

## 0.8.3 — 2026-11-30 · Correcciones de la revisión técnica

- **Verificación de eventos uno a uno (hallazgo 3.1):** una checada solo se marca como sincronizada si BioStar X devuelve su evento **con identificador propio**. Un evento sin identificador pasa a **Revisión manual** y nunca se guarda la referencia genérica `verified-by-search`. En la Cola de eventos, «Posible duplicado» ahora se llama «Revisión manual» y muestra el motivo.
- **Restauración de respaldos más segura (3.6):**
  - Solo se aceptan los parámetros de cifrado que genera CANE-IT. Un encabezado manipulado se rechaza antes de derivar la llave.
  - Antes de extraer se revisan el número de archivos, el tamaño de cada archivo contra el manifiesto y el espacio libre en disco.
- **Administrador inicial (3.7):** en producción, crearlo con variables de entorno aplica la misma política que el asistente: usuarios previsibles, contraseñas comunes o filtradas, y usuario o nombre dentro de la contraseña.
- **Directorio incompleto (3.5):** si una sincronización fuera a dar de baja a más del 20 % del personal activo (o más de 5 personas), no se aplica. Directorio BioStar X muestra un aviso con «Confirmar bajas» o «Descartar». Las bajas pequeñas se siguen aplicando solas.
- **Guía:** nueva sección «Alcance del sistema y pruebas de aceptación». Cubre el motor de asistencia frente al T&A nativo de BioStar X, el GPS como señal de riesgo, la recomendación de PostgreSQL, los servicios externos opcionales y 8 pruebas para el piloto.
- El texto de la licencia aclara que es la licencia la que no usa internet.

## 0.8.2 — 2026-11-30 · Llave de licencias definitiva de CANE-IT

- El instalador reconoce la **llave de producción de CANE-IT** (llave pública `fYjWjfEM…`). Las licencias firmadas con esa llave en el Emisor se instalan normalmente.
- Las licencias firmadas con la llave de pruebas de la 0.8.0 ya no se aceptan.
- Si una licencia se firmó con otra llave, el mensaje lo dice y muestra cómo empieza la llave pública que reconoce la instalación, para compararla con la del Emisor.

## 0.8.1 — 2026-11-30 · Geocercas: selección de personal y radio de 20 a 100 m

- **Personal autorizado** ya no pide IDs internos separados por comas.
  - Abre la **lista** de empleados y marca varios con casillas, o escribe parte del nombre, usuario o ID de BioStar X: se muestran todas las coincidencias al momento (sin importar acentos ni mayúsculas).
  - «Marcar coincidencias» selecciona todos los resultados de la búsqueda y «Quitar todos» limpia la selección.
  - Los seleccionados aparecen como etiquetas con «×» para quitarlos. Sin nadie seleccionado, pueden checar todos los empleados.
  - El directorio de ubicaciones muestra los nombres del personal asignado.
- **Radio permitido**: barra de 20 m a 100 m (pasos de 5 m) con escala. El servidor también rechaza radios fuera de ese rango.
  - Las geocercas guardadas antes con más de 100 m siguen funcionando igual. Al editarlas se avisa que quedarán en 100 m al guardar.
- Los errores de validación del servidor se muestran como texto claro en lugar de «[object Object]».

## 0.8.0 — 2026-11-30 · Licencias vitalicias por archivo, sin internet

- **Licencia vitalicia por archivo.** Ya no existe validación en línea, ni bloqueo a los 7 días, ni servidor de licencias. El servidor puede trabajar siempre sin internet.
  - El archivo `.caneitlic` va firmado con Ed25519 por CANE-IT. Indica bloques de 20 empleados, número de licencia y versión del archivo, sin fecha de vencimiento.
  - Un archivo alterado, de otro equipo o anterior a uno ya instalado se rechaza con un mensaje claro.
- **Identificador de equipo** `CANE-XXXX-XXXX-XXXX-XXXX`, calculado al momento de la tarjeta madre (UUID SMBIOS y número de serie). Las tarjetas de red, el procesador y el número de serie del sistema sirven de apoyo. No se guarda: reinstalar en el mismo equipo da el mismo ID, y restaurar un respaldo en otro equipo no lo copia.
- **Código de solicitud** (licencia nueva o más bloques). Solo lleva huellas cifradas del hardware, nunca números de serie.
- **Recuperar o trasladar licencia** para reinstalaciones, cambio de servidor o de tarjeta madre: se sube la licencia anterior (o su número) y, si existe, el **código de baja**.
- **Liberar licencia de este equipo**: desactiva la licencia y genera el código de baja que se adjunta al traslado.
- **Emisor de licencias para CANE-IT** (`vendor/emisor-licencias.html`): una página que funciona sin internet.
  - Crea y abre la llave del proveedor (archivo cifrado con contraseña).
  - Lee solicitudes, firma licencias y lleva el registro de licencias, equipos actuales y equipos revocados.
  - El registro se exporta a JSON o a Excel (CSV).
  - No se incluye en el instalador del cliente.
- El asistente de configuración permite pedir licencia nueva o recuperar una anterior.

## 0.7.4 — 2026-11-29 · El certificado aprobado de BioStar X ahora sí se acepta

- **Corrección principal:** después de «Confiar en este certificado», la conexión seguía diciendo «no es de confianza» y no se podían sincronizar empleados.
  - La 0.7.3 delegaba la comprobación a las reglas de cadena de certificados de OpenSSL. Esas reglas cambian entre versiones, y la de Windows rechazaba el certificado de fábrica de BioStar X aunque estuviera aprobado.
  - Ahora CANE-IT compara la huella SHA-256 exacta del certificado justo al conectar, antes de enviar usuario y contraseña. Solo pasa ese certificado, byte por byte, sin depender de la versión de OpenSSL, de sus banderas ni de su emisor.
  - Funciona también si el certificado está vencido: se muestra un aviso para renovarlo.
- Si BioStar X presenta un certificado distinto al aprobado, el mensaje lo dice claramente y pide revisarlo de nuevo. Los demás errores de certificado incluyen el detalle técnico.
- **«Ver certificado» en Integración BioStar X:**
  - La revisión aparecía al final de la página y parecía que el botón no hacía nada. Ahora se abre justo debajo del botón.
  - Muestra «Leyendo…» mientras consulta y avisa si falta la dirección.
  - Explica el motivo si no puede leer el certificado.
  - Se agregó «Cerrar».

## 0.7.3 — 2026-11-29 · Conexión con BioStar X y su certificado de fábrica

- **«Ver certificado» y «Confiar en este certificado»** en el asistente y en Integración BioStar X:
  - BioStar X se instala con un certificado propio (autofirmado). Antes, CANE-IT lo rechazaba y en producción no había forma de aceptarlo.
  - Se muestran el nombre, el emisor, la vigencia y la huella SHA-256. Al aprobarlo, CANE-IT acepta **solo ese certificado**: la verificación sigue activa y cualquier otro certificado en esa dirección se rechaza.
  - El certificado aprobado viaja en el respaldo completo. Se puede revocar con «Dejar de confiar». Cada aprobación queda en la bitácora de seguridad.
  - Si el certificado cambia entre la revisión y la aprobación, se pide revisarlo de nuevo.
- **Mensajes de conexión claros**:
  - certificado no confiable, vencido o con cifrado antiguo;
  - nadie responde en ese puerto;
  - el equipo no existe;
  - tiempo agotado;
  - el puerto no es HTTPS;
  - la dirección no es la API (404);
  - usuario o contraseña incorrectos (401);
  - la cuenta no tiene permiso para consultar (403).
- La ayuda de la dirección indica usar el «Public Access Port (Unified Gateway)» de BioStar X, por ejemplo `https://127.0.0.1` si está en el mismo equipo.

## 0.7.2 — 2026-11-29 · Consolidación (revisión técnica de 0.7.0)

- **Administración delegada sin escalamiento**:
  - Solo un administrador puede crear, duplicar o asignar roles que ven a «todo el personal».
  - Un usuario delegado solo asigna los departamentos y grupos que él mismo ve, y no puede ampliar su propio alcance.
  - No puede editar roles incluidos ni roles que usan cuentas fuera de su alcance.
  - No puede restablecer contraseñas ni dos pasos, ni cerrar sesiones o desactivar cuentas con más alcance o permisos que él.
  - La lista de Usuarios y Roles muestra qué se puede administrar.
- **Sesiones de la app cerradas de inmediato**: al cambiar la contraseña de la app, suspender el acceso móvil, desactivar al empleado o desactivarlo en BioStar X, el token y la renovación dejan de funcionar al instante.
- **Códigos de dos pasos de un solo uso, aun tras reiniciar**: el último código usado se guarda en la base (antes vivía en memoria).
- **Respaldo completo cifrado** (`.caneitbk`):
  - Incluye la base, las llaves, el certificado, la configuración y el logotipo.
  - Usa AES-256-GCM con contraseña (scrypt), con verificación de integridad por archivo.
  - Diario si se configura la contraseña, o manual desde el panel.
  - Copia opcional a otra carpeta o unidad.
  - **Restauración en otro servidor** desde el asistente inicial o el Administrador de servicios. Lo anterior se conserva en `data/restore/anterior-…`.
- **Reportes conciliados uno a uno**:
  - Cada evento de BioStar X corresponde a una sola checada.
  - Gana primero la referencia exacta y después el más cercano en tiempo.
  - Los empates quedan marcados «Revisar».
  - Un identificador de BioStar X repetido queda en revisión en la cola.
- **Señales de ubicación**: «ubicación sin verificar» (la app no reporta ubicación simulada), «precisión sospechosa» (menos de 3 m) y «mismas coordenadas exactas». Cada checada registra su canal (app o web).
- **Identificador de dispositivo estable** en la web: ya no es el navegador.
- **Paginación de eventos**: se leen completos los segundos con más eventos que el tamaño de página.
- **Límite de peticiones por sesión**: antes era por IP, y con Cloudflare Tunnel todos los teléfonos llegaban desde la misma.
- **Sin dependencias externas obligatorias**:
  - Leaflet viene incluido; ya no se usa unpkg.
  - Mapas en línea y búsqueda de direcciones se pueden apagar en *Privacidad*.
  - El aviso de privacidad nombra a Cloudflare y OpenStreetMap solo cuando están activos.
- **Prueba de carga**: 500 empleados con 100 en paralelo, en SQLite y PostgreSQL, sin pérdidas ni duplicados (resultados en `pruebas-de-carga/`). Base SQLite en modo WAL, pool de conexiones ampliado y verificación de contraseñas acotada a los núcleos del servidor.
- Migración 0004 automática: las sesiones existentes de la app siguen funcionando.

## 0.7.1 — 2026-11-29 · Seguridad desde el arranque

- **Usuarios predecibles bloqueados**: admin, administrador, administrator, root, sa, test, guest, soporte, demo, operador y similares, y sus variantes (Admin1, adm1n, superadmin, admin_empresa, r00t, test01, soporte-ti…).
- **Contraseñas comunes o filtradas bloqueadas**, sin internet:
  - Lista incluida de las 30,000 contraseñas filtradas más usadas (zxcvbn, licencia MIT), más palabras comunes en español.
  - También se rechazan: palabra común con números o símbolos («Password2026!», «P@ssw0rd», «Mexico123#»), la contraseña que contiene el usuario, el nombre o apellido o el nombre del sistema, secuencias del teclado y el mismo carácter repetido.
- **Asistente inicial**: revisión en vivo del usuario y la contraseña, y nuevo paso obligatorio **«Dos pasos»** justo después de crear al administrador (código QR, código de 6 dígitos y códigos de recuperación para descargar o imprimir). El resto del asistente no avanza hasta activarlo.
- Las mismas reglas aplican a usuarios del panel, cuentas de la app móvil, contraseñas temporales y cambios de contraseña.
- Instalaciones anteriores con usuario «admin»: aviso en el panel, etiqueta «Usuario vulnerable» en Usuarios y opción «Mi cuenta → Nombre de usuario» para cambiarlo sin perder la sesión.

## 0.7.0 — 2026-11-29 · Seguridad, usuarios y roles

- **Verificación en dos pasos** con Google Authenticator, Microsoft Authenticator o cualquier app compatible (código de 6 dígitos):
  - Obligatoria para administradores. Se activa en el primer inicio de sesión con un código QR.
  - Opcional para los demás, u obligatoria si su rol lo exige.
  - 10 códigos de recuperación de un solo uso, que se muestran una sola vez y se guardan cifrados.
- **¿Olvidaste tu contraseña?** en la pantalla de inicio:
  - Con la app de verificación o un código de recuperación (así se recupera el administrador).
  - Por correo: enlace de un solo uso que vale 30 minutos.
  - Pidiéndolo a un administrador, que lo aprueba en «Solicitudes» y entrega una contraseña temporal.
  - Último recurso en el servidor: «Restablecer contraseña o dos pasos» en el Administrador de servicios.
  - Cada restablecimiento cierra todas las sesiones de la cuenta. Las contraseñas temporales se cambian obligatoriamente al entrar.
- **Bloqueo** de la cuenta por 15 minutos después de 5 intentos fallidos (configurable).
- **Usuarios y roles** (reemplaza «Supervisores»):
  - Roles incluidos: Administrador (fijo, con todo), Supervisor, Recursos Humanos y Consulta / Auditor.
  - **Roles personalizados**: permisos por módulo (ver, crear, editar, eliminar, exportar, aprobar), alcance (todo el personal o los departamentos y grupos asignados a cada usuario), exigir dos pasos y duplicar.
  - Los permisos se validan en el servidor, no solo en el menú. Nadie puede otorgar permisos que no tiene, solo un administrador maneja cuentas de administrador y siempre queda al menos un administrador activo.
  - «Mi cuenta» (clic en tu nombre): datos, correo, cambio de contraseña, dos pasos y códigos de recuperación.
- **Bitácora de seguridad**: inicios de sesión correctos y fallidos, bloqueos, cambios de contraseña y de dos pasos, solicitudes, restablecimientos y cambios de usuarios y roles (antes y después), con la IP del equipo. Filtros por tipo, resultado, fechas y texto, y exportación a CSV.
- Las cuentas de supervisor de versiones anteriores pasan solas al rol Supervisor, con el mismo personal asignado.

## 0.6.7 — 2026-11-29 · Pulido visual

- Corregido «Confirmar contraseña» en el asistente, que se estiraba y quedaba desalineado. La misma causa afectaba a otros formularios (reglas de checada, BioStar X…). Ahora ningún campo se estira para igualar a su vecino.
- Hoja de estilo común (`ui.css`) para el panel, el asistente y el Administrador:
  - Todos los campos y botones con la misma altura (40 px) y radio.
  - Etiquetas y textos de ayuda uniformes.
  - Casillas alineadas con los campos vecinos.
  - Selector de color y de archivo con estilo propio.
- Tipografía: se eliminaron los textos de 9 y 10 px. El mínimo es 11 px y la mayoría queda entre 12 y 14 px. Los grises de textos secundarios se oscurecieron para leerse mejor.
- Diseño adaptable:
  - Al maximizar o reducir la ventana se reacomodan columnas, tarjetas, pestañas y botones, sin cambiar el tamaño de letra ni de los controles.
  - Las pestañas quedan en una sola línea.
  - El menú lateral se desplaza si la ventana es baja.
- Ortografía y redacción: «Minutos de descanso», textos sin «worker» ni «middleware» en mensajes al usuario, y el pie de página ya no termina en «·».
- Los archivos del panel llevan la versión en la dirección, así el navegador no usa estilos viejos después de actualizar.

## 0.6.6 — 2026-11-29 · Corrección: el Administrador de servicios no abría

- Causa: el Administrador cargaba la configuración antes de pedir permisos de administrador. Sin esos permisos no podía leer la llave de seguridad en ProgramData y se cerraba sin mostrar nada.
- Ahora pide los permisos (UAC) antes de cargar nada. Si algo falla al cargar, muestra el error y lo guarda en %TEMP%\caneit-manager.log.
- Las herramientas que corren sin permisos de administrador ya no fallan al no poder leer la llave de sesiones.

## 0.6.5 — 2026-11-29 · Instalar, actualizar, reparar o desinstalar

- El instalador tiene una pantalla «¿Qué quieres hacer?». «Instalar» queda deshabilitado si CANE-IT ya está instalado. En ese caso se ofrece:
  - **Actualizar**, si el instalador es de otra versión, con respaldo de la base y regreso automático a la versión anterior si falla.
  - **Reparar**, que vuelve a copiar el programa y a registrar el servicio, el firewall y los accesos directos sin tocar los datos.
  - **Desinstalar**, que pregunta si se conservan los datos.
- La pantalla final del instalador cambia según lo que se hizo.

## 0.6.4 — 2026-11-29 · Corrección: el servicio y el Administrador no iniciaban

- Causa: el instalador escribía `C:\ProgramData\CANE-IT\AttendanceHub\config\caneit.env` en ANSI («demás» con la «á» como byte 0xE1) y la aplicación lo leía como UTF-8. Python se detenía al cargar la configuración, así que no arrancaban ni el servicio, ni el Administrador de servicios, ni el diagnóstico.
- La configuración ahora se lee en UTF-8, UTF-8 con BOM o ANSI, y un archivo en ANSI se reescribe en UTF-8 la primera vez que arranca el servicio.
- El instalador solo escribe texto ASCII en sus archivos de configuración, y el servicio de Windows acepta configuración en UTF-8 o ANSI.
- El diagnóstico sigue aunque falle una sección.

## 0.6.3 — 2026-11-29 · Diagnóstico y Administrador más robusto

- Nuevo «Diagnóstico de CANE-IT» (menú Inicio y menú del icono): guarda en el escritorio un zip con bitácoras, estado y configuración de servicios, prueba de arranque, puertos ocupados, eventos de Windows y detecciones del antivirus. No incluye contraseñas, llaves ni la base de datos.
- El Administrador de servicios ya no usa un ejecutable propio sin firma (los antivirus pueden bloquearlo): abre con el Python firmado incluido y pide permisos de administrador por sí mismo.
- La ventana del Administrador guarda su perfil en la carpeta del usuario (Edge puede reabrirse sin permisos de administrador y no podía escribir en ProgramData).
- Si el Administrador falla al abrir, muestra el error y lo guarda en logs\manager.log.
- El instalador avisa si el antivirus borró archivos al copiarlos.
- caneit-svc.exe lleva icono y datos de versión.

## 0.6.2 — 2026-11-29 · Arranque rápido

- El servicio arranca como «Automático» (antes «Automático (inicio retrasado)», que Windows demora unos 2 minutos después de encender).
- El instalador lleva el código Python precompilado: el primer arranque, el icono y el Administrador de servicios ya no recompilan todo (lento, sobre todo con el antivirus).
- Sin búsquedas DNS inversas al generar el certificado ni en el asistente (podían tardar decenas de segundos en redes sin DNS).
- Detener o reiniciar tarda 3 s como máximo en cerrar conexiones (antes hasta 25 s).
- El control de servicios consulta el estado cada 0,5 s con una sola llamada y la lista de servicios relacionados se guarda 1 minuto.
- El icono revisa cada 3 s mientras el servicio inicia.
- La bitácora registra «CANE-IT listo en X s» con el desglose por fase, y el tiempo del último arranque se ve en el panel y en el Administrador de servicios.

## 0.6.1 (2026-11-29)
- Nueva app de escritorio «Administrador de servicios CANE-IT» (acceso directo en escritorio y menú Inicio; pide permisos de administrador): ver estado, iniciar, detener, reiniciar, instalar, desinstalar y cambiar el tipo de inicio de los servicios, con bitácora en vivo.
- El panel web muestra los mismos servicios con iniciar, detener, reiniciar, tipo de inicio e instalar/desinstalar el túnel. El servicio principal solo se reinicia desde la web, porque el panel corre dentro de él.
- Ambos detectan servicios relacionados del servidor (BioStar X, PostgreSQL, MariaDB/MySQL) y permiten iniciarlos, detenerlos o reiniciarlos.
- El icono de la bandeja abre el Administrador de servicios.

## 0.6.0 (2026-11-29)
- Instalador gráfico NSIS con Python embebido, servicio nativo sin consola, firewall y desinstalación limpia.
- Configuración en base de datos con secretos cifrados; ya no se editan archivos .env.
- Servidor HTTPS integrado (sin Caddy) con certificado autofirmado o propio.
- Asistente web de primera configuración y sección «Servicios y configuración».
- Cloudflare Tunnel por token, alertas por correo SMTP, restauración de respaldos y actualización con rollback.
- Icono de estado en la bandeja del sistema y marca de la empresa (nombre, color, logotipo).
- Se retiraron los .bat, los scripts de PowerShell y Caddy.


## 0.5.0 — Etapa 1: cumplimiento del documento de arquitectura

- **Supervisores con alcance:** ven y administran solo al personal de sus departamentos o grupos de BioStar X (directorio, checadas, reportes, alertas, teléfonos). Perfil "solo consulta" opcional. Sin acceso a configuración, licencias ni integración. Pantalla "Supervisores".
- **Orden de checadas:** entrada → (inicio de comida → regreso)* → salida. Una jornada abierta más de `SHIFT_MAX_HOURS` (16) se considera olvidada y permite nueva entrada. Se puede desactivar con `PUNCH_SEQUENCE_ENFORCED=false`.
- **Alertas de checada:** se marcan desplazamientos imposibles (> `ANOMALY_MAX_SPEED_KMH`) y cambios de teléfono, para revisión; nunca se borran ni bloquean checadas válidas. Pantalla "Alertas de checada".
- **Migraciones versionadas** (`schema_migrations`) con respaldo automático previo y transacción real (también en SQLite); si una falla, la base queda igual y el arranque se detiene con un mensaje claro.
- **Respaldos automáticos** diarios (`BACKUP_HOUR`) con retención (`BACKUP_RETENTION_DAYS`), respaldo manual desde el panel, `RESPALDAR-BASE.bat` y `scripts/db_tool.py` (backup/list/restore). El desinstalador conserva la carpeta `backups`.
- **PostgreSQL:** `MIGRAR-A-POSTGRESQL.bat` copia la base SQLite a un PostgreSQL vacío, verifica los conteos y deja la SQLite intacta.
- **Bitácoras JSON con rotación** (`logs/caneit-app.jsonl`), número de seguimiento `X-Request-ID` por solicitud y ocultamiento de contraseñas/tokens.
- **Panel de salud por capa** (base de datos, disco, API, Caddy, túnel, BioStar X, cola, sincronizaciones, respaldos, licencia) revisado cada 5 minutos, con alertas por webhook (`ALERT_WEBHOOK_URL`) solo cuando algo cambia. Pantalla "Salud y respaldos".
- **Privacidad:** aviso de privacidad editable (plantilla inicial), aceptación obligatoria antes de la primera checada (web y app), borrado de coordenadas exactas tras `LOCATION_RETENTION_DAYS` y de intentos rechazados tras `REJECTED_ATTEMPT_RETENTION_DAYS`, y exportación de datos por empleado (derechos ARCO).
- **Celulares con datos móviles:** el asistente de Cloudflare permite un segundo hostname que publica solo `/api/mobile/v1/*` sin restricción por IP; el panel sigue protegido por Access + IP de sucursales. Límite de 120 solicitudes/min por IP en la API móvil.

## 0.4.0 — Middleware local: usuarios de BioStar X, licencias, reportes y API móvil

- **Usuarios solo desde BioStar X.** `POST /api/admin/users` ya no crea empleados (solo administradores/supervisores); los empleados se dan de alta exclusivamente desde el directorio sincronizado. `app_users.biostar_user_id` es único en la base de datos; al actualizar, si ya existen duplicados no se borra nada y se reportan en `duplicate_employee_links` del estado de integración.
- La sincronización marca como deshabilitados a los empleados que ya no existen en BioStar X y apaga automáticamente el acceso móvil de empleados deshabilitados, vencidos o eliminados (queda en auditoría).
- **Licencias por bloques de 20.** Licencia firmada (Ed25519) con cliente, bloques y vigencia; validación diaria en la nube con 7 días de tolerancia sin internet; un asiento = un empleado con checada móvil habilitada. Modo demostración de 2 empleados sin licencia. Pantalla "Licencia y teléfonos".
- **Servidor de licencias** (`license_server/`) para el proveedor: emitir, ampliar bloques, suspender/revocar y liberar instalación. `scripts/license_tool.py genkey` crea las claves.
- **Reportes unificados.** Lectura incremental de eventos de BioStar X (`/api/events/search`) de todos los checadores; reporte por empleado y día (entrada, salida, horas, descansos, días incompletos) que combina checadores físicos y checadas móviles sin contarlas dos veces; exportación CSV. Pantalla "Reportes".
- **API móvil v1** (`/api/mobile/v1`) para la futura app nativa: tokens de acceso + refresh rotativo, un teléfono por empleado (configurable), perfil con geocercas permitidas, checada e historial. El administrador puede liberar teléfonos.
- Las pruebas usan una base de datos temporal para no depender de corridas anteriores.

## 0.3.9 — Cloudflare Tunnel para sucursales (Windows)

- Se incorpora Cloudflare Tunnel administrado como servicio de Windows, con credenciales y config protegidos en ProgramData.
- Se soporta acceso exclusivo desde sucursales mediante Cloudflare Access Self-hosted + Allow IP ranges y comportamiento default deny; el CNAME se crea solo después de confirmación manual de Access.
- `cloudflared` valida JWT de Access en el origen (teamName + AUD tag) y valida el certificado Cloudflare Origin CA de Caddy; no se permite desactivar TLS verification.
- Se fija cloudflared 2026.11.0 y se verifica SHA-256 antes de instalarlo; se activa path normalization para coincidencia segura de Access/ingress.
- No se abren puertos inbound en router/Firewall; la conexión del túnel es saliente por TCP/UDP 7844. Uvicorn y Caddy quedan en loopback.
- Se añade instalación, arranque/parada coordinada, diagnóstico DNS/TLS/Access/servicio y persistencia de configuración/credenciales en respaldo/restauración.
- Se documenta migración del dominio a Cloudflare, DNSSEC, preservación de registros de correo y configuración de Access por sucursal.
- Se corrige el ejemplo de CIDR de sucursal para no sugerir TEST-NET, que la validación correctamente rechaza como no global.

## 0.3.8 — HTTPS obligatorio durante instalación Windows

- Se integró el asistente TLS obligatorio en `INSTALAR-WINDOWS.bat`: ACME público, CA interna o certificado PEM existente.
- Caddy 2.11.9 se descarga del repositorio oficial y se valida por SHA-512.
- Se solicitan dominio/host, correo ACME, puertos HTTP/HTTPS y puerto privado de API; se comprueba disponibilidad y colisión.
- Se crean reglas de Firewall mediante UAC solo para Caddy; el puerto Uvicorn queda en loopback sin regla de entrada. En PEM se pregunta si el servicio será público o limitado a LAN.
- Se añadió validación de certificados PEM: SAN, vigencia y coincidencia de llave privada; se restringen ACL NTFS.
- Caddy usa TLS 1.2/1.3, deshabilita su admin API, automatiza HTTPS público y mantiene el tráfico de aplicación detrás del reverse proxy.
- FastAPI rechaza HTTP en producción con 426 (salvo health local), emite HSTS únicamente en peticiones HTTPS y Uvicorn confía en `X-Forwarded-*` solo desde `127.0.0.1`.
- La configuración TLS y el almacén Caddy se respaldan/restauran con la modalidad de preservación del desinstalador.
- Se corrigió la validación de nombres DNS en `validate_hostname` y se restringió el puerto privado API a 1024–65535.
- Se añadió guía `WINDOWS-HTTPS-0.3.8.md`.


## 0.3.7 — Alta inicial de administrador durante la instalación Windows

- El instalador solicita nombre de usuario, nombre completo, contraseña y confirmación cuando la base de datos aún no tiene un administrador.
- La contraseña se captura con `Read-Host -AsSecureString`, no se muestra en consola y se valida con mínimo 8 caracteres, mayúscula, letras, número y carácter especial no blanco.
- La contraseña y el nombre completo se guardan en el `.env` como valores Base64 para evitar errores de interpretación de dotenv; Base64 no es cifrado.
- Se restringen los permisos NTFS de `.env` al usuario actual, SYSTEM y Administradores. Si no pueden aplicarse, la instalación se detiene para no dejar credenciales expuestas.
- La aplicación decodifica los campos iniciales, valida nuevamente la contraseña antes de crear el administrador y usa el nombre completo indicado.
- En actualizaciones, si ya existe un administrador, el instalador conserva sus credenciales y no las sobrescribe.
- Se agregó una comprobación de solo lectura de la base de datos para determinar si existe un administrador.
- Se agregó documentación `WINDOWS-ADMIN-SETUP-0.3.7.md` para el alta inicial y los casos de actualización/reinstalación.
- La suite agrega pruebas de política de contraseña, decodificación Base64 y comportamiento del instalador.

## 0.3.6 — Configuración BioStar X desde GUI
- Formulario de integración para URL HTTPS y puerto, usuario de servicio, contraseña, TLS, timeout y grupo de usuarios.
- Prueba de conexión con datos en pantalla antes de guardar.
- Guardado atómico de configuración y aplicación en memoria sin reiniciar el servidor.
- Sincronización automática dinámica: los supervisores detectan una conexión configurada desde la interfaz.
- Configuración de dispositivo virtual, grupo de dispositivos y claves T&A desde el panel.
- Contraseña persistida en Base64 para evitar expansión dotenv de secuencias `${...}`; se aclara que Base64 no cifra y se recomienda restringir permisos NTFS.
- 72 pruebas automatizadas aprobadas en entorno Python 3.13; falta validación física en Windows/Python 3.15 y conexión a un BioStar X real.


## 0.3.6 — Configuración de conexión BioStar X desde GUI
- Se agregó un formulario administrativo para configurar URL base, usuario de servicio, contraseña, TLS, timeout y grupo de usuarios.
- Se agregaron opciones para sincronización del directorio, dispositivo virtual, grupo de dispositivos y claves T&A.
- La contraseña nunca se devuelve al navegador y el campo vacío conserva la contraseña almacenada.
- Se guardan los cambios de forma atómica en `.env` y se aplican en memoria sin reiniciar la aplicación.
- Se agregaron endpoints de prueba de conexión con configuración temporal y guardado de configuración.
- Los supervisores de sincronización se mantienen disponibles durante la vida de la aplicación y detectan la configuración guardada desde la GUI.

# Historial de cambios

## 0.3.9 — Cloudflare Tunnel para sucursales (Windows)

- Se incorpora Cloudflare Tunnel administrado como servicio de Windows, con credenciales y config protegidos en ProgramData.
- Se soporta acceso exclusivo desde sucursales mediante Cloudflare Access Self-hosted + Allow IP ranges y comportamiento default deny; el CNAME se crea solo después de confirmación manual de Access.
- `cloudflared` valida JWT de Access en el origen (teamName + AUD tag) y valida el certificado Cloudflare Origin CA de Caddy; no se permite desactivar TLS verification.
- Se fija cloudflared 2026.11.0 y se verifica SHA-256 antes de instalarlo; se activa path normalization para coincidencia segura de Access/ingress.
- No se abren puertos inbound en router/Firewall; la conexión del túnel es saliente por TCP/UDP 7844. Uvicorn y Caddy quedan en loopback.
- Se añade instalación, arranque/parada coordinada, diagnóstico DNS/TLS/Access/servicio y persistencia de configuración/credenciales en respaldo/restauración.
- Se documenta migración del dominio a Cloudflare, DNSSEC, preservación de registros de correo y configuración de Access por sucursal.
- Se corrige el ejemplo de CIDR de sucursal para no sugerir TEST-NET, que la validación correctamente rechaza como no global.

## 0.3.5 - Identificación correcta del runner Python 3.15

- Corregida la detección de procesos cuando `ExecutablePath` apunta al Python base de Python 3.15, pero `CommandLine` conserva la ruta exacta del lanzador `.venv\Scripts\python.exe`.
- La identificación exige la ruta exacta del runner `scripts\windows_service_runner.py` y la del entorno virtual de esta instalación.
- El arranque identifica el PID real que escucha en el puerto, no el PID devuelto necesariamente por `Start-Process`.
- Se guarda por separado el PID del servidor y el PID del lanzador.
- Se añade una ventana de gracia para que el redirector de Python 3.15 inicie el intérprete hijo.
- El diagnóstico TCP muestra PID, ejecutable, línea de comandos y proceso padre.
- Se amplía el reconocimiento a `python.exe` y `pythonw.exe`.
- Se evita tratar el listener de CANE-IT como un proceso externo.

## 0.3.5 - Corrección de procesos Windows / Python 3.15

- Corregida la detección de procesos cuando el ejecutable real reportado por Windows apunta al Python base, pero la línea de comandos identifica el lanzador `.venv\Scripts\python.exe`.
- La identidad de CANE-IT se valida mediante la ruta exacta del lanzador virtual y la ruta exacta de `windows_service_runner.py`.
- El arranque identifica el PID que realmente escucha en el puerto, en lugar de asumir que `Start-Process` devuelve ese mismo PID.
- El archivo PID ahora guarda el PID servidor y el PID del lanzador por separado.
- La enumeración considera `python.exe` y `pythonw.exe`.
- Se evita reportar como proceso externo al hijo real de Python 3.15.
- Se amplían las pruebas de regresión para la firma del proceso observada en Windows.

# Historial de cambios

## 0.3.9 — Cloudflare Tunnel para sucursales (Windows)

- Se incorpora Cloudflare Tunnel administrado como servicio de Windows, con credenciales y config protegidos en ProgramData.
- Se soporta acceso exclusivo desde sucursales mediante Cloudflare Access Self-hosted + Allow IP ranges y comportamiento default deny; el CNAME se crea solo después de confirmación manual de Access.
- `cloudflared` valida JWT de Access en el origen (teamName + AUD tag) y valida el certificado Cloudflare Origin CA de Caddy; no se permite desactivar TLS verification.
- Se fija cloudflared 2026.11.0 y se verifica SHA-256 antes de instalarlo; se activa path normalization para coincidencia segura de Access/ingress.
- No se abren puertos inbound en router/Firewall; la conexión del túnel es saliente por TCP/UDP 7844. Uvicorn y Caddy quedan en loopback.
- Se añade instalación, arranque/parada coordinada, diagnóstico DNS/TLS/Access/servicio y persistencia de configuración/credenciales en respaldo/restauración.
- Se documenta migración del dominio a Cloudflare, DNSSEC, preservación de registros de correo y configuración de Access por sucursal.
- Se corrige el ejemplo de CIDR de sucursal para no sugerir TEST-NET, que la validación correctamente rechaza como no global.

## 0.3.4 — Corrección del administrador de puertos y servicios Windows

- Antes de iniciar Uvicorn, el administrador intenta reservar realmente el socket IPv4 loopback con `ExclusiveAddressUse`; ya no depende únicamente de que `Get-NetTCPConnection` o `netstat` detecten un listener.
- Se amplía el análisis de `netstat` con separación por columnas y tolerancia a etiquetas de estado localizadas.
- El estado ya no informa “detenido” cuando Windows no permite reservar el puerto, aunque no se haya podido identificar el PID.
- Se añade diagnóstico de PID, ejecutable, línea de comandos, conexiones TCP y rangos de puertos excluidos IPv4/IPv6.
- Se incorpora búsqueda de un puerto alternativo libre y cambio persistente de configuración con confirmación del usuario; nunca se terminan procesos ajenos.
- El cambio manual de puerto también verifica la reserva real del socket antes de guardar.
- Nuevo `DIAGNOSTICO-PUERTO.bat` y opción de diagnóstico en el menú de servicios.
- Si hay una colisión entre la comprobación inicial y el arranque, se identifica el ocupante, se detiene solo la instancia CANE-IT recién creada y se ofrece cambiar de puerto.


## 0.3.4 — Corrección del administrador de puertos y servicios Windows

- Antes de iniciar Uvicorn, el administrador intenta reservar realmente el socket IPv4 loopback con `ExclusiveAddressUse`; ya no depende únicamente de que `Get-NetTCPConnection` o `netstat` detecten un listener.
- Se amplía el análisis de `netstat` con separación por columnas y tolerancia a etiquetas de estado localizadas.
- El estado ya no informa “detenido” cuando Windows no permite reservar el puerto, aunque no se haya podido identificar el PID.
- Se añade diagnóstico de PID, ejecutable, línea de comandos, conexiones TCP y rangos de puertos excluidos IPv4/IPv6.
- Se incorpora búsqueda de un puerto alternativo libre y cambio persistente de configuración con confirmación del usuario; nunca se terminan procesos ajenos.
- El cambio manual de puerto también verifica la reserva real del socket antes de guardar.
- Nuevo `DIAGNOSTICO-PUERTO.bat` y opción de diagnóstico en el menú de servicios.
- Se registran los detalles del proceso que provoque una colisión después del inicio y se detiene solo la instancia CANE-IT recién creada.


## 0.3.3 — Cola durable y sincronización de eventos BioStar X

- Cada checada aceptada se registra en CANE-IT y crea una fila `event_outbox` dentro de la misma transacción.
- Worker de transferencia en segundo plano, lotes y reservas condicionales para evitar que dos ciclos tomen el mismo evento.
- Integración `POST /api/events/import` y conciliación de lectura `POST /api/events/search`.
- Reintentos exponenciales solo cuando se sabe que el evento no se envió; timeouts y resultados ambiguos pasan a conciliación, sin reenvío ciego.
- Estado local `pending` hasta que BioStar X confirme presencia del evento mediante búsqueda.
- Panel de cola con estados en cola, aceptado, incierto, verificado, fallido y posible duplicado; reenvío ambiguo requiere confirmación administrativa.
- La cola puede conciliar registros anteriores incluso con los envíos nuevos desactivados.
- Documentada la licencia Event Log API y la limitación de que los dispositivos virtuales no se pueden seleccionar para la configuración nativa de Time & Attendance.

## 0.3.2 — Desinstalación y restauración de datos
- Nuevo `DESINSTALAR-WINDOWS.bat` con dos modalidades: desinstalar el software y conservar `.env`/SQLite, o eliminar completamente datos y software tras confirmar `ELIMINAR TODO`.
- El modo de conservación guarda credenciales, base SQLite local, WAL y configuración de puerto en Documentos con manifiesto y ACL restringida.
- Nuevo `RESTAURAR-DATOS.bat` que permite recuperar datos en una instalación nueva y reajusta `DATABASE_URL` cuando la base SQLite se reubica.
- Integrada la opción de desinstalación en el menú de servicios Windows.
- La carpeta de instalación se elimina después de la señal de cierre de la consola; se evita borrar archivos BAT/PowerShell en uso.
- No se desinstalan Python global, paquetes globales, servidores de base de datos externos ni procesos ajenos.
- El modo conservar aborta si falta `.env` o no existe el archivo SQLite configurado, evitando respaldos incompletos.

## 0.3.1 — Administrador de servicios Windows

- Se agrega `ADMINISTRAR-SERVICIOS.bat` con menú para iniciar, detener, reiniciar, cambiar puerto, consultar estado y ver logs.
- El servidor ahora puede ejecutarse en segundo plano mediante un runner Uvicorn con señal local de apagado ordenado.
- Se agregan accesos directos para detener y reiniciar. `INICIAR-WINDOWS.bat` utiliza el servicio administrado.
- La configuración de puerto se conserva en `data/runtime/service.json`; PID y logs quedan fuera del código de la aplicación.
- Se verifica el ejecutable Python de `.venv` y la línea de comandos antes de detener procesos. Los procesos ajenos nunca se terminan por el solo hecho de ocupar el puerto.
- Se agrega rotación básica de logs y pruebas del runner.

## 0.3.0 — Directorio BioStar X y autorización móvil

- Integración de solo lectura con `POST /api/v2/users/search` para importar el directorio de empleados de BioStar X.
- Normalización de la respuesta de Suprema y persistencia de un espejo local con datos de identificación y estado; no se almacenan PIN, contraseñas, tarjetas ni plantillas biométricas.
- Sincronización manual desde el panel y sincronización periódica configurable.
- Historial de ejecuciones manuales y automáticas con métricas de altas, cambios, registros sin cambios y omitidos.
- Provisionamiento de cuentas CANE-IT con usuario y contraseña independientes de BioStar X.
- Administración de permisos de asistencia móvil: habilitación, tipos de checada, geocercas permitidas y vigencia.
- Bloqueo de checadas si el usuario de origen está deshabilitado, vencido o aún no vigente en la última sincronización disponible.
- Auditoría de sincronización, creación de cuentas y cambios de permisos.
- El motor de checadas requiere una autorización móvil activa y una asignación explícita de geocercas.
- Compatibilidad hacia atrás: las tablas nuevas se crean al arrancar sin alterar las tablas existentes. La sincronización periódica del directorio tiene un valor predeterminado de 15 minutos y se inicia solo cuando está habilitada y existen credenciales BioStar X completas; la importación de eventos de asistencia permanece desactivada hasta habilitarla por separado.

## 0.2.4 — Corrección de configuración opcional de BioStar X


- Los valores vacíos de `BIOSTAR_VIRTUAL_DEVICE_ID` y `BIOSTAR_DEVICE_GROUP_ID` ahora se interpretan como no configurados (`None`).
- Se conserva la validación estricta: los valores no vacíos deben ser enteros válidos.
- Se agregaron pruebas de regresión para archivos `.env` con valores vacíos, IDs numéricos e IDs inválidos.
- Las pruebas locales pueden ejecutarse sin configurar un servidor BioStar X, manteniendo desactivada la sincronización hasta completar la configuración real.

## 0.2.3 — Corrección del instalador PowerShell en Windows

- Se elimina el uso de `python -c` durante la detección del intérprete; ahora se ejecuta un archivo temporal `.py`, evitando problemas de escape y comillas en Windows PowerShell 5.1.
- Se ejecutan los procesos externos mediante `Start-Process` con captura separada de `stdout` y `stderr`, evitando que PowerShell convierta mensajes de error estándar en excepciones prematuras.
- Se aplica el mismo mecanismo a la creación del entorno virtual, instalación de dependencias y `pip check`, mostrando los resultados antes de evaluar el código de salida.
- Los secretos iniciales se generan con `RandomNumberGenerator` de .NET, sin otra invocación `python -c`.
- Los scripts PowerShell se guardan como UTF-8 con BOM para conservar acentos y caracteres españoles en Windows PowerShell 5.1.

## 0.2.2 — Compatibilidad con Python 3.15 y endurecimiento del instalador Windows

- Se amplía la detección de intérpretes a CPython 3.11, 3.12, 3.13, 3.14 y 3.15 de 64 bits, priorizando la versión más reciente.
- Se actualizan FastAPI, Pydantic, Pydantic Settings, SQLAlchemy, Psycopg, PyJWT, python-multipart y Pytest a versiones con soporte declarado para Python 3.15.
- Se elimina el extra `uvicorn[standard]` en la instalación local; el perfil Windows usa Uvicorn con el backend HTTP puro de Python para evitar extensiones nativas innecesarias.
- El instalador comprueba la arquitectura, actualiza pip, ejecuta `pip check` y recrea `.venv` cuando el entorno se creó con otra versión de Python.
- Se amplía el diagnóstico `VERIFICAR-PYTHON.bat` para 3.11–3.15.
- Se mantienen `.env` y los datos locales al recrear el entorno virtual.
- Se documenta expresamente que el paquete fue comprobado estáticamente y con la batería disponible en el entorno de construcción; la ejecución final debe validarse en el Windows del usuario.

# Historial de cambios

## 0.3.9 — Cloudflare Tunnel para sucursales (Windows)

- Se incorpora Cloudflare Tunnel administrado como servicio de Windows, con credenciales y config protegidos en ProgramData.
- Se soporta acceso exclusivo desde sucursales mediante Cloudflare Access Self-hosted + Allow IP ranges y comportamiento default deny; el CNAME se crea solo después de confirmación manual de Access.
- `cloudflared` valida JWT de Access en el origen (teamName + AUD tag) y valida el certificado Cloudflare Origin CA de Caddy; no se permite desactivar TLS verification.
- Se fija cloudflared 2026.11.0 y se verifica SHA-256 antes de instalarlo; se activa path normalization para coincidencia segura de Access/ingress.
- No se abren puertos inbound en router/Firewall; la conexión del túnel es saliente por TCP/UDP 7844. Uvicorn y Caddy quedan en loopback.
- Se añade instalación, arranque/parada coordinada, diagnóstico DNS/TLS/Access/servicio y persistencia de configuración/credenciales en respaldo/restauración.
- Se documenta migración del dominio a Cloudflare, DNSSEC, preservación de registros de correo y configuración de Access por sucursal.
- Se corrige el ejemplo de CIDR de sucursal para no sugerir TEST-NET, que la validación correctamente rechaza como no global.

## 0.2.0 — Módulo GIS y compatibilidad de pruebas Windows

- Se integró búsqueda explícita de direcciones con Nominatim / OpenStreetMap; no se implementa autocompletado.
- Se añadió geocodificación inversa de coordenadas a dirección aproximada.
- Se incorporó caché persistente de resultados geográficos.
- Se serializan las consultas del geocodificador público con intervalo mínimo configurable (mínimo permitido: 1 segundo).
- Se actualizó Leaflet a la plantilla estándar HTTPS de mosaicos de OpenStreetMap y se añadió atribución visible.
- Se ajustó la política `Referrer-Policy` para permitir el encabezado de referencia requerido por los mosaicos públicos.
- Se añadió uso de ubicación actual del administrador, selección por clic, vista previa del radio y edición de geocercas.
- Se añadieron filtros de actividad geográfica por sucursal, empleado y periodo.
- Se añadieron rutas GIS protegidas para configuración, búsqueda, geocodificación inversa y actividad.
- Se agregaron instalador, lanzador, prueba automatizada y guía específicos para Windows 10/11; el laboratorio local utiliza SQLite y no requiere Docker.
- Se ampliaron pruebas unitarias de caché y normalización de geocodificación, además de pruebas de API GIS.

## 0.1.0 — MVP

- Middleware FastAPI, persistencia SQLAlchemy, usuarios, geocercas, checadas y conector inicial de BioStar X.


## 0.2.1 - Hotfix de instalacion Windows

- Se mejora la deteccion de Python 3.12/3.11 sin interrumpir PowerShell por stderr del lanzador.
- Se agrega soporte para indicar `-PythonPath` cuando Python esta en una ruta personalizada.
- Se agregan mensajes claros cuando no existe un runtime compatible.
- `INICIAR-WINDOWS.bat` intenta completar la preparacion inicial cuando falta `.venv` o `.env`.
- Se agrega `VERIFICAR-PYTHON.bat` y se habilita UTF-8 en los lanzadores BAT.

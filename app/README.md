# CANE-IT Asistencia 1.2.1 (app móvil)

App para Android e iPhone con la que los empleados registran su asistencia en el **CANE-IT Attendance Hub** de su
empresa. Necesita un Hub **0.9.3 o posterior** para la foto de evidencia (con un Hub 0.9.2 funciona igual que la 1.1.0).

## Novedades de 1.2.1

Revisión a fondo para teléfonos sencillos, probada instalada en emuladores Android 7.0 (el mínimo) y Android 15:

- **Permiso de cámara negado:** en 1.2.0 la app volvía a pedir el permiso en un ciclo sin fin y la pantalla de la
  foto se quedaba girando. Ahora explica qué pasó y ofrece «Abrir ajustes»; al regresar con el permiso dado, la
  cámara se abre sola.
- **Cámara abriéndose dos veces:** el aviso de permiso ya no provoca que se abra una segunda cámara (los teléfonos
  de gama baja solo permiten una a la vez).
- **Foto a 480p:** la cámara frontal se pide a 480p, que es justo lo que necesita la evidencia. Menos memoria y una
  foto más rápida que a 720p o más.
- **Sin copias de la foto en el teléfono:** la foto original que deja la cámara se borra en cuanto se procesa.
- El aviso de privacidad dice «lee cómo se usan tus datos» (antes solo mencionaba la ubicación).

## Novedades de 1.2.0

- **Foto de evidencia (selfie).** Si la empresa activa la regla en el Hub 0.9.3 (*Reglas de checada → Foto de
  evidencia*), al tocar el botón de checada la app abre la **cámara frontal** dentro de la propia app y el empleado
  toma su foto. No hay galería ni cámara trasera: la foto siempre se toma en vivo, en ese momento.
  - La app la deja derecha, de 480 px de ancho y de 40 a 80 KB, **sin metadatos** (sin GPS ni modelo del teléfono).
  - Su huella SHA-256 entra en la firma del teléfono (`caneit-punch-v2`: sesión, llave, tipo, coordenadas y la
    huella de la foto). Si la foto cambiara después, el Hub rechaza la checada.
  - **Opcional:** aparece «Checar sin foto». **Obligatoria:** sin foto no se puede checar; si el empleado negó el
    permiso de la cámara, la app lo explica y ofrece «Abrir ajustes».
  - La checada termina con «Con foto de evidencia» y el historial muestra «· con foto».
- Con un Hub anterior a 0.9.3 la app firma exactamente como la 1.1.0.
- Nuevas dependencias: `camera` (cámara frontal) e `image` (reducir la foto y quitar metadatos).

## Novedades de 1.1.0

- **Checadas firmadas por el teléfono.** Al activarse, la app crea una llave EC P-256 dentro del hardware seguro
  (Android Keystore, StrongBox si existe; Secure Enclave en iPhone). La llave no se puede copiar ni exportar y el
  sistema solo deja usarla justo después de la huella, el rostro o el PIN. Cada checada se firma y el Hub 0.9.2
  verifica la firma antes de procesarla. Una app modificada o una sesión copiada a otro equipo ya no pueden checar.
- Teléfonos activados con 1.0.0: al actualizar, la app crea su llave y la registra sola. No hace falta otro código.
- El teléfono necesita bloqueo de pantalla. Sin él, la app lo avisa y el Hub registra el intento como «sin bloqueo».
- **iPhone:** el enlace «Activar en este teléfono» ya no lleva el código (otra app podría registrar el mismo esquema).
  Abre la app con la dirección escrita y el empleado captura el código que muestra la página. Escanear el QR desde
  la app sigue siendo la forma recomendada.
- **Compilación release protegida:** sin `android/key.properties` la compilación release se detiene. Ya no existe la
  posibilidad de que salga un APK firmado con la llave de depuración.

- Identificador de la app: `mx.caneit.asistencia` (Android e iOS).
- Android 7.0 o posterior (API 24). iOS 15 o posterior.
- Hecha con Flutter 3.50.

## Cómo funciona

1. El administrador crea la cuenta móvil del empleado en el Hub. El Hub le envía un correo con un **código QR de un
   solo uso** que vence a las 24 horas (configurable).
2. El empleado abre la app y escanea el QR. También puede usar una captura del correo, tocar «Activar en este
   teléfono» si lee el correo en el celular, o escribir la dirección y el código.
3. La app muestra «¿Eres tú?» con su nombre y la empresa. Al confirmar, el teléfono queda ligado a ese empleado
   y a ese servidor. No hay usuario ni contraseña que recordar.
4. Para checar, toca el botón (Registrar entrada, Salida a comer…). La app pide huella, rostro o PIN, toma una sola
   lectura de GPS, firma la checada con la llave del teléfono y la envía. El Hub decide si se acepta (geocerca, horario, secuencia, precisión).

Pantallas: Bienvenida → Escanear / Escribir código → ¿Eres tú? → Aviso de privacidad → Checar · Historial · Mi cuenta.

## Seguridad

- **Conexión fijada al servidor.** Con Cloudflare Tunnel se usa el certificado público normal. Con IP pública o
  red local, el QR trae la huella (SHA-256 de la llave pública) del certificado propio del Hub. La app solo acepta
  ese certificado y, si no coincide, no envía nada.
- **Sesión en el almacenamiento seguro del teléfono** (Android Keystore / Keychain de iOS, solo en este
  dispositivo). El token de acceso dura 30 minutos y el de renovación rota en cada uso. Una copia de la sesión en
  otro equipo cierra ambas.
- **Ubicación solo al checar.** No hay permiso de ubicación en segundo plano. Se descartan lecturas viejas. Si Android
  informa que la ubicación es simulada, el Hub rechaza la checada.
- **Checadas sin duplicados.** Cada checada lleva una llave única. Si se pierde la señal, la app reintenta con la
  misma llave y el Hub nunca la registra dos veces.
- **Firma de cada checada (1.1.0).** Texto firmado: `caneit-punch-v1`, sesión, llave de la checada, tipo y
  coordenadas con 6 decimales (ECDSA-SHA256). Si alguien cambia un dato después de firmar, el Hub la rechaza.
- Android: sin respaldo en la nube de los datos de la app y sin tráfico HTTP sin cifrar.

## Instalar en Android sin tienda

El Hub ofrece la app en `https://<servidor>/app/android` y en el botón «Descargar para Android» del correo. Android
pide permitir «instalar apps de fuentes desconocidas» para el navegador o la app de correo. Cuando la app esté en
Google Play, pon el enlace en *Servicios y configuración → HTTPS y acceso remoto → Enlace de Google Play*: el correo
y la página de activación ofrecerán la tienda.

## Probar en un emulador de PC (NoxPlayer, LDPlayer, BlueStacks)

El APK normal trae solo código ARM, que es lo que usan los teléfonos. Para emuladores usa el **APK para emulador**
(`CANE-IT-Asistencia-1.2.1-emulador.apk`): es la misma app, versión y firma, con el código x86_64 añadido. No lo
distribuyas a empleados, pesa 74 MB en lugar de 48 MB.

* **Android 7 o superior.** En NoxPlayer usa una instancia **Android 9 (64 bits)** desde el Multi-Instance
  Manager. La instancia Android 5.1.1 no puede instalar la app.
* **Bloqueo de pantalla.** La app firma cada checada con la llave del dispositivo y exige un PIN o patrón:
  en el emulador ve a *Ajustes → Seguridad → Bloqueo de pantalla* y pon un PIN.
* **Cámara.** El emulador usa la webcam de la PC como cámara frontal; sin webcam, deja la foto en «Opcional».
* **Ubicación.** El emulador inventa la ubicación; colócala dentro de la geocerca con su herramienta de ubicación
  virtual.

## Compilar

```bash
flutter pub get
flutter analyze && flutter test
# Android firmado con la llave de CANE-IT (requiere android/key.properties, ver FIRMA.md)
# --obfuscate cambia los nombres del código Dart; los símbolos para leer errores quedan en build/symbols (no se publican)
flutter build apk --release --obfuscate --split-debug-info=build/symbols --target-platform android-arm,android-arm64   # APK para descarga directa
flutter build appbundle --release --obfuscate --split-debug-info=build/symbols                                         # AAB para Google Play
```

APK para emuladores de PC (añade x86_64; x86 de 32 bits nunca se empaca porque Flutter no tiene motor x86):

```bash
flutter build apk --release --target-platform android-arm,android-arm64,android-x64 \
  --android-project-arg caneit.emulator=true
```

### iPhone (requiere una Mac o un servicio de compilación en la nube)

Apple solo permite compilar apps de iPhone en macOS con Xcode.

1. Una cuenta de **Apple Developer Program** (99 USD al año) a nombre de CANE-IT.
2. En *Certificates, Identifiers & Profiles*, registrar el identificador `mx.caneit.asistencia`.
3. En una Mac con la versión actual de Xcode: `flutter build ipa --release --obfuscate --split-debug-info=build/symbols` y subir el resultado con Transporter. También
   sirve **Codemagic** (compila en la nube conectando la cuenta de Apple, sin Mac propia).
4. Distribución recomendada para clientes empresariales: **App Store como app no listada** (*Unlisted App*, solo se
   encuentra con el enlace) o **Custom App** por Apple Business Manager.

## Publicar en las tiendas

- **Google Play:** cuenta de desarrollador (25 USD, pago único). Subir el AAB y llenar la ficha. En la declaración
  de ubicación, indicar que es solo en primer plano, para registrar asistencia.
- **Revisión de Apple y Google:** los revisores necesitan entrar a la app. Hay que darles un Hub de demostración
  con dirección pública y un código de activación vigente (o un QR impreso en las notas de revisión).

## Pruebas

- `test/`: 23 pruebas unitarias. Cubren el texto firmado de cada checada, la lectura de QR y enlaces (rechaza `http://` y QR ajenos), la huella del
  certificado (EC y RSA), la renovación de sesión sin perderla y los reintentos de checada con la misma llave.
- `test_e2e/live_hub_test.dart`: contra un Hub real. Cubre certificado equivocado (rechazado), activar, el código que
  no sirve dos veces, el aviso de privacidad, checar, el reintento sin duplicar, el rechazo fuera de la geocerca,
  el historial, la renovación, la reapertura y la desvinculación.
  `CANEIT_E2E=seed.json flutter test test_e2e/live_hub_test.dart`
- `test_e2e/screenshots_test.dart`: genera las capturas de la guía (`--update-goldens`).
- **1.2.1, instalada en un emulador Android 7.0 (el mínimo) contra un Hub 0.9.3 real:** activar con el enlace,
  aviso de privacidad, entrada con selfie (cámara frontal simulada), GPS, PIN del teléfono y foto firmada recibida
  por el Hub; permiso de cámara negado (pantalla «Permite la cámara», «Abrir ajustes» y regreso con la cámara
  abierta); salida sin foto en modo opcional. La app ocupó 64 MB de memoria.

## Lo que no se pudo probar aquí

- **iPhone:** el código de la llave en Secure Enclave está escrito pero no compilado ni probado, porque aquí no hay
  Mac. Hay que compilarlo en una Mac o en Codemagic y probarlo en un iPhone real antes de publicarlo.
- **Android 11 o posterior instalado:** en el servidor de pruebas no hay aceleración de hardware y los emuladores
  Android 11 y 15 se cierran solos al dibujar la app (falla del emulador, no de la app). En esas versiones la firma
  usa otra ruta (huella o PIN con la llave atada a cada uso) que no se pudo ejecutar instalada.
- **Teléfono físico Android:** la cámara real (rotación de la foto, enfoque) y el lector de huella solo se pueden
  confirmar en un teléfono. El emulador entrega fotos de una cámara simulada.

# CANE-IT 0.4.0 — Middleware local con BioStar X

## Arquitectura

```
Teléfono (app / web) ──HTTPS──▶  CANE-IT en el servidor del cliente  ──API REST──▶  BioStar X (local)
                                        │
                                        └── 1 vez al día ──▶  Servidor de licencias (tu nube)
```

Todo corre en el servidor del cliente. Lo único que sale a internet es la validación diaria de la
licencia, que envía: ID de licencia, ID de instalación, número de asientos en uso y versión. Nunca
nombres, ubicaciones ni checadas.

## APIs de BioStar X que se usan

| Uso | Endpoint | Dirección |
|---|---|---|
| Iniciar sesión (cuenta de servicio) | `POST /api/login` → `bs-session-id` | lectura |
| Directorio de empleados (fuente única) | `POST /api/v2/users/search` | lectura |
| Ficha de un empleado | `GET /api/users/{id}` | lectura |
| Eventos de todos los checadores (reportes) | `POST /api/events/search` | lectura |
| Enviar checadas móviles | `POST /api/events/import` (dispositivo virtual, evento 4088) | escritura |
| Crear el dispositivo virtual | `POST /api/v2/virtual_devices` | escritura (una vez) |

CANE-IT nunca crea, modifica ni borra usuarios en BioStar X.

## Usuarios sin duplicados

1. BioStar X es la fuente maestra. El directorio se sincroniza cada 15 min (configurable).
2. La cuenta móvil se crea desde **Directorio BioStar X → Crear cuenta móvil**. Ya no existe alta manual de empleados.
3. La base de datos impide vincular dos cuentas al mismo ID de BioStar X.
4. Si BioStar X deshabilita, vence o elimina a un empleado, su checada móvil se apaga sola y libera el asiento de licencia.

## Licencias (bloques de 20)

**Una sola vez, como proveedor:**
1. `python scripts/license_tool.py genkey` → guarda la clave PRIVADA en un lugar seguro.
2. Pega la clave PÚBLICA en `app/license_key.py` antes de empaquetar el instalador.
3. Despliega el servidor de licencias en tu nube (HTTPS obligatorio):
   ```
   LICENSE_SIGNING_KEY=<privada> LICENSE_ADMIN_TOKEN=<token largo aleatorio> \
   LICENSE_PUBLIC_URL=https://licencias.tudominio.com \
   uvicorn license_server.server:app --host 0.0.0.0 --port 8080
   ```

**Por cada cliente:**
```
curl -X POST https://licencias.tudominio.com/admin/licenses \
  -H "Authorization: Bearer <token>" -H "Content-Type: application/json" \
  -d '{"customer":"Cliente SA","blocks":3,"months":12}'
```
La respuesta trae `license_text`; el cliente la pega en **Licencia y teléfonos**. Para ampliar a más
bloques: `PATCH /admin/licenses/{id}` con `{"blocks": 4}` (no hace falta otro archivo). También
`{"status":"suspended"|"revoked"|"active"}` y `{"release_installation": true}` si el cliente cambia de servidor.

**Reglas:** 1 asiento = 1 empleado con checada móvil habilitada. Sin licencia: modo demostración (2).
La licencia queda ligada al primer servidor que la valida. Sin internet sigue funcionando 7 días;
después se detienen las checadas móviles (el panel y los reportes siguen funcionando).

## Reportes

- Cada 5 min se leen los eventos de BioStar X con código de autenticación exitosa
  (`BIOSTAR_ATTENDANCE_EVENT_CODES`, por defecto `4096-4111,4864-4879,4088`).
- El reporte combina checadores físicos y checadas móviles. Una checada móvil que ya llegó a BioStar X
  se cuenta una sola vez; si aún no llega, aparece como "pendiente".
- Entrada/salida se toman de la tecla T&A (`BIOSTAR_TNA_KEYS_JSON`) o del tipo de checada móvil. Sin
  teclas, el primer evento del día es la entrada y el último la salida.
- "Leer eventos de BioStar X" en la pantalla de reportes relee el rango elegido (útil si un checador
  estuvo desconectado y subió eventos tarde).

## API móvil v1 (para la app nativa)

| Método | Ruta |
|---|---|
| POST | `/api/mobile/v1/auth/login` `{username, password, device_id, device_name, platform}` |
| POST | `/api/mobile/v1/auth/refresh` `{refresh_token, device_id}` (el refresh rota en cada uso) |
| POST | `/api/mobile/v1/auth/logout` |
| GET | `/api/mobile/v1/me` (perfil, geocercas permitidas, tipos de checada, estado de licencia) |
| POST | `/api/mobile/v1/punches` `{punch_type, latitude, longitude, accuracy_m, mock_location, idempotency_key}` |
| GET | `/api/mobile/v1/punches` (historial propio) |

Con `MOBILE_SINGLE_DEVICE=true` cada empleado queda ligado a un teléfono; el administrador lo libera
en **Licencia y teléfonos**.

## Pendiente de validar en un BioStar X real

1. **T&A nativo de BioStar X:** la documentación de Suprema indica que los dispositivos virtuales no se
   pueden seleccionar en la configuración de T&A. Las checadas móviles sí quedan en el registro de
   eventos de BioStar X y en el reporte de CANE-IT, pero hay que confirmar en un piloto si el módulo
   T&A de BioStar X las toma. Si no, el reporte de horas oficial sería el de CANE-IT.
2. **Códigos de evento:** confirmar con eventos reales que los códigos configurados cubren los
   checadores del cliente (huella, rostro, tarjeta).
3. **Licencia de Event Log API:** `POST /api/events/import` requiere esa licencia en BioStar X.

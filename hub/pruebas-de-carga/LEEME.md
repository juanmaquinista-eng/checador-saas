# Prueba de carga 0.7.2: cambio de turno de 500 empleados

Escenario (`scripts/load_test.py`): 500 empleados con acceso móvil, 100 peticiones en paralelo, BioStar X fuera de línea (todo queda en la cola durable).

1. Los 500 teléfonos inician sesión.
2. Los 500 marcan **entrada** al mismo tiempo; los primeros 50 tocan dos veces (misma clave), 550 peticiones.
3. Los 500 marcan **salida** mientras 10 supervisores generan el reporte de asistencia del día.
4. Auditoría directa en la base de datos.

| Base | Inicio de sesión | Entrada | Salida | Reportes | Checadas / cola / claves duplicadas |
|---|---|---|---|---|---|
| SQLite (incluida) | 500 de 500 | 550 de 550 · p95 2.3 s | 500 de 500 · p95 3.0 s | 10 de 10 · p50 7.6 s | 1000 / 1000 / 0 |
| PostgreSQL 16 | 500 de 500 | 550 de 550 · p95 3.3 s | 500 de 500 · p95 3.5 s | 10 de 10 · p50 2.4 s | 1000 / 1000 / 0 |

Todas las verificaciones pasaron en ambas bases: ninguna checada perdida ni duplicada, una sola checada por doble toque y cada checada en la cola hacia BioStar X.
Equipo de prueba: servidor Linux de 4 núcleos (servidor y generador de carga en el mismo equipo), un solo proceso de CANE-IT.
El inicio de sesión es la fase más pesada (verificación Argon2) y en la vida real ocurre una vez cada 30 días por teléfono.

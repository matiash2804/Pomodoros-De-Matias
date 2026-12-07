# 06 — Resultados de pruebas

Fecha: 2026-12-07
Commit de implementación validado: `7cdc518` (sobre `migration/neon-postgresql`)

## 1. Entorno

| Elemento | Versión / detalle |
| --- | --- |
| Sistema | Windows (win32) |
| Python local | 3.11.9 |
| Python declarado para Vercel | 3.12 (`.python-version`) |
| PostgreSQL de integración | 16.2 (instancia temporal `pgserver` 0.1.4) |
| psycopg en pruebas | 3.3.9 (`requirements.txt`: `>=3.2,<4`) |
| FastAPI | 0.162.0 en el entorno de pruebas |
| Base de pruebas | Temporal, descartable, en `%TEMP%`; nunca producción |
| Dependencias de desarrollo | `requirements-dev.txt` (`pgserver`) |

## 2. Comandos ejecutados

Suite completa (unitarias + integración real):

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
pip install -r requirements.txt -r requirements-dev.txt
python -m unittest discover -s tests -v
```

Resultado final:

```text
Ran 49 tests in 24.423s
OK
```

- **49 aprobadas**
- **0 fallidas**
- **0 omitidas** en la ejecución completa
- 38 unitarias/con mocks + 11 de integración con PostgreSQL real

Sin `pgserver` instalado, la clase de integración se omite explícitamente con el mensaje “pgserver no está instalado”; nunca se simula una prueba real.

## 3. Cobertura por archivo

| Archivo | Pruebas | Tipo |
| --- | --- | --- |
| `tests/test_server.py` | 18 | Unitarias, mocks y contrato HTTP |
| `tests/test_history.py` | 12 | Parsing CSV/SQL, reconciliación, auditoría privada opcional |
| `tests/test_migrations.py` | 8 | Manifiesto, checksums, envoltura transaccional, ausencia de Supabase |
| `tests/test_database.py` | 11 | Integración con PostgreSQL real |

Casos cubiertos:

- arranque de la app y recursos PWA;
- login, cookie segura, logout, origen cruzado, clave incorrecta;
- 401 sin cookie y 503 sin `DATABASE_URL`;
- normalización de DSN: TLS por defecto, `verify-full` preservado, localhost sin TLS, DSN inválido;
- archivos privados no servidos y `Cache-Control: no-store`;
- parsing `HH:MM:SS`, Unicode, fechas, totales e IDs duplicados;
- exportación CSV reimportable y compatibilidad con el encabezado antiguo;
- migración idempotente y rechazo de checksum alterado;
- columna generada calculada por PostgreSQL;
- CRUD completo contra PostgreSQL real;
- aislamiento por propietario y conflicto 409 con ID ajeno;
- restricciones CHECK de la base;
- estadísticas y preservación de fechas calendario (2025-12-31 / 2026-01-01);
- importación CSV repetida sin duplicados;
- reintento del ciclo completado sin duplicados;
- pipeline de importación histórica: 3 filas, segunda ejecución 0 inserts / 3 updates, verificación exacta, rechazo de propietario ajeno, detección de esquema incompleto;
- exportación de solo lectura y reimportación del CSV exportado (round-trip).

## 4. Prueba manual del pipeline real (61 registros)

Se ejecutó con una base PostgreSQL 16.2 temporal y las fuentes privadas reales:

```powershell
$env:DATABASE_URL_UNPOOLED = "<postgres temporal>"
$env:POMODORO_ALLOWED_USER_ID = "<uuid de prueba>"
python scripts/migrate.py --dry-run
python scripts/migrate.py
python scripts/migrate.py --verify-only
python scripts/import_history.py
python scripts/import_history.py --apply --report backups/private/e2e_import_report.json
python scripts/import_history.py --apply --report backups/private/e2e_import_report_second.json
python scripts/verify_data.py --expected-report backups/private/e2e_import_report.json
```

Resultados:

| Paso | Resultado |
| --- | --- |
| `migrate --dry-run` | `pending 002_neon_baseline.sql` |
| `migrate` | `applied`, esquema verificado |
| `migrate --verify-only` | 9 columnas, 3 índices |
| import dry-run | 61 insertarían, 0 actualizarían |
| import apply #1 | 61 insertados, 0 actualizados, 0 conflictos |
| import apply #2 | 0 insertados, 61 actualizados, 0 conflictos |
| verify | 61 sesiones, 6.825 min, 113 h 45 min, 250 ciclos, 2 materias, 1 propietario, 0 totales inconsistentes, OK |

## 5. Qué NO está probado

- Neon alojado (no hay credenciales ni proyecto creado en este entorno).
- Vercel productivo con las nuevas variables.
- Exportación real de la base Supabase anterior (sin acceso).
- Concurrencia real multi-instancia del rate limit de login (el diccionario es por instancia).
- Carga masiva de un CSV de producción mayor a los 61 registros locales.

Estas pruebas quedan como operaciones productivas pendientes para Work y están detalladas en `08_CHECKLIST_PRODUCCION.md`.

## 6. Reproducibilidad

- Las pruebas de integración crean su propia base y la eliminan al terminar.
- `TEST_DATABASE_URL` remoto se rechaza salvo `ALLOW_REMOTE_TEST_DATABASE=1`; así no se puede apuntar por accidente a producción.
- Los tests que dependen de archivos privados se omiten si el clon no los tiene; no fallan ni inventan datos.

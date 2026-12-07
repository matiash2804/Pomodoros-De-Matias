# 03 — Migraciones SQL

## 1. Archivos y orden

| Orden | Archivo | SHA-256 | Se ejecuta en Neon |
| --- | --- | --- | --- |
| Histórico | `migrations/001_pomodoro_sessions.sql` | `e595ba40f8fd6990c1fe9b487b238f4e81f9cb7af5cd2ef9b07d7c15eca7ee01` | **No** |
| 1 | `migrations/002_neon_baseline.sql` | `53fb57276703880cfa92f349464598a75507d3938e24471b1bfc2fd673512b31` | **Sí** |
| Manifiesto | `migrations/neon.txt` | `a0e48d8a660391ba96d342bd00a5a6180bdce8029e7ca9c6d276210de9ba49f4` | — |

El SHA-256 corresponde al contenido exacto versionado (LF, `.gitattributes` normaliza a LF). Verificado contra el blob de Git:

```powershell
git show HEAD:migrations/002_neon_baseline.sql | python -c "import sys,hashlib;print(hashlib.sha256(sys.stdin.buffer.read()).hexdigest())"
```

## 2. Por qué 001 no se ejecuta en Neon

`001_pomodoro_sessions.sql` es la definición original de Supabase:

- FK `user_id references auth.users(id) on delete cascade`;
- `create extension if not exists pgcrypto`;
- RLS habilitado/forzado;
- políticas con `auth.uid()`;
- `grant ... to authenticated` y `revoke ... from anon`.

Nada de eso existe en Neon. El archivo se conserva con un encabezado de advertencia para mantener la trazabilidad y como referencia de rollback en Supabase.

## 3. Esquema de 002

Tabla `public.pomodoro_sessions`:

| Columna | Tipo | Restricción |
| --- | --- | --- |
| `id_estudio` | `text` | PK, longitud 1–80 sin espacios extremos |
| `user_id` | `uuid` | NOT NULL, sin FK (Neon no tiene `auth.users`) |
| `fecha` | `date` | NOT NULL |
| `materia` | `text` | NOT NULL, longitud 1–120 |
| `cantidad` | `integer` | `> 0` y `<= 100` |
| `tiempo` | `integer` | `> 0` y `<= 600` |
| `total_minutos` | `integer` | `GENERATED ALWAYS AS (cantidad * tiempo) STORED` |
| `created_at` | `timestamptz` | NOT NULL, `now()` |
| `updated_at` | `timestamptz` | NOT NULL, `now()` |

Restricciones e índices:

- `pomodoro_sessions_total_limit`: `cantidad * tiempo <= 60000`.
- `pomodoro_sessions_user_fecha_idx`: `(user_id, fecha DESC)`.
- `pomodoro_sessions_user_materia_idx`: `(user_id, materia)`.
- PK implícita `pomodoro_sessions_pkey`.

Sin extensiones, sin secuencias, sin triggers, sin funciones propias, sin dependencias de Supabase.

## 4. Seguridad transaccional

El archivo empieza con `begin;` y termina con `commit;`, por lo que puede pegarse en el editor SQL de Neon o ejecutarse con `psql -f`.

`scripts/migrate.py`:

1. Lee `migrations/neon.txt` (ignora comentarios).
2. Verifica que cada archivo exista y calcula su SHA-256.
3. Crea `public.schema_migrations (version PK, checksum, applied_at)` si no existe.
4. Si una versión ya está aplicada con el mismo checksum: la omite.
5. Si está aplicada con otro checksum: **falla** y no reaplica. Los cambios deben ir en una migración nueva.
6. Quita el `BEGIN/COMMIT` externo y ejecuta el cuerpo dentro de una transacción, insertando el registro en la misma transacción. Si algo falla, rollback total.
7. Al finalizar valida columnas, tipos, nulabilidad e índices.

El bloque `DO` de 002 también valida:

- que la tabla exista o la crea;
- si ya existe, que tenga las 9 columnas con tipos correctos;
- que las columnas obligatorias sean NOT NULL;
- que `total_minutos` sea una columna generada con la expresión `cantidad * tiempo`;
- que los índices se hayan creado.

Si la tabla existente es incompatible, lanza excepción con la lista de columnas problemáticas y hace rollback. No usa `DROP TABLE`, `TRUNCATE` ni borrados.

## 5. Comandos

Con la conexión **directa** de Neon (sin `-pooler`):

```powershell
$env:DATABASE_URL_UNPOOLED = "<cadena directa de Neon>"
python scripts/migrate.py --dry-run
python scripts/migrate.py
python scripts/migrate.py --verify-only
```

Salida real de la validación local (PostgreSQL 16.2 temporal):

```text
pending  002_neon_baseline.sql sha256=53fb57276703880cfa92f349464598a75507d3938e24471b1bfc2fd673512b31
applied  002_neon_baseline.sql sha256=53fb57276703880cfa92f349464598a75507d3938e24471b1bfc2fd673512b31
OK esquema verificado: 9 columnas, 3 índices.
```

La segunda ejecución reporta `skipped` y no modifica nada.

## 6. Verificación manual del esquema

```sql
SELECT version, checksum, applied_at
FROM public.schema_migrations
ORDER BY version;

SELECT column_name, data_type, is_nullable, is_generated
FROM information_schema.columns
WHERE table_schema = 'public' AND table_name = 'pomodoro_sessions'
ORDER BY ordinal_position;

SELECT indexname FROM pg_indexes
WHERE schemaname = 'public' AND tablename = 'pomodoro_sessions';
```

Resultado esperado: una fila en `schema_migrations`, 9 columnas y 3 índices (`pkey`, `user_fecha`, `user_materia`).

## 7. Política de cambios futuros

- No editar una migración ya aplicada.
- Crear `003_descripcion.sql`, agregarla al final de `migrations/neon.txt` y ejecutar el runner.
- Cada migración nueva debe ser transaccional, idempotente o fallar explícitamente, y dejar una consulta de verificación.
- Prohibido `DROP TABLE`, `TRUNCATE` y borrados masivos en producción.

## 8. Recuperación

- Si 002 falla, la transacción deja la base intacta.
- Si una migración posterior falla, las anteriores quedan registradas; corregir con una migración nueva, no reescribiendo el historial.
- Para volver atrás el esquema: restaurar una rama/snapshot de Neon o un dump previo (ver `07_PLAN_ROLLBACK.md`). No ejecutar DROP manual.

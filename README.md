# Pomodoro Matías Henquín

Aplicación personal de estudio con temporizador Pomodoro, estadísticas y una API FastAPI respaldada por **Neon PostgreSQL**. El hosting sigue siendo Vercel y el repositorio GitHub; no queda ninguna dependencia activa de Supabase en el código.

## Componentes

- `index.html`, `styles.css`, `app.js`: interfaz adaptable, temporizador y gráficos calculados a partir de las sesiones que devuelve la API.
- `server.py`: API FastAPI, autenticación por clave + cookie firmada, operaciones PostgreSQL, importación CSV y exportaciones CSV/XLSX. Sólo sirve una lista explícita de archivos públicos (nunca respaldos, migraciones, tests ni `.env`).
- `migrations/002_neon_baseline.sql`: esquema canónico para Neon (sin `auth.users`, sin RLS de Supabase).
- `migrations/001_pomodoro_sessions.sql`: migración histórica de Supabase, conservada sólo como referencia. **No se ejecuta en Neon.**
- `migrations/neon.txt`: orden de migraciones que aplica `scripts/migrate.py`.
- `scripts/audit_history.py`, `scripts/import_history.py`, `scripts/export_sessions.py`, `scripts/verify_data.py`: auditoría, exportación de solo lectura, importación idempotente y verificación del historial.
- `manifest.json`, `sw.js`, `icon.svg`: PWA. El service worker sólo cachea recursos estáticos, nunca `/api/`.

## Arquitectura

```text
Navegador (PWA en Vercel)
        │  HTTPS + cookie HttpOnly/Secure/SameSite=Strict
        ▼
FastAPI (server.py, función Python de Vercel)
        │  psycopg 3, TLS, consultas parametrizadas
        ▼
Neon PostgreSQL (conexión pooled para runtime, directa para migraciones)
```

GitHub sigue siendo la fuente del despliegue. Vercel conserva el dominio actual. Neon es el único motor de persistencia.

## Variables de entorno

| Variable | Uso |
| --- | --- |
| `DATABASE_URL` | Conexión **pooled** de Neon (host con `-pooler`). La usa el runtime. |
| `DATABASE_URL_UNPOOLED` | Conexión **directa** de Neon. La usan migraciones, importación/exportación y verificación. |
| `POMODORO_ALLOWED_USER_ID` | UUID interno del único propietario. Conserva el valor histórico; ya no es un usuario de Supabase Auth. |
| `POMODORO_ACCESS_PASSWORD` | Clave de acceso de la aplicación. |
| `POMODORO_SESSION_SECRET` | Secreto de firma HMAC, mínimo 32 bytes. |
| `SOURCE_DATABASE_URL` | Opcional: conexión de **solo lectura** a la base anterior, sólo para `scripts/export_sessions.py`. |
| `TEST_DATABASE_URL` | Opcional: PostgreSQL local para pruebas de integración. Nunca producción. |

La integración oficial Neon ↔ Vercel puede inyectar también `POSTGRES_URL`, `PGHOST`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`, etc. La aplicación usa exclusivamente `DATABASE_URL` y `DATABASE_URL_UNPOOLED`; las demás son equivalentes del proveedor y no se leen.

`.env.example` contiene únicamente valores ficticios. Los valores reales van en Vercel → Settings → Environment Variables y en un `.env` local ignorado por Git.

## Puesta en marcha local

Python 3.11 o superior:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
python -m pip install -r requirements.txt
python -m uvicorn server:app --reload
```

La portada abre en `http://127.0.0.1:8000`. Sin configuración válida el backend responde cerrado (503) y no inventa almacenamiento alternativo.

## Migraciones en Neon

Usar siempre la conexión directa (sin `-pooler`):

```powershell
$env:DATABASE_URL_UNPOOLED = "<cadena directa de Neon>"
python scripts/migrate.py --dry-run
python scripts/migrate.py
python scripts/migrate.py --verify-only
```

El runner registra cada archivo en `public.schema_migrations` con su SHA-256. Una migración ya aplicada con otro checksum se rechaza: los cambios nuevos deben ir en una migración incremental. `002_neon_baseline.sql` valida la estructura existente y falla explícitamente si encuentra una tabla incompatible; no usa `DROP` ni `TRUNCATE`.

## Historial

Fuentes, en orden de autoridad:

1. `--source-csv`: exportación de producción de la base actual (recomendada antes del corte).
2. `Control de horas de estudio (Copia 1) - Hoja 1.csv` (original local).
3. `backups/private/002_seed_sessions.sql` (seed derivado del CSV).

```powershell
python scripts/audit_history.py
python scripts/export_sessions.py          # sólo si SOURCE_DATABASE_URL está configurada
python scripts/import_history.py --source-csv backups/private/production_export_...csv
python scripts/import_history.py --source-csv backups/private/production_export_...csv --apply
python scripts/verify_data.py --expected-report backups/private/import_report_....json
```

La importación es idempotente por `id_estudio`: se puede repetir sin duplicar sesiones. Los IDs que sólo existen en una fuente secundaria se conservan; los conflictos del mismo ID se resuelven a favor de la fuente más autoritativa y se informan. El contenido idéntico con IDs distintos se reporta pero nunca se fusiona automáticamente. Los informes quedan en `backups/private/` (ignorado por Git).

Estado local verificado: 61 sesiones, 6.825 minutos (113 h 45 min), del 2025-11-17 al 2026-02-22, 250 ciclos, 2 materias. La segunda importación actualiza 61 filas y no inserta ninguna.

## Pruebas

```powershell
pip install -r requirements.txt -r requirements-dev.txt
python -m unittest discover -s tests -v
```

- Pruebas unitarias y con mocks: contrato de la API, autenticación, validación, parsing CSV, reconciliación, manifiesto de migraciones y endurecimiento de archivos estáticos.
- Pruebas de integración con **PostgreSQL real**: `pgserver` inicia una instancia temporal y descartable. Si `TEST_DATABASE_URL` apunta a un host remoto, las pruebas se omiten salvo `ALLOW_REMOTE_TEST_DATABASE=1`.
- Las pruebas con mocks no se presentan como pruebas contra Neon.

## Seguridad

- Consultas parametrizadas en todas las operaciones; sin SQL dinámico con datos del usuario.
- El frontend nunca recibe credenciales de base de datos.
- Cookie `HttpOnly`, `Secure` (bajo HTTPS), `SameSite=Strict`; las mutaciones validan el header `Origin`.
- Límite de intentos de login en memoria y bloqueo temporal; no se reintrodujo OTP.
- Sólo el backend conoce la conexión Neon; no hay Data API pública ni RLS que dependa de Supabase.
- `backups/`, el CSV fuente, `.env`, dumps y reportes privados están excluidos por `.gitignore` y `.vercelignore`.
- La API responde `Cache-Control: no-store`; el service worker excluye `/api/`.

## Estado de la migración productiva

La implementación local está lista y validada contra PostgreSQL 16 real. **Neon todavía no está conectado a Vercel**: la instancia publicada responde `database_configured: false` y `auth_configured: false`. La migración productiva queda a cargo de ChatGPT Work siguiendo `docs/migration-neon/09_PROMPT_CHATGPT_WORK.txt`.

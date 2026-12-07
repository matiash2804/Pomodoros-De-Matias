# 02 — Arquitectura final

## 1. Vista general

```text
GitHub (MatiasH2804/Pomodoros-De-Matias)
        │  rama migration/neon-postgresql → main (sólo tras validar)
        ▼
Vercel (proyecto existente, dominio pomodoros-de-matias.vercel.app)
        │
        ├── Recursos estáticos (index.html, app.js, styles.css, manifest, sw.js, icon.svg)
        │      servidos por una lista blanca explícita en server.py
        │
        └── Función Python (server.py, FastAPI)
               │  DATABASE_URL pooled (TLS)
               ▼
        Neon PostgreSQL — proyecto POMODORO-MATIAS
               ▲
               │  DATABASE_URL_UNPOOLED directa
        Scripts locales de migración / importación / exportación
```

## 2. Componentes y responsabilidades

| Componente | Archivo | Responsabilidad |
| --- | --- | --- |
| API | `server.py` | Autenticación, validación, CRUD, CSV/XLSX, archivos públicos |
| Esquema Neon | `migrations/002_neon_baseline.sql` | Tabla, checks, columna generada, índices, validaciones |
| Manifiesto | `migrations/neon.txt` | Orden de migraciones aplicables a Neon |
| Runner | `scripts/migrate.py` | Transacciones, `schema_migrations`, checksums, verificación |
| Auditoría | `scripts/audit_history.py` | Conteos, fechas, hashes, duplicados, conflictos |
| Importación | `scripts/import_history.py` | Reconciliación, upsert idempotente, reporte privado |
| Exportación | `scripts/export_sessions.py` | Snapshot de solo lectura de la base anterior |
| Verificación | `scripts/verify_data.py` | Esquema + integridad + comparación con el reporte |
| Pruebas | `tests/` | Unitarias, mocks y PostgreSQL real temporal |

## 3. Conexión a Neon

- Runtime: `DATABASE_URL` con host `-pooler` (PgBouncer en modo transacción).
- Administración: `DATABASE_URL_UNPOOLED` con host directo, sin `-pooler`.
- Driver: `psycopg` 3, ya presente en `requirements.txt`. No se agregó ORM ni capa de abstracción.
- `prepare_threshold=None` desactiva prepared statements con nombre, necesarios para el pooler transaccional de Neon.
- Una conexión corta por request; el context manager de psycopg hace commit/rollback y cierra la conexión. No se guardan conexiones globales en el runtime serverless.
- TLS: se conservan `sslmode`, `channel_binding` y demás parámetros entregados por Neon. Si falta `sslmode` en un host remoto se agrega `require`. Para `localhost` no se fuerza TLS (pruebas locales).
- Timeouts: `connect_timeout=8`; `maxDuration` de Vercel sigue en 30 s.
- No hay reintentos automáticos de escrituras. Un fallo devuelve 503 y el frontend conserva el ciclo pendiente con un UUID estable, por lo que el reintento manual no duplica.
- Errores de PostgreSQL: se registran en el servidor y se devuelve un mensaje genérico; nunca se expone SQL, host ni credenciales.

## 4. Variables de entorno

| Variable | Obligatoria | Uso | Equivalencia Neon/Vercel |
| --- | --- | --- | --- |
| `DATABASE_URL` | Sí (runtime) | Conexión pooled | Neon suele inyectar `DATABASE_URL` |
| `DATABASE_URL_UNPOOLED` | Sí (scripts) | Conexión directa | Neon suele inyectar `DATABASE_URL_UNPOOLED` |
| `POMODORO_ALLOWED_USER_ID` | Sí | UUID interno del propietario | Propia de la app |
| `POMODORO_ACCESS_PASSWORD` | Sí | Clave de acceso | Propia de la app |
| `POMODORO_SESSION_SECRET` | Sí (≥32 bytes) | Firma HMAC de cookie | Propia de la app |
| `SOURCE_DATABASE_URL` | Sólo exportación | Base anterior, solo lectura | Temporal |
| `TEST_DATABASE_URL` | Sólo pruebas | PostgreSQL local | Temporal |

Si la integración oficial de Neon con Vercel inyecta otros nombres (`POSTGRES_URL`, `PGHOST`, `PGUSER`, `PGPASSWORD`, `PGDATABASE`, `PGSSLMODE`), la aplicación **no los lee**. Hay que mapear/copiar el valor pooled a `DATABASE_URL` y el directo a `DATABASE_URL_UNPOOLED`, o crear esas dos variables manualmente.

## 5. Modelo de seguridad

- El navegador nunca recibe credenciales de base de datos.
- No existe Data API pública ni RLS de Supabase. El único acceso a Neon es el backend.
- Toda consulta filtra por `user_id = POMODORO_ALLOWED_USER_ID` y usa parámetros.
- Cookie `HttpOnly`, `Secure` bajo HTTPS, `SameSite=Strict`, expiración 30 días.
- Las mutaciones validan `Origin` contra el host efectivo.
- Login con comparación en tiempo constante y límite de 8 intentos/5 minutos por IP (en memoria, por instancia).
- Lista blanca de archivos estáticos: no se sirven `.env`, respaldos, migraciones, tests, scripts ni CSV.
- `/api/*` responde `Cache-Control: no-store`; el service worker no cachea API.
- El usuario de runtime recomendado tiene sólo `SELECT, INSERT, UPDATE, DELETE` sobre `public.pomodoro_sessions`.

## 6. Decisiones técnicas y justificación

1. **Conservar psycopg 3.** Ya estaba en producción, soporta Neon/pooler y evita una dependencia nueva.
2. **No usar ORM.** El dominio es una tabla y consultas simples; un ORM agregaría peso y abstracción sin beneficio.
3. **Conexión por request.** Menos estado en serverless; Neon pooler absorbe el costo. No se introduce un pool global con riesgo de conexiones colgadas.
4. **Conservar `POMODORO_ALLOWED_USER_ID`.** Mantiene el UUID histórico y evita que los registros importados queden con otro dueño. Se documenta que ya no es un usuario de Supabase Auth.
5. **No replicar RLS en Neon.** Sin API pública ni roles de navegador, RLS no aporta y complicaría el runtime. La separación de privilegios se hace con roles de PostgreSQL.
6. **Migración 002 separada de 001.** Preserva la trazabilidad histórica de Supabase y evita ejecutar objetos incompatibles en Neon.
7. **Lista blanca estática en lugar de `StaticFiles` global.** Cierra una exposición real sin cambiar ninguna URL pública.
8. **Sin cambios de frontend.** El contrato HTTP se mantiene; `app.js`, `index.html` y `styles.css` quedaron intactos.

## 7. Flujo de datos

1. El navegador hace login y recibe la cookie.
2. `GET /api/sessions` devuelve las filas del propietario; el frontend calcula historial y gráficos.
3. Al guardar, `POST/PUT` valida con Pydantic y ejecuta SQL parametrizado.
4. Al completar un Pomodoro, el frontend genera un UUID y lo envía; si falla, lo conserva en `localStorage` y reintenta el mismo ID (upsert idempotente).
5. Importación/exportación usan los mismos endpoints autenticados; la importación histórica masiva se hace por script con la conexión directa.

## 8. PWA

- `sw.js` cachea sólo `/`, `/styles.css`, `/app.js`, `/manifest.json`, `/icon.svg`.
- Excluye explícitamente `/api/`.
- `index.html`, `app.js`, `sw.js` se sirven con `Cache-Control: no-cache`; CSS/icon/manifest con 1 hora.
- No se cambió la identidad visual ni el icono.

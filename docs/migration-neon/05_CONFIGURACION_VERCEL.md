# 05 — Configuración de Vercel y Neon

## 1. Proyecto existente (no crear otro)

| Dato | Valor |
| --- | --- |
| Repositorio | `MatiasH2804/Pomodoros-De-Matias` |
| Rama de trabajo | `migration/neon-postgresql` |
| Dominio productivo | `https://pomodoros-de-matias.vercel.app/` |
| Proyecto Vercel | El que ya sirve ese dominio (verificar el nombre exacto en el dashboard; no crear un proyecto nuevo) |
| Framework | Python / FastAPI (`server.py`) |
| `vercel.json` | `functions.server.py.maxDuration = 30`; no contiene secretos |
| Python | `.python-version` = `3.12` |

No se cambia el dominio ni se genera una segunda aplicación Vercel.

## 2. Proyecto Neon

| Dato | Valor |
| --- | --- |
| Nombre solicitado | `POMODORO-MATIAS` (si el panel rechaza mayúsculas, usar `pomodoro-matias` y documentarlo) |
| Plan | Free tier, si alcanza. **No contratar planes pagos sin autorización.** |
| Motor | PostgreSQL 17 (o la versión estable actual de Neon) |
| Base | `neondb` (por defecto) |
| Región recomendada | AWS `us-east-1`, para coincidir con la región por defecto de las funciones Vercel `iad1` |
| Rama | `main` / producción |
| Conexiones | pooled (`-pooler`) para runtime; directa (sin `-pooler`) para migraciones |

Antes de crear, revisar la consola de Neon para no duplicar un proyecto existente con el mismo propósito.

Alternativa de región: cambiar la región de las funciones Vercel a la de Neon. No hacerlo sin medir; por defecto Vercel usa `iad1`.

## 3. Variables de entorno

Configurar en Vercel → Project → Settings → Environment Variables. Marcar como secretas las que correspondan. Aplicar primero a **Preview** y luego a **Production**.

| Nombre | Valor | Entornos |
| --- | --- | --- |
| `DATABASE_URL` | Cadena **pooled** de Neon (host con `-pooler`, `sslmode=require`, `channel_binding=require`) | Preview, Production |
| `DATABASE_URL_UNPOOLED` | Cadena **directa** de Neon (sin `-pooler`) | Preview, Production (usada por scripts, no por el runtime) |
| `POMODORO_ALLOWED_USER_ID` | UUID interno del propietario | Preview, Production |
| `POMODORO_ACCESS_PASSWORD` | Clave larga y única | Preview, Production |
| `POMODORO_SESSION_SECRET` | ≥32 bytes aleatorios | Preview, Production |

Generar el secreto:

```powershell
python -c "import secrets; print(secrets.token_urlsafe(48))"
```

Reglas:

- No pegar credenciales en `vercel.json`, GitHub, README, logs ni capturas.
- No usar la misma base Neon para Preview y Production. Para Preview, crear una **rama Neon** o una base separada y apuntar allí las variables de Preview.
- Si la integración Neon ↔ Vercel crea las variables automáticamente, verificar que existan exactamente `DATABASE_URL` y `DATABASE_URL_UNPOOLED`. Si sólo crea `POSTGRES_URL`/`PG*`, crear las dos que la app espera.
- `POMODORO_ALLOWED_USER_ID` debe ser el mismo valor usado en la importación. Si se reutiliza el UUID histórico de Supabase, los datos importados conservan su dueño.

## 4. Orden recomendado de despliegue

1. Crear/verificar proyecto Neon y base.
2. Aplicar migraciones con la conexión directa.
3. Exportar la base anterior (si existe) e importar el historial.
4. Verificar conteos y totales.
5. Configurar variables de **Preview** apuntando a una base/rama Neon aislada.
6. Desplegar un Preview de la rama `migration/neon-postgresql`.
7. Probar login, lectura, alta, edición, borrado, importación y exportación en el Preview.
8. Configurar variables de **Production** apuntando a la base principal.
9. Integrar la rama en `main` (merge normal, sin force push). Vercel despliega producción.
10. Verificar el dominio existente y los logs.

No publicar en producción antes de que Neon esté migrado e importado.

## 5. Aislamiento de Preview

Opción A (recomendada): en Neon, crear una rama `preview` desde `main` (copy-on-write). Las variables de Preview usan el host pooled/directo de esa rama.

Opción B: crear una base `pomodoro_preview` en el mismo proyecto Neon y ejecutar allí `scripts/migrate.py` con su conexión directa.

Nunca usar la cadena de producción en Preview: una prueba de escritura contaminaría el historial real.

## 6. Build y archivos desplegados

`.vercelignore` excluye:

```text
backups/  docs/  tests/  scripts/  .git/  .venv/
*.csv  .env*  __pycache__/  *.dump  *.backup  *.bak  *.sql.gz  pgdata/
```

`server.py` sólo sirve una lista blanca:

```text
/  /index.html  /app.js  /sw.js  /styles.css  /manifest.json  /icon.svg  /Darkardo.jpg
```

Cualquier otra ruta devuelve 404, incluidos `/server.py`, `/.env`, `/backups/...`, `/migrations/...` y `/tests/...`.

## 7. Verificación posterior al deploy

```text
GET https://pomodoros-de-matias.vercel.app/api/health
```

Debe devolver:

```json
{"ok": true, "database_configured": true, "auth_configured": true}
```

Si `database_configured` es `false`, la variable `DATABASE_URL` no llegó al runtime.
Si `auth_configured` es `false`, falta alguna de `POMODORO_ACCESS_PASSWORD`, `POMODORO_SESSION_SECRET` o `POMODORO_ALLOWED_USER_ID`.

Luego:

1. Abrir la portada e iniciar sesión con la clave.
2. Verificar que el historial muestra 61 sesiones (o el total importado) y 113 h 45 min (o el total del informe).
3. Crear una sesión de prueba con un ID conocido.
4. Recargar y confirmar persistencia.
5. Editar y eliminar esa sesión de prueba.
6. Revisar Vercel → Deployments → Functions → Logs: sin errores `psycopg`, sin `503`, sin stack traces de base.

## 8. Rollback de configuración

- Vercel conserva los deployments anteriores: redeploy del commit `368c867` (main anterior) si hiciera falta.
- Quitar o desactivar las variables nuevas y restaurar las anteriores.
- No eliminar el proyecto Supabase ni el proyecto Neon durante la ventana de rollback.
- No hacer force push.

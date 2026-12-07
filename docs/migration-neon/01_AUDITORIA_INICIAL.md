# 01 — Auditoría inicial

Fecha de auditoría: 2026-12-07
Ruta absoluta del proyecto: `C:\Users\matih\OneDrive\Documents\Visual Studio\Pruebas Personales Randoms\Pomodoro`
Repositorio: https://github.com/MatiasH2804/Pomodoros-De-Matias
Aplicación publicada: https://pomodoros-de-matias.vercel.app/

## 1. Estado de Git al iniciar

| Dato | Valor |
| --- | --- |
| Rama inicial | `main` |
| HEAD inicial | `368c8679bb2bb76ced2c2efe33dd162910cefd8a` |
| Remote | `origin https://github.com/MatiasH2804/Pomodoros-De-Matias.git` |
| Cambios locales | Ninguno (`git status --porcelain` vacío) |
| Stash | Vacío |
| Punto de recuperación | `368c867` (main publicado) |
| Rama de trabajo creada | `migration/neon-postgresql` |

No se descartó ningún cambio del usuario. La rama de trabajo parte del HEAD de `main`.

## 2. Archivos rastreados e ignorados

Rastreados relevantes:

```text
.env.example
.gitignore
.python-version          (3.12)
api/
backups/                 (carpeta vacía en Git; el contenido real está ignorado)
migrations/001_pomodoro_sessions.sql
scripts/generate_seed_sql.py
tests/test_server.py
Darkardo.jpg
README.md
app.js
icon.svg
index.html
manifest.json
requirements.txt
server.py
styles.css
sw.js
vercel.json
```

Ignorados y **no versionados** (verificado con `git check-ignore`):

```text
backups/private/002_seed_sessions.sql
Control de horas de estudio (Copia 1) - Hoja 1.csv
.env / .env.* (excepto .env.example)
__pycache__/
```

No existe un archivo `.env` real en el directorio. No se detectaron cadenas de conexión reales, JWT, tokens ni contraseñas en archivos rastreados. El CSV histórico y el seed SQL privado nunca estuvieron en Git.

## 3. Estado real de la aplicación publicada

Consultas de solo lectura realizadas el 2026-12-07:

```text
GET https://pomodoros-de-matias.vercel.app/api/health
200 {"ok":true,"database_configured":false,"auth_configured":false}

GET https://pomodoros-de-matias.vercel.app/api/auth/session
200 {"authenticated":false}

GET https://pomodoros-de-matias.vercel.app/
200 (index.html, 10.026 bytes)
```

Conclusión: el despliegue actual está **cerrado y sin base configurada**. No está escribiendo datos en Supabase ni en Neon. Esto no permite afirmar que la base histórica de Supabase esté vacía: pueden existir datos de despliegues anteriores. La cobertura histórica real sólo se podrá confirmar exportando esa base antes del corte.

## 4. Arquitectura encontrada

- Frontend estático: `index.html`, `styles.css`, `app.js`. Sin frameworks ni build step.
- PWA: `manifest.json`, `sw.js`, `icon.svg`; caché sólo de recursos estáticos.
- Backend: `server.py`, FastAPI, una sola función Python en Vercel (`maxDuration: 30`).
- Driver: `psycopg` 3 (`psycopg[binary,pool]>=3.2,<4`), conexión directa a PostgreSQL mediante `DATABASE_URL`.
- Autenticación propia: clave (`POMODORO_ACCESS_PASSWORD`) + cookie firmada con HMAC (`POMODORO_SESSION_SECRET`), `HttpOnly`, `Secure` bajo HTTPS, `SameSite=Strict`, 30 días. Sin OTP.
- Propietario: UUID en `POMODORO_ALLOWED_USER_ID`, aplicado en cada consulta SQL.
- Persistencia: una tabla `public.pomodoro_sessions`.
- No había SDK de Supabase, `SUPABASE_URL`, `SUPABASE_ANON_KEY` ni llamadas a `rest/v1` en el código productivo del HEAD auditado. La dependencia activa de Supabase era **el esquema** (`auth.users`, `auth.uid()`, RLS) y la cadena de conexión al pooler de Supabase.

## 5. Clasificación de referencias a Supabase

| Referencia | Ubicación | Clasificación | Acción |
| --- | --- | --- | --- |
| `references auth.users(id)` | `migrations/001_pomodoro_sessions.sql` | Dependencia activa de esquema | Se conserva 001 como histórica; Neon usa 002 sin esa FK |
| Policies `auth.uid()` + RLS | `migrations/001...` | Dependencia activa de esquema | Excluida de Neon; el acceso es sólo backend |
| `create extension pgcrypto` | `migrations/001...` | Configuración heredada | No se usa en Neon (los UUID se generan en la app) |
| URL del pooler Supabase | `.env.example` | Configuración obsoleta | Reemplazada por URLs Neon ficticias |
| “UUID del usuario Auth” | `scripts/generate_seed_sql.py` | Supuesto del proveedor | Reemplazado por UUID interno de propietario |
| Texto de README | `README.md` | Documentación histórica | Reescrito para Neon |

## 6. Endpoints y contrato detectado

| Método | Ruta | Función | Autenticación |
| --- | --- | --- | --- |
| GET | `/api/auth/session` | Estado de la cookie | Pública (responde booleano) |
| POST | `/api/auth/login` | Validar clave y emitir cookie | Pública + Origin + rate limit |
| POST | `/api/auth/logout` | Borrar cookie | Origin |
| GET | `/api/health` | Estado de configuración | Pública, sin secretos |
| GET | `/api/sessions` | Listar sesiones del propietario | Cookie |
| POST | `/api/sessions` | Crear/upsert por `id_estudio` | Cookie + Origin |
| PUT | `/api/sessions/{id}` | Actualizar sesión propia | Cookie + Origin |
| DELETE | `/api/sessions/{id}` | Eliminar sesión propia | Cookie + Origin |
| GET | `/api/subjects` | Materias distintas | Cookie |
| GET | `/api/statistics` | Agregados por materia/día/semana/mes | Cookie |
| POST | `/api/import/csv` | Importar CSV (máx. 5 MB) | Cookie + Origin |
| GET | `/api/export/csv` | Exportar CSV | Cookie |
| GET | `/api/export/xlsx` | Exportar XLSX | Cookie |

El frontend usa `/api/auth/*`, `/api/sessions`, `/api/import/csv` y `/api/export/*`. `/api/subjects` y `/api/statistics` forman parte del contrato aunque la interfaz calcule sus propios agregados.

## 7. Matriz funcional (debe preservarse)

| Funcionalidad | Implementación | Estado tras la migración |
| --- | --- | --- |
| Login por clave sin OTP | `auth_login` + cookie HMAC | Conservado |
| Logout | borra cookie | Conservado |
| Crear sesión manual | formulario → POST | Conservado |
| Crear sesión al completar timer | `pendingCompletion` → POST idempotente | Conservado |
| Editar sesión | PUT por `id_estudio` | Conservado |
| Eliminar sesión | DELETE por `id_estudio` | Conservado |
| Buscar/filtrar/ordenar historial | cálculo local en `app.js` | Sin cambios |
| Importar CSV | `/api/import/csv` | Conservado y corregido |
| Exportar CSV | `/api/export/csv` | Conservado; encabezado reimportable |
| Exportar XLSX | `/api/export/xlsx` | Conservado |
| Estadísticas | cálculo local + endpoints | Conservado |
| Materias libres | columna `materia` + datalist | Conservado |
| Temporizador persistente | `localStorage` + marcas absolutas | Sin cambios |
| Reintento de ciclo offline | una sola operación pendiente con UUID estable | Sin cambios |
| PWA / service worker | caché de 5 recursos estáticos | Sin cambios |
| Fechas de estudio | columna `date`, sin conversión de zona horaria | Sin cambios |
| Historial | 61 registros locales validados | Importable de forma idempotente |

## 8. Hallazgos de seguridad y defectos corregidos

1. **Exposición de archivos internos (alto).** `app.mount("/", StaticFiles(directory=APP_DIR, html=True))` servía cualquier archivo del proyecto. En producción desde Git los archivos privados no se despliegan, pero un deploy manual o local podía exponer `.env`, `backups/`, migraciones y tests. Se reemplazó por una lista explícita de 7 archivos públicos.
2. **CSV exportado no reimportable (medio).** La exportación escribía `Tiempo (min)` y el importador exigía `Tiempo`. Se unificó el encabezado y se aceptan archivos antiguos como alias.
3. **TLS debilitado (medio).** `sslmode="require"` pasado como kwarg sobrescribía un `sslmode=verify-full` del proveedor. Ahora se conservan los parámetros de Neon y sólo se agrega `require` si falta.
4. **Esquema incompatible con Neon (alto).** `001` depende de `auth.users` y RLS. Se agregó `002_neon_baseline.sql`.
5. **Importación ineficiente (bajo).** Tres consultas por fila; ahora un upsert con `RETURNING (xmax = 0)`.
6. **Caché de respuestas API (bajo).** Se agregó `Cache-Control: no-store` y cabeceras `nosniff` / `Referrer-Policy`.
7. **Rate limit en memoria (residual).** En serverless cada instancia tiene su propio diccionario; no es un límite distribuido. Se documenta como riesgo residual, no se agrega infraestructura.

## 9. Pruebas de línea base

Antes de modificar código se ejecutó:

```powershell
python -m unittest discover -s tests -v
```

Resultado: **11 pruebas, 11 aprobadas, 0 fallidas** (sólo unitarias/mocks, sin PostgreSQL real).

## 10. Conclusión de la auditoría

- No había que reconstruir la aplicación: el backend ya usaba `psycopg` y SQL estándar.
- El trabajo real era desacoplar el esquema de Supabase, endurecer el servidor, preparar migraciones/importación idempotente y validar con PostgreSQL real.
- El frontend no necesitó cambios: `app.js`, `index.html` y `styles.css` no fueron modificados.
- La migración productiva no puede declararse completa: falta conectar Neon y Vercel, y falta confirmar/exportar la base anterior.

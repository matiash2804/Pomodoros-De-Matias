# 08 — Checklist de producción

Marcar cada punto con evidencia real. No avanzar si un paso falla. No publicar credenciales en el chat, Git ni capturas.

## Fase 0 — Preparación

- [ ] Confirmar acceso a GitHub, Vercel, Neon y (si existe) Supabase.
- [ ] Verificar que `main` sigue en `368c8679bb2bb76ced2c2efe33dd162910cefd8a` o registrar el SHA actual.
- [ ] Clonar el repositorio y cambiar a `migration/neon-postgresql`.
- [ ] Confirmar el commit de implementación `7cdc518` (o el HEAD de la rama, que sólo agrega documentación).
- [ ] Instalar dependencias: `pip install -r requirements.txt` (runtime) y, para pruebas, `-r requirements-dev.txt`.
- [ ] Confirmar que `app.js`, `index.html` y `styles.css` no cambiaron.

## Fase 1 — Neon

- [ ] Revisar la consola de Neon y confirmar que no existe un proyecto duplicado para Pomodoro.
- [ ] Crear el proyecto `POMODORO-MATIAS` (o reutilizar el existente), plan Free, PostgreSQL 17, región AWS `us-east-1`.
- [ ] Confirmar base `neondb`, rama de producción y rol propietario.
- [ ] Copiar en un gestor de secretos: cadena **pooled** y cadena **directa**.
- [ ] Crear una rama/snapshot `pre-import` antes de importar.
- [ ] (Recomendado) Crear el rol de runtime. Ejecutar ahora la creación y los permisos de conexión/esquema:

```sql
CREATE ROLE pomodoro_app LOGIN PASSWORD '<GENERAR_Y_GUARDAR>';
GRANT CONNECT ON DATABASE neondb TO pomodoro_app;
GRANT USAGE ON SCHEMA public TO pomodoro_app;
```

  El `GRANT` sobre `public.pomodoro_sessions` se ejecuta **después de la Fase 2**, cuando la tabla ya existe (ver más abajo).

  El rol de runtime no debe poder hacer DDL. Migraciones/importación usan el rol propietario con la conexión directa.

## Fase 2 — Esquema

- [ ] Configurar `DATABASE_URL_UNPOOLED` con la cadena directa (nunca en Git).
- [ ] Ejecutar:

```powershell
python scripts/migrate.py --dry-run
python scripts/migrate.py
python scripts/migrate.py --verify-only
```

- [ ] Confirmar `applied 002_neon_baseline.sql`, 9 columnas y 3 índices.
- [ ] Ejecutar de nuevo `python scripts/migrate.py` y confirmar `skipped` (idempotencia).
- [ ] (Si se creó `pomodoro_app`) otorgar DML sobre la tabla ya creada y usar su cadena pooled como `DATABASE_URL` de runtime:

```sql
GRANT SELECT, INSERT, UPDATE, DELETE ON public.pomodoro_sessions TO pomodoro_app;
```

## Fase 3 — Datos históricos

- [ ] Determinar si la base Supabase anterior todavía contiene datos.
- [ ] Si contiene datos: exportar en modo solo lectura:

```powershell
$env:SOURCE_DATABASE_URL = "<cadena de solo lectura de la base anterior>"
python scripts/export_sessions.py
```

  Guardar el CSV en `backups/private/`. No publicarlo.
- [ ] Si no hay acceso o está vacía: registrar la limitación y usar las fuentes locales.
- [ ] Verificar que existan el CSV original y/o el seed privado; si no están en el clon, pedirlos al usuario por un canal privado (nunca por GitHub).
- [ ] Ejecutar auditoría:

```powershell
python scripts/audit_history.py --source-csv backups/private/production_export_....csv
```

- [ ] Confirmar hashes y conteos:
  - CSV local: `d51c9ea79f51e472046847af0e2dcd33d13e6fa646f4087c75838a81843ae32f` (61 registros).
  - Seed local: `cc034fb1663b6db60418f5366b4d8a8df141ce746aa916b7e5829e6e3f4913a0` (61 registros).
- [ ] Configurar `POMODORO_ALLOWED_USER_ID` (UUID histórico o nuevo, una sola vez).
- [ ] Importación en seco:

```powershell
python scripts/import_history.py --source-csv backups/private/production_export_....csv
```

- [ ] Importación real:

```powershell
python scripts/import_history.py --source-csv backups/private/production_export_....csv --apply
```

  Si no hay exportación de producción, omitir `--source-csv` y registrar que la recuperación es local.
- [ ] Repetir `--apply` y confirmar `Insertados: 0` (idempotencia).
- [ ] Verificar:

```powershell
python scripts/verify_data.py --expected-report backups/private/import_report_....json
```

- [ ] Confirmar `VERIFICACIÓN OK`, un solo propietario y 0 totales inconsistentes.
- [ ] Si sólo se usaron fuentes locales, confirmar 61 sesiones / 6.825 minutos / 250 ciclos / 2 materias / 2025-11-17 a 2026-02-22.

## Fase 4 — Preview aislado

- [ ] Crear rama/base Neon para Preview y aplicar allí la migración.
- [ ] En Vercel, configurar variables **sólo para Preview** apuntando a la base de Preview.
- [ ] Desplegar un Preview de `migration/neon-postgresql`.
- [ ] Verificar en el Preview: `/api/health` con `database_configured: true` y `auth_configured: true`.
- [ ] Login, historial, alta, edición, borrado, importación y exportación.
- [ ] Confirmar que las escrituras del Preview no aparecen en la base principal.

## Fase 5 — Producción

- [ ] Configurar variables de **Production** (pooled, owner, password, secret) apuntando a la base principal.
- [ ] Integrar la rama en `main` con merge normal (sin force push).
- [ ] Confirmar que Vercel despliega el proyecto existente y conserva el dominio.
- [ ] `GET /api/health` en el dominio real: ambos flags `true`.
- [ ] Iniciar sesión con la clave real.
- [ ] Verificar historial y totales contra el informe de importación.
- [ ] Crear una sesión de prueba con ID explícito, recargar, editarla y eliminarla.
- [ ] Confirmar que no hay duplicados.
- [ ] Revisar logs de Vercel sin errores `psycopg`, 500 ni 503.
- [ ] Confirmar que `/server.py`, `/.env`, `/backups/...`, `/migrations/...` devuelven 404.
- [ ] Descargar un backup lógico de Neon (`pg_dump`) y guardarlo en privado.

## Fase 6 — Cierre

- [ ] Documentar commit desplegado, fecha, totales finales y hash del backup.
- [ ] Mantener Supabase intacto al menos una semana.
- [ ] No eliminar el proyecto Neon ni la rama `pre-import` hasta validar.
- [ ] Actualizar el informe con evidencia real (sin datos personales ni credenciales).

## Criterios de detención

Detener y no publicar si:

- `migrate` falla o el esquema no coincide;
- la importación no es idempotente;
- los conteos/totales no coinciden;
- no hay `POMODORO_ALLOWED_USER_ID` estable;
- el Preview escribe en la base equivocada;
- faltan variables en Production;
- aparece cualquier error de base en los logs.

# 10 — Informe final

Fecha: 2026-12-07
Estado: **ESTADO A — IMPLEMENTACIÓN LOCAL VALIDADA, LISTA PARA CONFIGURACIÓN PRODUCTIVA**
No es ESTADO C: Neon no está conectado a Vercel y la aplicación publicada todavía no fue verificada contra Neon.

## A. Resumen ejecutivo

Se auditó la aplicación real y se completó el desacoplamiento de Supabase:

- El backend ya usaba psycopg y SQL estándar; se corrigió la política de conexión TLS, se agregó manejo de errores de base, se endureció el servidor y se eliminó la exposición de archivos internos.
- Se creó un esquema canónico para Neon (`002_neon_baseline.sql`) sin `auth.users`, sin RLS y sin extensiones de Supabase.
- Se conservó `001_pomodoro_sessions.sql` como migración histórica, marcada explícitamente como no ejecutable en Neon.
- Se implementaron runner de migraciones con checksums, auditoría de fuentes, exportación de solo lectura, importación idempotente y verificación de integridad.
- Se validó todo con PostgreSQL 16.2 real en una instancia temporal: 49 pruebas aprobadas y una importación real de 61 sesiones / 6.825 minutos, repetida sin duplicados.
- El frontend no se modificó: `app.js`, `index.html` y `styles.css` permanecen intactos.

La aplicación publicada responde hoy `database_configured: false` y `auth_configured: false`. Falta la configuración productiva de Neon y Vercel, y confirmar/exportar la base Supabase anterior. Eso queda detallado para ChatGPT Work.

## B. Arquitectura resultante

```text
Navegador PWA
   │ HTTPS + cookie HttpOnly/Secure/SameSite=Strict
   ▼
Vercel (proyecto existente, dominio sin cambios)
   │ FastAPI server.py
   │ psycopg 3, TLS, SQL parametrizado
   ▼
Neon PostgreSQL (proyecto POMODORO-MATIAS)
   ▲
   │ conexión directa
Scripts locales: migrate / audit / import / export / verify
```

- Runtime: `DATABASE_URL` pooled.
- Administración: `DATABASE_URL_UNPOOLED` directa.
- Sin ORM, sin Data API pública, sin RLS de Supabase.
- GitHub sigue siendo la fuente; Vercel conserva el hosting y el dominio.

## C. Archivos modificados

| Ruta absoluta | Cambio técnico |
| --- | --- |
| `C:\Users\matih\OneDrive\Documents\Visual Studio\Pruebas Personales Randoms\Pomodoro\server.py` | Normalización de conninfo conservando `sslmode`/`channel_binding`; `prepare_threshold=None` para pooler; TLS por defecto sólo en hosts remotos; manejo global de errores psycopg sin filtrar detalles; cabeceras `no-store`/`nosniff`; lista blanca de archivos estáticos en lugar de `StaticFiles` global; importación CSV en un round-trip con `RETURNING (xmax = 0)`; exportación CSV con encabezado `Tiempo` reimportable; alias para encabezados antiguos; validación de longitud del ID en rutas. |
| `...\migrations\001_pomodoro_sessions.sql` | Sólo se agregó un encabezado de advertencia: es legacy de Supabase y no debe ejecutarse en Neon. El SQL original no se alteró. |
| `...\.env.example` | Reemplazado el ejemplo de pooler Supabase por URLs ficticias de Neon pooled/directa; agregadas `SOURCE_DATABASE_URL` y `TEST_DATABASE_URL`; documentado el UUID interno. |
| `...\.gitignore` | Agregadas reglas para dumps, backups, `pgdata/`, claves, CSV exportados y copias del CSV fuente. |
| `...\README.md` | Reescrito para Neon, variables, migraciones, historial, pruebas, seguridad y estado real de la migración. |
| `...\scripts\generate_seed_sql.py` | Lenguaje Neon; marcador de propietario genérico; salida determinista con LF; validación de 61 filas conservada. |
| `...\tests\test_server.py` | Nuevas pruebas de DSN/TLS, archivos privados no servidos, cabeceras, 503 sin base. |

## D. Archivos creados

| Ruta absoluta | Finalidad |
| --- | --- |
| `...\migrations\002_neon_baseline.sql` | Esquema canónico Neon con validaciones estructurales y transacción. |
| `...\migrations\neon.txt` | Manifiesto ordenado; excluye 001. |
| `...\scripts\migrate.py` | Runner transaccional, checksums, `schema_migrations`, verificación. |
| `...\scripts\history.py` | Parsing CSV/seed, validación, reconciliación por ID, hashes. |
| `...\scripts\audit_history.py` | Auditoría de fuentes sin escribir en base. |
| `...\scripts\import_history.py` | Importación idempotente con reporte privado y rollback ante discrepancia. |
| `...\scripts\export_sessions.py` | Exportación read-only de la base anterior a CSV privado. |
| `...\scripts\verify_data.py` | Verificación de esquema, totales, propietario y comparación con reporte. |
| `...\scripts\__init__.py` | Paquete importable para scripts y tests. |
| `...\requirements-dev.txt` | `pgserver` sólo para pruebas PostgreSQL reales; no lo instala Vercel. |
| `...\.vercelignore` | Excluye backups, docs, tests, scripts, CSV y `.env` del deploy. |
| `...\.gitattributes` | Normaliza texto a LF para que los SHA-256 sean reproducibles. |
| `...\tests\test_database.py` | 10 pruebas de integración con PostgreSQL real temporal. |
| `...\tests\test_history.py` | 12 pruebas de parsing/reconciliación/auditoría. |
| `...\tests\test_migrations.py` | 8 pruebas de manifiesto/checksums/transacciones. |
| `...\docs\migration-neon\01..10` | Paquete de transferencia y prompt para Work. |

## E. Dependencias

Eliminadas del camino activo:

- Dependencia de esquema de Supabase (`auth.users`, `auth.uid()`, RLS, `pgcrypto`) para Neon.
- Supuestos de configuración de Supabase en `.env.example`, README y generador de seed.
- No se eliminó ninguna dependencia Python de runtime: `psycopg[binary,pool]`, FastAPI, openpyxl, python-multipart y python-dotenv siguen siendo necesarias.

Agregadas:

- `requirements-dev.txt` con `pgserver>=0.1.4`, sólo desarrollo. Justificación: ejecutar pruebas reales contra PostgreSQL sin instalar un servicio invasivo ni usar una base productiva.
- Ninguna dependencia nueva de producción.

## F. Recuperación histórica

| Fuente | SHA-256 | Registros | Fechas | Minutos |
| --- | --- | --- | --- | --- |
| CSV original | `d51c9ea79f51e472046847af0e2dcd33d13e6fa646f4087c75838a81843ae32f` | 61 | 2025-11-17 → 2026-02-22 | 6.825 |
| Seed SQL privado | `cc034fb1663b6db60418f5366b4d8a8df141ce746aa916b7e5829e6e3f4913a0` | 61 | 2025-11-17 → 2026-02-22 | 6.825 |
| Exportación producción | No disponible | Desconocida | — | — |

- 61 IDs únicos, 0 duplicados.
- 250 ciclos, 2 materias, 113 h 45 min.
- CSV y seed coinciden en el 100 % de IDs y valores; 0 conflictos.
- Importación real: 61 insertados; segunda ejecución 0 insertados / 61 actualizados.
- Verificación: 61 sesiones, 6.825 minutos, 250 ciclos, 2 materias, 1 propietario, 0 totales inconsistentes.

Limitación: no se pudo confirmar la cobertura de la base Supabase anterior. El deploy actual no tiene base configurada, pero pueden existir datos de despliegues previos. Work debe exportarla si todavía existe; si no, la recuperación local de 61 registros es la mejor disponible y así debe registrarse.

## G. Pruebas

Comando:

```powershell
python -m unittest discover -s tests -v
```

Resultado final: **49 pruebas, 49 aprobadas, 0 fallidas, 0 omitidas**.

- 38 unitarias/con mocks.
- 11 de integración con PostgreSQL 16.2 real (pgserver 0.1.4, base temporal).
- Prueba manual del pipeline CLI: migración dry-run/aplicar/verificar, importación dry-run/aplicar dos veces, verificación final.
- No se presentan mocks como pruebas contra Neon. Neon alojado y Vercel productivo no fueron probados.

## H. Seguridad

Riesgos detectados y mitigados:

1. `StaticFiles` global exponía archivos internos → lista blanca.
2. `sslmode=require` sobrescribía parámetros del proveedor → preservación de TLS.
3. Esquema con RLS/auth de Supabase → esquema Neon backend-only.
4. CSV exportado no reimportable → encabezado y alias corregidos.
5. Respuestas API cacheables → `no-store`.
6. Importación con múltiples consultas por fila → upsert atómico.

Controles conservados/agregados:

- Consultas parametrizadas.
- Cookie HttpOnly/Secure/SameSite=Strict.
- Validación de Origin en mutaciones.
- Rate limit de login (en memoria, por instancia).
- Sin credenciales en frontend, Git ni logs.
- `backups/`, CSV y seed fuera de Git y del deploy.
- Rol de runtime recomendado con privilegios mínimos (DML only).

Riesgos residuales:

- Rate limit no distribuido entre instancias serverless.
- La base Supabase anterior sigue existiendo y debe protegerse/rotarse si alguna credencial se expuso históricamente.
- La cobertura histórica de producción no está confirmada.

## I. Estado Git

| Dato | Valor |
| --- | --- |
| Rama | `migration/neon-postgresql` |
| Base | `main` en `368c8679bb2bb76ced2c2efe33dd162910cefd8a` |
| Commit de implementación | `7cdc518` |
| Commits temáticos | `209d119`, `7752309`, `3fae647`, `f5af10b`, `7cdc518` |
| Commits de pruebas/documentación | `d3ff2bc`, `bd7550b` |
| Push de implementación | OK a `origin/migration/neon-postgresql` |
| Commit documental | HEAD de la rama posterior a `7cdc518` (sólo docs/README/.vercelignore/tests) |
| `main` | Sin cambios; no se integró |
| Force push | No realizado |

El push de la rama fue exitoso. GitHub redirige el remoto a la variante en minúsculas del repositorio; no afecta el contenido.

## J. Operaciones pendientes (ChatGPT Work)

1. Verificar/crear el proyecto Neon `POMODORO-MATIAS` (Free, us-east-1, `neondb`).
2. Guardar cadenas pooled/directa y crear rama `pre-import`.
3. Crear el rol de runtime y, después de aplicar el esquema, otorgarle DML mínimo (recomendado).
4. Aplicar `scripts/migrate.py`, verificar esquema e idempotencia.
5. Exportar la base Supabase anterior si existe (`scripts/export_sessions.py`, read-only).
6. Auditar e importar el historial con `scripts/import_history.py --apply`, repetir y verificar.
7. Configurar Preview aislado en Vercel y probar.
8. Configurar Production, integrar la rama en `main` y desplegar.
9. Verificar `/api/health`, login, historial, escritura/lectura/borrado controlado y logs.
10. Descargar backup de Neon y documentar evidencia.

## K. Prompt para ChatGPT Work

Ruta absoluta:

`C:\Users\matih\OneDrive\Documents\Visual Studio\Pruebas Personales Randoms\Pomodoro\docs\migration-neon\09_PROMPT_CHATGPT_WORK.txt`

También está versionado en la rama `migration/neon-postgresql` del repositorio. Su contenido completo se reproduce en la respuesta final de esta entrega.

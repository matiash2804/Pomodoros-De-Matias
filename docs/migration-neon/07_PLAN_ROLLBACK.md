# 07 — Plan de rollback

## 1. Principios

- Supabase **no se elimina** ni se modifica durante la migración. Sigue siendo la copia de seguridad de origen.
- No se ejecuta `DROP TABLE`, `TRUNCATE`, `DELETE` masivo ni `DROP DATABASE` sobre producción.
- No se hace `force push`.
- El rollback debe poder completarse sin volver a programar la aplicación: la versión anterior (`368c867`) sigue en `main` y en el historial de Vercel.

## 2. Puntos de restauración

| Recurso | Punto de restauración |
| --- | --- |
| Git | `main` en `368c8679bb2bb76ced2c2efe33dd162910cefd8a` |
| Vercel | Deployment anterior de `main` (redeploy desde el dashboard) |
| Supabase | Proyecto original intacto; no se toca |
| Neon | Rama `main` + rama/snapshot `pre-import` creada antes de importar |
| Datos | Exportación CSV privada + dump de Neon previo a la importación |
| Documentación | Este paquete en `docs/migration-neon/` |

Antes de importar, crear una rama Neon de respaldo:

```text
Neon Console → Project → Branches → Create branch → nombre: pre-import
```

o un dump lógico (requiere `pg_dump` instalado):

```powershell
$env:DATABASE_URL_UNPOOLED = "<cadena directa de Neon>"
pg_dump $env:DATABASE_URL_UNPOOLED --format=custom --file="backups/private/neon_pre_import.dump"
```

El dump contiene datos personales: queda en `backups/private/` (ignorado por Git). No publicarlo.

## 3. Escenarios y acciones

### A. La migración SQL falla

- La transacción hace rollback; la base queda como estaba.
- Corregir en una migración nueva (`003_...sql`), no editando una aplicada.
- Si la tabla quedó a medias por una ejecución manual fuera del runner: restaurar la rama Neon `pre-import` o recrear la base y volver a aplicar 002.

### B. La importación deja datos incorrectos

1. Detener escrituras: desactivar el deploy nuevo o quitar las variables de producción.
2. Restaurar la rama Neon `pre-import` (o `pg_restore` del dump a una base nueva).
3. Corregir las fuentes y reimportar con `scripts/import_history.py --apply` (idempotente).
4. Verificar con `scripts/verify_data.py`.

No borrar filas “sobrantes” en masa: la importación por PK y el restore son las vías seguras.

### C. Vercel falla después del deploy

1. Vercel → Deployments → elegir el deployment anterior de `main` (`368c867`) → **Redeploy**.
2. Quitar/desactivar `DATABASE_URL`, `DATABASE_URL_UNPOOLED` y las variables nuevas de Production si es necesario.
3. Confirmar `GET /api/health` y que el sitio responde.
4. Conservar Neon y Supabase sin cambios para diagnóstico.

### D. El dominio o el login fallan

- Verificar variables de Production y logs de la función.
- Si el problema es de configuración, corregir variables y redeployar; no hace falta tocar datos.
- Si el problema es del código, redeploy del commit anterior.

### E. Hay que abandonar Neon definitivamente

- Redeploy de `368c867` y restaurar las variables de Supabase anteriores.
- **No** eliminar el proyecto Neon ni Supabase sin autorización expresa; primero exportar cualquier dato nuevo creado en Neon.
- Documentar el incidente.

## 4. Rollback de Git

Opción recomendada (historial lineal, sin force push):

```powershell
git checkout main
git revert --no-edit <merge_commit>
git push origin main
```

o, si el merge aún no ocurrió, simplemente no integrar `migration/neon-postgresql` y seguir usando `main`.

Nunca `git push --force` ni `git reset --hard` sobre ramas publicadas.

## 5. Verificación posterior al rollback

- `GET /api/health` responde 200.
- La portada carga y el login funciona con la configuración anterior.
- El historial visible coincide con la copia de seguridad.
- No hay errores nuevos en los logs de Vercel.
- Los datos de Supabase siguen intactos.
- Se registra qué se revirtió, cuándo y por qué.

## 6. Ventana de convivencia

Mantener Supabase y Neon disponibles durante al menos una semana después del corte. No borrar nada hasta verificar:

- historial completo;
- altas nuevas en Neon;
- exportaciones;
- logs sin errores;
- backup de Neon descargado.

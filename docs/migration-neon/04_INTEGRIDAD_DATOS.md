# 04 — Integridad de los datos históricos

## 1. Fuentes auditadas

| Fuente | Ruta absoluta | SHA-256 | Registros |
| --- | --- | --- | --- |
| CSV original | `C:\Users\matih\OneDrive\Documents\Visual Studio\Pruebas Personales Randoms\Pomodoro\Control de horas de estudio (Copia 1) - Hoja 1.csv` | `d51c9ea79f51e472046847af0e2dcd33d13e6fa646f4087c75838a81843ae32f` | 61 |
| Seed SQL privado | `C:\Users\matih\OneDrive\Documents\Visual Studio\Pruebas Personales Randoms\Pomodoro\backups\private\002_seed_sessions.sql` | `cc034fb1663b6db60418f5366b4d8a8df141ce746aa916b7e5829e6e3f4913a0` | 61 |
| Exportación de producción | No disponible al momento de la auditoría | — | Desconocida |

Ambas fuentes locales están ignoradas por Git y no se publicaron.

## 2. Contenido verificado

| Métrica | Valor |
| --- | --- |
| Registros | 61 |
| IDs únicos | 61 |
| Duplicados dentro de cada fuente | 0 |
| Fecha mínima | 2025-11-17 |
| Fecha máxima | 2026-02-22 |
| Minutos totales | 6.825 |
| Horas | 113 h 45 min |
| Ciclos (`cantidad`) | 250 |
| Materias distintas | 2 |
| Duraciones usadas (min) | 20, 25, 28, 30, 35, 40 |
| Distribución mensual | 2025-11: 9 · 2025-12: 20 · 2026-01: 15 · 2026-02: 17 |
| CSV vs seed: solo en CSV | 0 |
| CSV vs seed: solo en seed | 0 |
| CSV vs seed: valores distintos | 0 |
| Conflictos de ID entre CSV y seed | 0 |
| Colisiones de contenido (mismo contenido, otro ID) | 0 |

El seed fue regenerado con `scripts/generate_seed_sql.py`; el contenido de las 61 filas es idéntico al CSV y el script falla si el total no coincide con `cantidad × tiempo`.

## 3. Estrategia de reconciliación

Orden de autoridad:

1. **Exportación de producción** (`--source-csv`): si existe, es la fuente principal.
2. **CSV original local**: base de respaldo y suplemento.
3. **Seed SQL**: copia derivada, usada como control cruzado.

Reglas:

- La clave es `id_estudio`, que se conserva desde el origen.
- Un ID que sólo existe en una fuente secundaria **se conserva** (puede ser historial que la exportación no cubre).
- Un ID repetido con valores distintos conserva la fuente de mayor prioridad y se reporta.
- Contenido idéntico con IDs distintos se reporta como “colisión de contenido” y **no se fusiona**: dos Pomodoros iguales el mismo día son un caso legítimo.
- Un ID repetido dentro de la misma fuente es un error fatal y aborta la importación.
- Registros inválidos (fecha, rango, total inconsistente) abortan la importación completa; no se importa “lo que se pueda”.

## 4. Importación real validada

Entorno: PostgreSQL 16.2 temporal (pgserver 0.1.4), base nueva, usuario de prueba con UUID aleatorio, migración 002 aplicada.

| Ejecución | Insertados | Actualizados | Conflictos |
| --- | --- | --- | --- |
| Primera (`--apply`) | 61 | 0 | 0 |
| Segunda (`--apply`) | 0 | 61 | 0 |

Verificación posterior:

```text
Sesiones: 61 | minutos: 6825 (113 h 45 min)
Fechas: 2025-11-17 -> 2026-02-22 | ciclos: 250 | materias: 2
Propietarios distintos en la tabla: 1
Filas con total inconsistente: 0
Comparación con el informe: OK
VERIFICACIÓN OK
```

Esto demuestra idempotencia y que la reejecución no duplica sesiones. **No** demuestra cobertura de la base productiva, que no fue accesible.

## 5. Cobertura de producción: limitación explícita

El despliegue publicado responde `database_configured: false` y `auth_configured: false`; hoy no escribe en ninguna base. Sin embargo, hubo despliegues anteriores con Supabase y no se dispone de sus credenciales en este entorno. Por lo tanto:

- **No se puede afirmar** que los 61 registros locales sean el historial completo.
- Antes del corte, Work (o el usuario) debe exportar la base anterior si todavía contiene datos.
- Si esa base está vacía o inaccesible, la importación local de 61 registros es la mejor recuperación disponible y debe registrarse como tal.

La exportación se hace con `scripts/export_sessions.py`, que abre la conexión en modo **read-only** y sólo ejecuta un `SELECT`.

## 6. Propietario de los datos

`POMODORO_ALLOWED_USER_ID` define el `user_id` de todas las filas importadas. Debe ser:

- el UUID histórico usado en Supabase, si se conoce; o
- un UUID nuevo generado una sola vez y conservado.

Cambiarlo después de importar deja las filas existentes fuera de las consultas del propietario. No se debe rotar sin una migración de datos explícita.

## 7. Consultas de comprobación

Reemplazar `<OWNER_UUID>` por el UUID configurado (no pegar en documentación pública):

```sql
-- Totales esperados para la recuperación local
SELECT count(*)            AS sesiones,
       sum(total_minutos)  AS minutos,
       sum(cantidad)       AS ciclos,
       count(DISTINCT materia) AS materias,
       min(fecha)          AS primera,
       max(fecha)          AS ultima
FROM public.pomodoro_sessions
WHERE user_id = '<OWNER_UUID>';

-- Integridad del total generado
SELECT count(*) FROM public.pomodoro_sessions
WHERE total_minutos <> cantidad * tiempo;

-- Un solo propietario
SELECT count(DISTINCT user_id) FROM public.pomodoro_sessions;

-- Duplicados (la PK lo impide, pero se verifica)
SELECT id_estudio, count(*) FROM public.pomodoro_sessions
GROUP BY id_estudio HAVING count(*) > 1;

-- Migraciones aplicadas
SELECT version, checksum, applied_at FROM public.schema_migrations;
```

Esperado con sólo las fuentes locales: `61 | 6825 | 250 | 2 | 2025-11-17 | 2026-02-22`, luego `0`, `1`, sin filas y una migración.

Si se importa una exportación de producción, los valores esperados son los del informe `import_report_*.json`; `scripts/verify_data.py --expected-report ...` hace la comparación exacta.

## 8. Fechas y zona horaria

- `fecha` es `date` puro; no se convierte entre UTC y `America/Argentina/Cordoba`.
- El frontend genera la fecha local con `localDateString()` y la envía como `YYYY-MM-DD`.
- `created_at`/`updated_at` son `timestamptz` y no participan de las estadísticas por día.
- Las estadísticas agrupan por `fecha`, por lo que no hay desplazamiento de día.
- La importación conserva la fecha original carácter por carácter; no reinterpreta datos antiguos.

"""Import the validated Pomodoro history into Neon, idempotently.

Default behaviour is a dry run. Nothing is written unless ``--apply`` is used.

Sources (by authority):
  1. ``--source-csv``  - production export from the current app/DB (optional but
     strongly recommended for the cutover).
  2. the original local CSV (``Control de horas...csv``).
  3. the generated SQL seed (``backups/private/002_seed_sessions.sql``).

Rows are merged by ``id_estudio``. A row that only exists in a secondary source
is preserved; a conflicting row with the same ID keeps the value from the most
authoritative source and is reported. Identical content under different IDs is
reported, never merged.

After writing, the script compares count / total minutes / cycles / subjects /
date range inside the same transaction and rolls back on any mismatch.
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.history import (  # noqa: E402
    HistoryError,
    ParseResult,
    Record,
    read_csv,
    read_seed_sql,
    reconcile,
    summarize,
)

LOCAL_CSV = ROOT / "Control de horas de estudio (Copia 1) - Hoja 1.csv"
LOCAL_SEED = ROOT / "backups" / "private" / "002_seed_sessions.sql"
REPORT_DIR = ROOT / "backups" / "private"

UPSERT = """
INSERT INTO public.pomodoro_sessions (id_estudio, user_id, fecha, materia, cantidad, tiempo)
VALUES (%s, %s, %s, %s, %s, %s)
ON CONFLICT (id_estudio) DO UPDATE SET
    fecha = EXCLUDED.fecha,
    materia = EXCLUDED.materia,
    cantidad = EXCLUDED.cantidad,
    tiempo = EXCLUDED.tiempo,
    updated_at = now()
WHERE public.pomodoro_sessions.user_id = EXCLUDED.user_id
RETURNING (xmax = 0) AS inserted
"""


class ImportFailure(RuntimeError):
    pass


def _resolve_owner(value: str | None) -> str:
    raw = (value or os.getenv("POMODORO_ALLOWED_USER_ID", "")).strip()
    if not raw:
        raise ImportFailure("Falta el UUID del propietario: usá --owner o POMODORO_ALLOWED_USER_ID.")
    try:
        return str(uuid.UUID(raw))
    except ValueError as exc:
        raise ImportFailure("El UUID del propietario no es válido.") from exc


def _resolve_conninfo(dsn_env: str) -> str:
    dsn = os.getenv(dsn_env, "").strip()
    if dsn:
        return dsn
    if dsn_env == "DATABASE_URL_UNPOOLED" and os.getenv("DATABASE_URL", "").strip():
        print("AVISO: DATABASE_URL_UNPOOLED no está definida; se usa DATABASE_URL.", file=sys.stderr)
        return os.environ["DATABASE_URL"].strip()
    raise ImportFailure(f"Falta {dsn_env} (usá la conexión directa de Neon para importar).")


def load_sources(source_csv: Path | None, only_local: bool) -> tuple[list[tuple[str, list[Record]]], dict[str, Any]]:
    parsed: list[ParseResult] = []
    export: ParseResult | None = None
    if source_csv and not only_local:
        export = read_csv(source_csv, "production_export")
        parsed.append(export)
    if LOCAL_CSV.is_file():
        parsed.append(read_csv(LOCAL_CSV, "local_csv"))
    if LOCAL_SEED.is_file():
        parsed.append(read_seed_sql(LOCAL_SEED, "local_seed"))
    if not parsed:
        raise ImportFailure("No se encontró ninguna fuente histórica local.")

    rejected = [{"source": item.source, "count": len(item.rejected)} for item in parsed if item.rejected]
    if rejected:
        raise ImportFailure(
            "Hay registros inválidos en las fuentes; no se importa nada. Detalle: "
            + json.dumps(rejected, ensure_ascii=False)
        )
    if export is not None and export.records:
        owners = {record.user_id for record in export.records if record.user_id}
        if len(owners) > 1:
            raise ImportFailure("La exportación contiene más de un user_id; revisá la fuente.")

    sources = [(item.source, item.records) for item in parsed]
    if export is not None:
        # Export first = authoritative. Local sources are supplements.
        ordered = sources
    else:
        # Without a production export, the raw CSV is the base and the seed is
        # a derived copy used only as a cross-check.
        sources.sort(key=lambda pair: 0 if pair[0] == "local_csv" else 1)
        ordered = sources
    metadata = {
        "sources": [
            {
                "label": item.source,
                "path": item.path,
                "sha256": item.sha256,
                "count": len(item.records),
                **summarize(item.records),
                "rejected": len(item.rejected),
            }
            for item in parsed
        ],
        "export_user_ids": sorted({record.user_id for record in export.records if record.user_id})
        if export is not None else [],
    }
    return ordered, metadata


def _database_stats(connection: psycopg.Connection, owner: str) -> dict[str, Any]:
    row = connection.execute(
        """SELECT count(*), coalesce(sum(total_minutos), 0), coalesce(sum(cantidad), 0),
                  count(DISTINCT materia), min(fecha), max(fecha)
             FROM public.pomodoro_sessions WHERE user_id = %s""",
        (owner,),
    ).fetchone()
    total = int(row[1])
    return {
        "count": int(row[0]),
        "total_minutos": total,
        "hours": total // 60,
        "remainder_minutes": total % 60,
        "cycles": int(row[2]),
        "subjects": int(row[3]),
        "first_date": row[4].isoformat() if row[4] else None,
        "last_date": row[5].isoformat() if row[5] else None,
    }


def expected_stats(records: list[Record]) -> dict[str, Any]:
    return summarize(records)


def run_import(conninfo: str, owner: str, records: list[Record], *, dry_run: bool) -> dict[str, Any]:
    expected = expected_stats(records)
    with psycopg.connect(conninfo, prepare_threshold=None) as connection:
        with connection.transaction():
            try:
                foreign = connection.execute(
                    "SELECT count(*) FROM public.pomodoro_sessions WHERE user_id <> %s",
                    (owner,),
                ).fetchone()[0]
            except psycopg.errors.UndefinedTable as exc:
                raise ImportFailure(
                    "No existe public.pomodoro_sessions. Ejecutá scripts/migrate.py primero."
                ) from exc
            if foreign:
                raise ImportFailure(
                    f"La base ya contiene {foreign} sesiones de otro user_id. "
                    "Por seguridad no se mezclan propietarios: verificá que sea el proyecto Neon correcto."
                )

            existing = {
                row[0] for row in connection.execute(
                    "SELECT id_estudio FROM public.pomodoro_sessions WHERE user_id = %s",
                    (owner,),
                ).fetchall()
            }
            to_insert = sum(1 for record in records if record.id_estudio not in existing)
            to_update = len(records) - to_insert

            if dry_run:
                return {
                    "dry_run": True,
                    "inserted": to_insert,
                    "updated": to_update,
                    "conflicts": 0,
                    "expected": expected,
                    "before": _database_stats(connection, owner),
                }

            inserted = updated = conflicts = 0
            for record in records:
                row = connection.execute(
                    UPSERT,
                    (record.id_estudio, owner, record.fecha, record.materia,
                     record.cantidad, record.tiempo),
                ).fetchone()
                if row is None:
                    conflicts += 1
                elif row[0]:
                    inserted += 1
                else:
                    updated += 1

            actual = _database_stats(connection, owner)
            comparison = {key: {"expected": expected[key], "actual": actual[key]}
                          for key in expected if expected[key] != actual[key]}
            if comparison or conflicts:
                raise ImportFailure(
                    "La verificación posterior no coincide; se revierte la transacción. "
                    + json.dumps({"differences": comparison, "conflicts": conflicts}, ensure_ascii=False)
                )
            return {
                "dry_run": False,
                "inserted": inserted,
                "updated": updated,
                "conflicts": conflicts,
                "expected": expected,
                "actual": actual,
                "before": None,
            }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-csv", type=Path,
                        help="exportación de producción (CSV) de la base actual")
    parser.add_argument("--only-local", action="store_true",
                        help="ignorar --source-csv y usar solo las fuentes locales")
    parser.add_argument("--require-export", action="store_true",
                        help="abortar si no se proporcionó una exportación de producción")
    parser.add_argument("--owner", help="UUID del propietario (por defecto POMODORO_ALLOWED_USER_ID)")
    parser.add_argument("--dsn-env", default="DATABASE_URL_UNPOOLED",
                        help="variable con la conexión directa de Neon")
    parser.add_argument("--apply", action="store_true", help="escribir en la base (por defecto dry-run)")
    parser.add_argument("--report", type=Path, help="ruta del informe JSON (privado)")
    args = parser.parse_args(argv)

    try:
        if args.require_export and not args.source_csv:
            raise ImportFailure("--require-export exige --source-csv.")
        owner = _resolve_owner(args.owner)
        conninfo = _resolve_conninfo(args.dsn_env)
        sources, metadata = load_sources(args.source_csv, args.only_local)
        reconciliation = reconcile(sources)
        if reconciliation.conflicts:
            print(f"AVISO: {len(reconciliation.conflicts)} IDs con valores distintos entre fuentes; "
                  "se conserva la fuente de mayor prioridad.", file=sys.stderr)
        result = run_import(conninfo, owner, reconciliation.records, dry_run=not args.apply)
    except (ImportFailure, HistoryError, psycopg.Error) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    summary = summarize(reconciliation.records)
    report = {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mode": "apply" if args.apply else "dry-run",
        "source_metadata": metadata,
        "reconciliation": {
            "source_order": reconciliation.source_labels,
            "duplicates_ignored_by_source": reconciliation.duplicates_by_source,
            "supplemental_rows_by_source": reconciliation.supplemental_by_source,
            "conflicts": len(reconciliation.conflicts),
            "conflict_examples": reconciliation.conflicts[:20],
            "content_collisions": len(reconciliation.content_collisions),
            "content_collision_examples": reconciliation.content_collisions[:20],
            "reconciled": summary,
            "sha256": {
                item["path"]: item["sha256"] for item in metadata["sources"]
            },
        },
        "result": result,
        "verification": "pass" if not result.get("conflicts") else "fail",
    }
    report_path = args.report or (REPORT_DIR / f"import_report_{datetime.now().strftime('%Y%m%dT%H%M%S')}.json")
    report_path.parent.mkdir(parents=True, exist_ok=True)
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")

    print(f"Modo: {'APLICAR' if args.apply else 'DRY RUN'}")
    print(f"Fuentes: {', '.join(reconciliation.source_labels)}")
    print(f"Registros reconciliados: {summary['count']}")
    print(f"Minutos: {summary['total_minutos']} ({summary['hours']} h {summary['remainder_minutes']} min)")
    print(f"Fechas: {summary['first_date']} -> {summary['last_date']}; ciclos: {summary['cycles']}")
    print(f"Insertados: {result['inserted']} | Actualizados: {result['updated']} | "
          f"Conflictos de propietario: {result['conflicts']}")
    print(f"Duplicados ignorados: {json.dumps(reconciliation.duplicates_by_source)}")
    print(f"Colisiones de contenido (revisar, no se fusionan): {len(reconciliation.content_collisions)}")
    print(f"Informe privado: {report_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

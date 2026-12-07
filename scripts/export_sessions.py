"""Read-only export of the current sessions, used to snapshot the old database.

The script never writes to the source database: the psycopg connection is set to
read-only and only SELECT statements are executed. Output goes to
``backups/private/`` (ignored by Git) and keeps the same column names as the app
export so it can be imported directly with ``scripts/import_history.py``.

Usage:
    $env:SOURCE_DATABASE_URL = "<old Supabase/Neon connection string>"
    python scripts/export_sessions.py
"""
from __future__ import annotations

import argparse
import csv
import io
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parents[1]
DEFAULT_DIR = ROOT / "backups" / "private"
HEADERS = ["IDEstudio", "Fecha", "Materia", "Cantidad", "Tiempo", "Total minutos", "user_id"]


def export(conninfo: str, output: Path) -> dict[str, Any]:
    with psycopg.connect(conninfo, prepare_threshold=None) as connection:
        connection.read_only = True
        rows = connection.execute(
            """SELECT id_estudio, fecha, materia, cantidad, tiempo, total_minutos, user_id
                 FROM public.pomodoro_sessions
                ORDER BY fecha, id_estudio"""
        ).fetchall()
    buffer = io.StringIO(newline="")
    writer = csv.writer(buffer)
    writer.writerow(HEADERS)
    for row in rows:
        writer.writerow([row[0], row[1].isoformat(), row[2], row[3], row[4], row[5], str(row[6])])
    output.parent.mkdir(parents=True, exist_ok=True)
    output.write_text("\ufeff" + buffer.getvalue(), encoding="utf-8")
    total = sum(int(row[5]) for row in rows)
    owners = {str(row[6]) for row in rows}
    return {
        "path": str(output),
        "count": len(rows),
        "total_minutos": total,
        "hours": total // 60,
        "remainder_minutes": total % 60,
        "first_date": rows[0][1].isoformat() if rows else None,
        "last_date": rows[-1][1].isoformat() if rows else None,
        "user_ids": sorted(owners),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--dsn-env", default="SOURCE_DATABASE_URL",
                        help="variable de entorno con la conexión de solo lectura")
    parser.add_argument("--output", type=Path,
                        help="destino del CSV (por defecto backups/private/production_export_<fecha>.csv)")
    parser.add_argument("--allow-multiple-owners", action="store_true",
                        help="permitir exportar filas de más de un user_id (se informa igual)")
    args = parser.parse_args(argv)

    conninfo = os.getenv(args.dsn_env, "").strip()
    if not conninfo:
        print(f"ERROR: falta {args.dsn_env}.", file=sys.stderr)
        return 1
    timestamp = datetime.now(timezone.utc).strftime("%Y%m%dT%H%M%S")
    output = args.output or (DEFAULT_DIR / f"production_export_{timestamp}.csv")
    try:
        result = export(conninfo, output)
    except psycopg.Error as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"Registros exportados: {result['count']}")
    print(f"Minutos: {result['total_minutos']} ({result['hours']} h {result['remainder_minutes']} min)")
    print(f"Fechas: {result['first_date']} -> {result['last_date']}")
    print(f"user_id distintos: {len(result['user_ids'])}")
    print(f"Archivo privado: {result['path']}")
    if len(result["user_ids"]) > 1 and not args.allow_multiple_owners:
        print("AVISO: hay más de un user_id en la base original. Revisá la exportación antes de importar.",
              file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

"""Verify the schema and the imported history against an import report.

Usage:
    $env:DATABASE_URL_UNPOOLED = "<neon direct connection string>"
    $env:POMODORO_ALLOWED_USER_ID = "<owner uuid>"
    python scripts/verify_data.py --expected-report backups/private/import_report_....json
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import uuid
from pathlib import Path
from typing import Any

import psycopg

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.migrate import MigrationError, verify_schema  # noqa: E402


def database_summary(connection: psycopg.Connection, owner: str) -> dict[str, Any]:
    totals = connection.execute(
        """SELECT count(*), coalesce(sum(total_minutos), 0), coalesce(sum(cantidad), 0),
                  count(DISTINCT materia), min(fecha), max(fecha)
             FROM public.pomodoro_sessions WHERE user_id = %s""",
        (owner,),
    ).fetchone()
    total = int(totals[1])
    inconsistent = connection.execute(
        """SELECT count(*) FROM public.pomodoro_sessions
            WHERE total_minutos <> cantidad * tiempo"""
    ).fetchone()[0]
    owners = connection.execute(
        "SELECT count(DISTINCT user_id) FROM public.pomodoro_sessions"
    ).fetchone()[0]
    return {
        "count": int(totals[0]),
        "total_minutos": total,
        "hours": total // 60,
        "remainder_minutes": total % 60,
        "cycles": int(totals[2]),
        "subjects": int(totals[3]),
        "first_date": totals[4].isoformat() if totals[4] else None,
        "last_date": totals[5].isoformat() if totals[5] else None,
        "rows_with_inconsistent_total": int(inconsistent),
        "distinct_owners": int(owners),
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--expected-report", type=Path,
                        help="informe JSON generado por scripts/import_history.py")
    parser.add_argument("--owner", help="UUID del propietario (por defecto POMODORO_ALLOWED_USER_ID)")
    parser.add_argument("--dsn-env", default="DATABASE_URL_UNPOOLED")
    args = parser.parse_args(argv)

    raw_owner = (args.owner or os.getenv("POMODORO_ALLOWED_USER_ID", "")).strip()
    try:
        owner = str(uuid.UUID(raw_owner))
    except ValueError:
        print("ERROR: falta un UUID de propietario válido.", file=sys.stderr)
        return 1
    conninfo = os.getenv(args.dsn_env, "").strip()
    if not conninfo:
        print(f"ERROR: falta {args.dsn_env}.", file=sys.stderr)
        return 1

    expected: dict[str, Any] | None = None
    if args.expected_report:
        try:
            report = json.loads(args.expected_report.read_text(encoding="utf-8"))
            expected = report["result"].get("expected") or report["reconciliation"]["reconciled"]
        except (OSError, KeyError, ValueError) as exc:
            print(f"ERROR: informe esperado ilegible: {exc}", file=sys.stderr)
            return 1

    try:
        with psycopg.connect(conninfo, prepare_threshold=None) as connection:
            info = verify_schema(connection)
            actual = database_summary(connection, owner)
    except (MigrationError, psycopg.Error) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    print(f"Esquema: {len(info['columns'])} columnas | índices {', '.join(info['indexes'])}")
    print(f"Sesiones: {actual['count']} | minutos: {actual['total_minutos']} "
          f"({actual['hours']} h {actual['remainder_minutes']} min)")
    print(f"Fechas: {actual['first_date']} -> {actual['last_date']} | "
          f"ciclos: {actual['cycles']} | materias: {actual['subjects']}")
    print(f"Propietarios distintos en la tabla: {actual['distinct_owners']}")
    print(f"Filas con total inconsistente: {actual['rows_with_inconsistent_total']}")

    failures: list[str] = []
    if actual["rows_with_inconsistent_total"]:
        failures.append("hay filas cuyo total_minutos no coincide con cantidad x tiempo")
    if actual["distinct_owners"] > 1:
        failures.append("la tabla contiene más de un user_id")
    if expected:
        keys = ["count", "total_minutos", "cycles", "subjects", "first_date", "last_date"]
        for key in keys:
            if expected.get(key) != actual[key]:
                failures.append(f"{key}: esperado {expected.get(key)!r}, encontrado {actual[key]!r}")
        print("Comparación con el informe: " +
              ("OK" if not failures else "FALLÓ"))
    for failure in failures:
        print(f"FALLO: {failure}", file=sys.stderr)
    if failures:
        return 1
    print("VERIFICACIÓN OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

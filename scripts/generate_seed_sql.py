"""Create a private, idempotent SQL seed file from the original CSV.

The generated file contains personal study dates and subjects. It is written to
backups/private/ (ignored by Git); never move it into the public repository.

For the Neon migration, prefer ``scripts/import_history.py`` (it validates and
reconciles every source). This generator is kept for reproducibility of the
historical seed and for a manual, emergency SQL import.

Usage:
    python scripts/generate_seed_sql.py [--allow-count-change]
"""
from __future__ import annotations

import argparse
import csv
import io
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "Control de horas de estudio (Copia 1) - Hoja 1.csv"
OUTPUT = ROOT / "backups" / "private" / "002_seed_sessions.sql"
EXPECTED_ROWS = 61
OWNER_PLACEHOLDER = "REPLACE_WITH_POMODORO_OWNER_UUID"


def sql_string(value: str) -> str:
    return "'" + value.replace("'", "''") + "'"


def load_rows() -> list[tuple[str, str, str, int, int]]:
    data = SOURCE.read_bytes()
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        text = data.decode("cp1252")
    reader = csv.DictReader(io.StringIO(text))
    rows = []
    seen = set()
    for row in reader:
        identifier = row["IDEstudio"].strip()
        if not identifier or identifier in seen:
            raise ValueError(f"Identificador vacío o repetido: {identifier!r}")
        seen.add(identifier)
        raw_date = row["Fecha"].strip()
        day, month, year = raw_date.split("/")
        subject = row["Materia"].strip()
        cycles = int(row["cantidad "])
        duration = int(row["Tiempo"])
        hour, minute, second = map(int, row["Total minutos"].split(":"))
        total = hour * 60 + minute + (1 if second >= 30 else 0)
        if total != cycles * duration or not subject or cycles <= 0 or duration <= 0:
            raise ValueError(f"Registro inválido: {identifier}")
        rows.append((identifier, f"{year}-{month}-{day}", subject, cycles, duration))
    return rows


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--allow-count-change", action="store_true",
                        help="no fallar si la fuente ya no tiene exactamente 61 registros")
    args = parser.parse_args()

    rows = load_rows()
    if len(rows) != EXPECTED_ROWS and not args.allow_count_change:
        raise ValueError(
            f"Se esperaban {EXPECTED_ROWS} registros y se encontraron {len(rows)}. "
            "Revisá la fuente o usá --allow-count-change."
        )
    total = sum(cycles * duration for _, _, _, cycles, duration in rows)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    values = ",\n".join(
        f"  ({sql_string(identifier)}, DATE '{date}', {sql_string(subject)}, {cycles}, {duration})"
        for identifier, date, subject, cycles, duration in rows
    )
    script = f"""-- PRIVATE: contains Matias's personal study history. Never commit or share publicly.
-- Target: Neon PostgreSQL (project POMODORO-MATIAS). Do NOT run on a public schema.
-- Replace the UUID marker with POMODORO_ALLOWED_USER_ID before executing.
-- This single INSERT is safe to rerun: matching IDs are updated, foreign-owner IDs are untouched.
insert into public.pomodoro_sessions (id_estudio,user_id,fecha,materia,cantidad,tiempo)
select seed.id_estudio, '{OWNER_PLACEHOLDER}'::uuid, seed.fecha, seed.materia, seed.cantidad, seed.tiempo
from (values
{values}
) as seed(id_estudio,fecha,materia,cantidad,tiempo)
on conflict (id_estudio) do update set fecha=excluded.fecha,materia=excluded.materia,
  cantidad=excluded.cantidad,tiempo=excluded.tiempo,updated_at=now()
where public.pomodoro_sessions.user_id=excluded.user_id;
"""
    OUTPUT.write_text(script, encoding="utf-8", newline="\n")
    print(f"rows={len(rows)} minutes={total} hours={total // 60} remainder={total % 60}")
    print(f"generated={OUTPUT}")


if __name__ == "__main__":
    try:
        main()
    except Exception as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        raise SystemExit(1)

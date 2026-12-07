"""Audit every historical source without touching a database.

Usage:
    python scripts/audit_history.py
    python scripts/audit_history.py --source-csv backups/private/production_export.csv
    python scripts/audit_history.py --json backups/private/audit_report.json

The report prints counts, dates and hashes only; it never prints subjects or
other personal content.
"""
from __future__ import annotations

import argparse
import json
import sys
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from scripts.history import (  # noqa: E402
    HistoryError,
    ParseResult,
    read_csv,
    read_seed_sql,
    reconcile,
    summarize,
)

LOCAL_CSV = ROOT / "Control de horas de estudio (Copia 1) - Hoja 1.csv"
LOCAL_SEED = ROOT / "backups" / "private" / "002_seed_sessions.sql"


def build_report(source_csv: Path | None) -> dict[str, Any]:
    parsed: list[ParseResult] = []
    if source_csv:
        parsed.append(read_csv(source_csv, "production_export"))
    if LOCAL_CSV.is_file():
        parsed.append(read_csv(LOCAL_CSV, "local_csv"))
    if LOCAL_SEED.is_file():
        parsed.append(read_seed_sql(LOCAL_SEED, "local_seed"))
    if not parsed:
        raise HistoryError("No hay fuentes históricas para auditar.")

    for item in parsed:
        if item.rejected:
            raise HistoryError(
                f"{item.source}: {len(item.rejected)} registros inválidos; "
                "revisá la fuente antes de importar."
            )

    sources = [(item.source, item.records) for item in parsed]
    if parsed[0].source != "production_export":
        sources.sort(key=lambda pair: 0 if pair[0] == "local_csv" else 1)
    reconciliation = reconcile(sources)

    # Cross-check the local CSV against the seed generated from it.
    local_only = {item.source: item for item in parsed}
    cross_check: dict[str, Any] = {}
    if "local_csv" in local_only and "local_seed" in local_only:
        csv_records = {record.id_estudio: record for record in local_only["local_csv"].records}
        seed_records = {record.id_estudio: record for record in local_only["local_seed"].records}
        differing = sorted(
            identifier for identifier in csv_records.keys() & seed_records.keys()
            if csv_records[identifier].fingerprint != seed_records[identifier].fingerprint
        )
        cross_check = {
            "csv_ids": len(csv_records),
            "seed_ids": len(seed_records),
            "only_in_csv": len(csv_records.keys() - seed_records.keys()),
            "only_in_seed": len(seed_records.keys() - csv_records.keys()),
            "differing_values": len(differing),
        }

    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "sources": [
            {
                "label": item.source,
                "path": item.path,
                "sha256": item.sha256,
                "rejected": len(item.rejected),
                **summarize(item.records),
            }
            for item in parsed
        ],
        "cross_check_csv_vs_seed": cross_check,
        "reconciliation": {
            "source_order": reconciliation.source_labels,
            "count": len(reconciliation.records),
            "duplicates_ignored_by_source": reconciliation.duplicates_by_source,
            "supplemental_rows_by_source": reconciliation.supplemental_by_source,
            "conflicts": len(reconciliation.conflicts),
            "content_collisions": len(reconciliation.content_collisions),
            "content_collision_examples": reconciliation.content_collisions[:10],
            "summary": summarize(reconciliation.records),
        },
    }


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__,
                                     formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source-csv", type=Path,
                        help="exportación de producción (CSV) para comparar")
    parser.add_argument("--json", type=Path, help="guardar el informe completo en JSON")
    args = parser.parse_args(argv)
    try:
        report = build_report(args.source_csv)
    except (HistoryError, OSError) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1

    for source in report["sources"]:
        print(f"[{source['label']}] {source['count']} registros | "
              f"{source['total_minutos']} min ({source['hours']} h {source['remainder_minutes']} min)")
        print(f"  fechas {source['first_date']} -> {source['last_date']} | "
              f"ciclos {source['cycles']} | materias {source['subjects']}")
        print(f"  sha256 {source['sha256']}")
    cross = report["cross_check_csv_vs_seed"]
    if cross:
        print(f"CSV vs seed: solo CSV={cross['only_in_csv']}, solo seed={cross['only_in_seed']}, "
              f"valores distintos={cross['differing_values']}")
    reconciliation = report["reconciliation"]
    summary = reconciliation["summary"]
    print(f"Reconciliado: {summary['count']} registros | {summary['total_minutos']} min | "
          f"{summary['first_date']} -> {summary['last_date']}")
    print(f"Conflictos por ID: {reconciliation['conflicts']} | "
          f"colisiones de contenido (no fusionadas): {reconciliation['content_collisions']}")
    print(f"Duplicados ignorados: {json.dumps(reconciliation['duplicates_ignored_by_source'])}")

    if args.json:
        args.json.parent.mkdir(parents=True, exist_ok=True)
        args.json.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Informe: {args.json}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

import tempfile
import unittest
from datetime import date
from pathlib import Path

from scripts.history import (
    HistoryError,
    Record,
    read_csv,
    read_seed_sql,
    reconcile,
    summarize,
)

ROOT = Path(__file__).resolve().parents[1]
LOCAL_CSV = ROOT / "Control de horas de estudio (Copia 1) - Hoja 1.csv"
LOCAL_SEED = ROOT / "backups" / "private" / "002_seed_sessions.sql"


def record(identifier: str, subject: str = "Materia de prueba", day: int = 1,
           quantity: int = 1, duration: int = 25, source: str = "fixture") -> Record:
    return Record(identifier, date(2026, 1, day), subject, quantity, duration, source)


class CsvHistoryTests(unittest.TestCase):
    def test_export_header_round_trip(self):
        content = (
            "IDEstudio,Fecha,Materia,Cantidad,Tiempo,Total minutos\n"
            "T001,2026-01-02,Materia de prueba,2,25,50\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "export.csv"
            path.write_text("\ufeff" + content, encoding="utf-8")
            parsed = read_csv(path, "production_export")
        self.assertEqual(parsed.rejected, [])
        self.assertEqual(parsed.records[0].total_minutos, 50)
        self.assertEqual(parsed.records[0].source, "production_export")

    def test_legacy_export_header_is_accepted(self):
        content = (
            "IDEstudio,Fecha,Materia,Cantidad,Tiempo (min),Total minutos\n"
            "T001,02/01/2026,Materia de prueba,2,25,00:50:00\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "legacy.csv"
            path.write_text(content, encoding="utf-8")
            parsed = read_csv(path, "production_export")
        self.assertEqual(parsed.rejected, [])
        self.assertEqual(parsed.records[0].fecha.isoformat(), "2026-01-02")

    def test_bad_total_and_duplicate_ids_are_rejected(self):
        content = (
            "IDEstudio,Fecha,Materia,Cantidad,Tiempo,Total minutos\n"
            "T001,2026-01-02,Materia de prueba,2,25,49\n"
            "T002,2026-01-03,Materia de prueba,1,25,25\n"
            "T002,2026-01-04,Materia de prueba,1,25,25\n"
        )
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "bad.csv"
            path.write_text(content, encoding="utf-8")
            parsed = read_csv(path, "production_export")
        self.assertEqual(len(parsed.records), 1)
        self.assertEqual(len(parsed.rejected), 2)


class SeedHistoryTests(unittest.TestCase):
    def test_seed_parser_rejects_unknown_rows(self):
        content = """begin;
insert into public.pomodoro_sessions (id_estudio,user_id,fecha,materia,cantidad,tiempo)
select seed.id_estudio, 'REPLACE_WITH_POMODORO_OWNER_UUID'::uuid, seed.fecha, seed.materia, seed.cantidad, seed.tiempo
from (values
  ('T001', DATE '2026-01-02', 'Materia de prueba', 1, 25),
  THIS IS NOT A ROW
) as seed(id_estudio,fecha,materia,cantidad,tiempo)
on conflict (id_estudio) do update set fecha=excluded.fecha;
commit;
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seed.sql"
            path.write_text(content, encoding="utf-8")
            with self.assertRaises(HistoryError):
                read_seed_sql(path)

    def test_seed_parser_handles_escaped_quotes(self):
        content = """insert into public.pomodoro_sessions (id_estudio,user_id,fecha,materia,cantidad,tiempo)
select seed.id_estudio, 'REPLACE_WITH_POMODORO_OWNER_UUID'::uuid, seed.fecha, seed.materia, seed.cantidad, seed.tiempo
from (values
  ('T001', DATE '2026-01-02', 'Materia d''prueba', 1, 25)
) as seed(id_estudio,fecha,materia,cantidad,tiempo)
on conflict (id_estudio) do update set fecha=excluded.fecha;
"""
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "seed.sql"
            path.write_text(content, encoding="utf-8")
            parsed = read_seed_sql(path)
        self.assertEqual(parsed.records[0].materia, "Materia d'prueba")


class ReconciliationTests(unittest.TestCase):
    def test_primary_wins_and_secondary_ids_are_preserved(self):
        primary = [record("A", source="production_export"),
                   record("B", subject="Otra", source="production_export")]
        secondary = [record("A", source="local_csv"),
                     record("C", day=2, source="local_csv"),
                     record("B", subject="Distinta", source="local_csv")]
        result = reconcile([("production_export", primary), ("local_csv", secondary)])
        self.assertEqual([item.id_estudio for item in result.records], ["A", "B", "C"])
        self.assertEqual(result.supplemental_by_source["local_csv"], 1)
        self.assertEqual(result.duplicates_by_source["local_csv"], 1)
        self.assertEqual(len(result.conflicts), 1)
        self.assertEqual(result.records[0].source, "production_export")

    def test_same_content_different_ids_is_reported_not_merged(self):
        primary = [record("A", source="production_export")]
        secondary = [record("B", source="local_csv")]
        result = reconcile([("production_export", primary), ("local_csv", secondary)])
        self.assertEqual(len(result.records), 2)
        self.assertEqual(len(result.content_collisions), 1)

    def test_same_id_and_content_is_a_duplicate_not_a_collision(self):
        primary = [record("A", source="production_export")]
        secondary = [record("A", source="local_csv")]
        result = reconcile([("production_export", primary), ("local_csv", secondary)])
        self.assertEqual(len(result.records), 1)
        self.assertEqual(result.content_collisions, [])

    def test_duplicate_id_inside_a_source_fails_loudly(self):
        with self.assertRaises(HistoryError):
            reconcile([("fixture", [record("A"), record("A")])])

    def test_summary_totals(self):
        records = [record("A", quantity=2, duration=25), record("B", quantity=1, duration=40)]
        summary = summarize(records)
        self.assertEqual(summary["count"], 2)
        self.assertEqual(summary["total_minutos"], 90)
        self.assertEqual(summary["cycles"], 3)


@unittest.skipUnless(LOCAL_CSV.is_file() and LOCAL_SEED.is_file(),
                     "las fuentes históricas privadas no están presentes en este clon")
class PrivateHistoryAuditTests(unittest.TestCase):
    def test_local_sources_have_the_expected_coverage(self):
        csv_result = read_csv(LOCAL_CSV, "local_csv")
        seed_result = read_seed_sql(LOCAL_SEED)
        self.assertEqual(csv_result.rejected, [])
        self.assertEqual(seed_result.rejected, [])
        self.assertEqual(len(csv_result.records), 61)
        self.assertEqual(len(seed_result.records), 61)
        summary = summarize(csv_result.records)
        self.assertEqual(summary["total_minutos"], 6825)
        self.assertEqual(summary["first_date"], "2025-11-17")
        self.assertEqual(summary["last_date"], "2026-02-22")
        self.assertEqual(summary["cycles"], 250)

    def test_csv_and_seed_agree_on_every_id(self):
        csv_records = {item.id_estudio: item for item in read_csv(LOCAL_CSV, "local_csv").records}
        seed_records = {item.id_estudio: item for item in read_seed_sql(LOCAL_SEED).records}
        self.assertEqual(set(csv_records), set(seed_records))
        for identifier, csv_record in csv_records.items():
            self.assertEqual(csv_record.fingerprint, seed_records[identifier].fingerprint)


if __name__ == "__main__":
    unittest.main()

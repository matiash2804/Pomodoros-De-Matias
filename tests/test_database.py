"""Real PostgreSQL integration tests.

A temporary, throwaway PostgreSQL instance is started with ``pgserver`` when
available (development only). ``TEST_DATABASE_URL`` can point to any *local*
PostgreSQL instead. Remote URLs are refused unless ALLOW_REMOTE_TEST_DATABASE=1
so these tests can never touch production data.

Run:
    python -m venv .venv
    .\.venv\Scripts\Activate.ps1
    pip install -r requirements.txt -r requirements-dev.txt
    python -m unittest discover -s tests -v
"""
from __future__ import annotations

import io
import os
import tempfile
import unittest
import uuid
from datetime import date
from pathlib import Path

import psycopg
from fastapi.testclient import TestClient
from psycopg.conninfo import conninfo_to_dict, make_conninfo

import server
from scripts.export_sessions import export as export_sessions
from scripts.history import read_csv, reconcile
from scripts.import_history import ImportFailure, run_import
from scripts.migrate import (
    Migration,
    MigrationError,
    apply_migrations,
    load_manifest,
    verify_schema,
)
from scripts.verify_data import database_summary

LOCAL_HOSTS = {"", "localhost", "127.0.0.1", "::1"}


def _local(conninfo: str) -> bool:
    return (conninfo_to_dict(conninfo).get("host") or "").lower() in LOCAL_HOSTS


def _start_postgres() -> tuple[str, object | None]:
    configured = os.getenv("TEST_DATABASE_URL", "").strip()
    if configured:
        if not _local(configured) and os.getenv("ALLOW_REMOTE_TEST_DATABASE") != "1":
            raise unittest.SkipTest(
                "TEST_DATABASE_URL no es local; las pruebas no se ejecutan contra bases remotas."
            )
        return configured, None
    try:
        import pgserver
    except ImportError:
        raise unittest.SkipTest(
            "pgserver no está instalado. Usá requirements-dev.txt para pruebas PostgreSQL reales."
        )
    data_dir = tempfile.mkdtemp(prefix="pomodoro-integration-pg-")
    handle = pgserver.get_server(data_dir, cleanup_mode="delete")
    return handle.get_uri(), handle


class PostgresIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.uri, cls.pg_handle = _start_postgres()
        with psycopg.connect(cls.uri, prepare_threshold=None) as connection:
            apply_migrations(connection)
        cls.owner = str(uuid.uuid4())
        cls.previous_env = {key: os.environ.get(key) for key in (
            "DATABASE_URL", "POMODORO_ACCESS_PASSWORD", "POMODORO_SESSION_SECRET",
            "POMODORO_ALLOWED_USER_ID",
        )}
        os.environ.update({
            "DATABASE_URL": cls.uri,
            "POMODORO_ACCESS_PASSWORD": "integration-access-password",
            "POMODORO_SESSION_SECRET": "z" * 48,
            "POMODORO_ALLOWED_USER_ID": cls.owner,
        })
        cls.client = TestClient(server.app, base_url="https://pomodoro.test")
        response = cls.client.post("/api/auth/login", json={"password": "integration-access-password"})
        if response.status_code != 200:
            raise RuntimeError(f"No se pudo autenticar el cliente de pruebas: {response.text}")

    @classmethod
    def tearDownClass(cls):
        cls.client.close()
        for key, value in cls.previous_env.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        if cls.pg_handle is not None:
            cls.pg_handle.cleanup()

    def setUp(self):
        with psycopg.connect(self.uri, prepare_threshold=None) as connection:
            connection.execute("DELETE FROM public.pomodoro_sessions WHERE user_id = %s", (self.owner,))

    def _execute(self, sql: str, params: tuple = ()):
        with psycopg.connect(self.uri, prepare_threshold=None) as connection:
            connection.execute(sql, params)

    def _create_database(self) -> str:
        name = f"pomodoro_test_{uuid.uuid4().hex[:10]}"
        with psycopg.connect(self.uri, autocommit=True, prepare_threshold=None) as admin:
            admin.execute(f'CREATE DATABASE "{name}"')
        options = conninfo_to_dict(self.uri)
        options["dbname"] = name
        return make_conninfo(**options)

    def _drop_database(self, conninfo: str) -> None:
        name = conninfo_to_dict(conninfo)["dbname"]
        with psycopg.connect(self.uri, autocommit=True, prepare_threshold=None) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')

    # ---------------------------------------------------------------- schema
    def test_migrations_are_idempotent_and_recorded(self):
        with psycopg.connect(self.uri, prepare_threshold=None) as connection:
            results = apply_migrations(connection)
            self.assertEqual([item["status"] for item in results], ["skipped"])
            applied = connection.execute(
                "SELECT version FROM public.schema_migrations ORDER BY version"
            ).fetchall()
        self.assertEqual(applied, [("002_neon_baseline.sql",)])

    def test_modified_migration_is_rejected(self):
        with psycopg.connect(self.uri, prepare_threshold=None) as connection:
            current = load_manifest()[0]
            tampered = Migration(current.version, current.path, "0" * 64)
            with self.assertRaises(MigrationError):
                apply_migrations(connection, migrations=[tampered])

    def test_generated_total_is_computed_by_postgres(self):
        with psycopg.connect(self.uri, prepare_threshold=None) as connection:
            verify_schema(connection)
            generated = connection.execute(
                """SELECT is_generated FROM information_schema.columns
                    WHERE table_schema='public' AND table_name='pomodoro_sessions'
                      AND column_name='total_minutos'"""
            ).fetchone()[0]
        self.assertEqual(generated, "ALWAYS")

    # ------------------------------------------------------------------ CRUD
    def test_create_read_update_delete(self):
        payload = {"fecha": "2026-01-02", "materia": "Materia de prueba", "cantidad": 2, "tiempo": 25}
        created = self.client.post("/api/sessions", json=payload)
        self.assertEqual(created.status_code, 201, created.text)
        record = created.json()["session"]
        self.assertEqual(record["total_minutos"], 50)
        record_id = record["id_estudio"]

        listed = self.client.get("/api/sessions").json()["sessions"]
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["fecha"], "2026-01-02")

        updated = self.client.put(f"/api/sessions/{record_id}",
                                  json={**payload, "cantidad": 3})
        self.assertEqual(updated.status_code, 200)
        self.assertEqual(updated.json()["session"]["total_minutos"], 75)

        deleted = self.client.delete(f"/api/sessions/{record_id}")
        self.assertEqual(deleted.status_code, 204)
        self.assertEqual(self.client.get("/api/sessions").json()["sessions"], [])
        self.assertEqual(self.client.delete(f"/api/sessions/{record_id}").status_code, 404)

    def test_owner_isolation_and_foreign_id_conflict(self):
        foreign_owner = str(uuid.uuid4())
        self._execute(
            """INSERT INTO public.pomodoro_sessions
                 (id_estudio,user_id,fecha,materia,cantidad,tiempo)
               VALUES (%s,%s,%s,%s,%s,%s)""",
            ("foreign-record", foreign_owner, date(2026, 1, 5), "Materia ajena", 1, 25),
        )
        self.assertEqual(self.client.get("/api/sessions").json()["sessions"], [])
        self.assertEqual(self.client.put("/api/sessions/foreign-record",
                                         json={"fecha": "2026-01-05", "materia": "Materia ajena",
                                               "cantidad": 1, "tiempo": 25}).status_code, 404)
        self.assertEqual(self.client.delete("/api/sessions/foreign-record").status_code, 404)
        conflict = self.client.post("/api/sessions",
                                    json={"id_estudio": "foreign-record", "fecha": "2026-01-05",
                                          "materia": "Materia ajena", "cantidad": 2, "tiempo": 30})
        self.assertEqual(conflict.status_code, 409)
        self._execute("DELETE FROM public.pomodoro_sessions WHERE user_id = %s", (foreign_owner,))

    def test_database_constraints_reject_invalid_rows(self):
        with self.assertRaises(psycopg.errors.CheckViolation):
            self._execute(
                """INSERT INTO public.pomodoro_sessions
                     (id_estudio,user_id,fecha,materia,cantidad,tiempo)
                   VALUES (%s,%s,%s,%s,%s,%s)""",
                ("invalid-row", self.owner, date(2026, 1, 5), "Materia de prueba", 0, 25),
            )
        response = self.client.post("/api/sessions",
                                    json={"fecha": "2026-01-05", "materia": "",
                                          "cantidad": 1, "tiempo": 25})
        self.assertEqual(response.status_code, 422)

    # ------------------------------------------------------------ statistics
    def test_statistics_preserve_calendar_dates(self):
        for payload in (
            {"fecha": "2025-12-31", "materia": "Materia de prueba", "cantidad": 3, "tiempo": 25},
            {"fecha": "2026-01-01", "materia": "Otra materia", "cantidad": 1, "tiempo": 25},
        ):
            self.assertEqual(self.client.post("/api/sessions", json=payload).status_code, 201)
        stats = self.client.get("/api/statistics").json()
        self.assertEqual(stats["session_count"], 2)
        self.assertEqual(stats["total_minutos"], 100)
        self.assertEqual(stats["ciclos"], 4)
        self.assertEqual(stats["primera_fecha"], "2025-12-31")
        self.assertEqual(stats["ultima_fecha"], "2026-01-01")
        days = {item["fecha"]: item["total_minutos"] for item in stats["por_dia"]}
        self.assertEqual(days, {"2025-12-31": 75, "2026-01-01": 25})

    # ---------------------------------------------------------- CSV + retries
    def test_csv_import_is_idempotent_and_export_can_be_reimported(self):
        content = (
            "IDEstudio,Fecha,Materia,Cantidad,Tiempo,Total minutos\n"
            "CSV-001,2026-01-03,Materia de prueba,1,25,25\n"
            "CSV-002,2026-01-04,Materia de prueba,2,20,40\n"
        ).encode("utf-8")
        files = {"file": ("import.csv", content, "text/csv")}
        first = self.client.post("/api/import/csv", files=files)
        self.assertEqual(first.status_code, 200, first.text)
        self.assertEqual(first.json(), {"imported": 2, "updated": 0, "rejected": 0, "received": 2})
        second = self.client.post("/api/import/csv", files=files)
        self.assertEqual(second.json(), {"imported": 0, "updated": 2, "rejected": 0, "received": 2})
        self.assertEqual(len(self.client.get("/api/sessions").json()["sessions"]), 2)

        exported = self.client.get("/api/export/csv")
        self.assertEqual(exported.status_code, 200)
        header = exported.content.decode("utf-8-sig").splitlines()[0]
        self.assertIn("Tiempo", header)
        self.assertNotIn("Tiempo (min)", header)
        parsed, rejected = server.csv_rows(exported.content)
        self.assertEqual(rejected, 0)
        self.assertEqual(len(parsed), 2)

    def test_read_only_export_round_trip(self):
        for payload in (
            {"fecha": "2026-01-07", "materia": "Materia de prueba", "cantidad": 1, "tiempo": 25},
            {"fecha": "2026-01-08", "materia": "Otra materia", "cantidad": 2, "tiempo": 20},
        ):
            self.assertEqual(self.client.post("/api/sessions", json=payload).status_code, 201)
        with tempfile.TemporaryDirectory() as directory:
            output = Path(directory) / "production_export.csv"
            result = export_sessions(self.uri, output)
            self.assertEqual(result["count"], 2)
            self.assertEqual(result["user_ids"], [self.owner])
            parsed = read_csv(output, "production_export")
        self.assertEqual(parsed.rejected, [])
        self.assertEqual(len(parsed.records), 2)
        self.assertEqual(parsed.records[0].user_id, self.owner)

    def test_retrying_a_completed_cycle_does_not_duplicate(self):
        payload = {"id_estudio": "retry-stable-id", "fecha": "2026-01-06",
                   "materia": "Materia de prueba", "cantidad": 1, "tiempo": 25}
        self.assertEqual(self.client.post("/api/sessions", json=payload).status_code, 201)
        self.assertEqual(self.client.post("/api/sessions", json=payload).status_code, 201)
        sessions = self.client.get("/api/sessions").json()["sessions"]
        self.assertEqual(len(sessions), 1)
        self.assertEqual(sessions[0]["id_estudio"], "retry-stable-id")

    # ------------------------------------------------------- import pipeline
    def test_import_pipeline_is_idempotent_and_verifiable(self):
        import_conninfo = self._create_database()
        try:
            with psycopg.connect(import_conninfo, prepare_threshold=None) as connection:
                apply_migrations(connection)
            with tempfile.TemporaryDirectory() as directory:
                path = Path(directory) / "fixture.csv"
                path.write_text(
                    "IDEstudio,Fecha,Materia,Cantidad,Tiempo,Total minutos\n"
                    "IMP-001,2026-02-01,Materia de prueba,1,25,25\n"
                    "IMP-002,2026-02-02,Materia de prueba,2,30,60\n"
                    "IMP-003,2026-02-03,Otra materia,1,40,40\n",
                    encoding="utf-8",
                )
                records = read_csv(path, "fixture").records
            reconciliation = reconcile([("fixture", records)])
            owner = str(uuid.uuid4())
            first = run_import(import_conninfo, owner, reconciliation.records, dry_run=False)
            self.assertEqual((first["inserted"], first["updated"], first["conflicts"]), (3, 0, 0))
            second = run_import(import_conninfo, owner, reconciliation.records, dry_run=False)
            self.assertEqual((second["inserted"], second["updated"], second["conflicts"]), (0, 3, 0))
            with psycopg.connect(import_conninfo, prepare_threshold=None) as connection:
                summary = database_summary(connection, owner)
                self.assertEqual(summary["count"], 3)
                self.assertEqual(summary["total_minutos"], 125)
                self.assertEqual(summary["first_date"], "2026-02-01")
                self.assertEqual(summary["last_date"], "2026-02-03")
                self.assertEqual(summary["rows_with_inconsistent_total"], 0)

                foreign = str(uuid.uuid4())
                connection.execute(
                    """INSERT INTO public.pomodoro_sessions
                         (id_estudio,user_id,fecha,materia,cantidad,tiempo)
                       VALUES (%s,%s,%s,%s,%s,%s)""",
                    ("foreign-import", foreign, date(2026, 2, 4), "Materia ajena", 1, 25),
                )
                connection.commit()
                with self.assertRaises(ImportFailure):
                    run_import(import_conninfo, owner, reconciliation.records, dry_run=False)

                connection.execute("ALTER TABLE public.pomodoro_sessions DROP COLUMN updated_at")
                with self.assertRaises(MigrationError):
                    verify_schema(connection)
        finally:
            self._drop_database(import_conninfo)


if __name__ == "__main__":
    unittest.main()

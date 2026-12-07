import unittest
from pathlib import Path

from scripts.migrate import (
    MIGRATIONS_DIR,
    MigrationError,
    load_manifest,
    sha256_file,
    strip_transaction_wrapper,
)

ROOT = Path(__file__).resolve().parents[1]


class ManifestTests(unittest.TestCase):
    def test_manifest_lists_only_neon_migrations(self):
        migrations = load_manifest()
        versions = [migration.version for migration in migrations]
        self.assertEqual(versions, ["002_neon_baseline.sql"])

    def test_legacy_supabase_migration_is_excluded(self):
        self.assertTrue((MIGRATIONS_DIR / "001_pomodoro_sessions.sql").is_file())
        self.assertNotIn("001_pomodoro_sessions.sql",
                         [migration.version for migration in load_manifest()])

    def test_manifest_checksum_matches_file(self):
        for migration in load_manifest():
            self.assertEqual(migration.checksum, sha256_file(migration.path))

    def test_neon_sql_has_no_supabase_dependencies(self):
        sql = (MIGRATIONS_DIR / "002_neon_baseline.sql").read_text(encoding="utf-8")
        executable = "\n".join(line for line in sql.splitlines()
                               if not line.strip().startswith("--")).lower()
        for forbidden in ("auth.users", "auth.uid(", "row level security", "pgcrypto"):
            self.assertNotIn(forbidden, executable)


class TransactionWrapperTests(unittest.TestCase):
    def test_wrapper_is_stripped(self):
        body = strip_transaction_wrapper("begin;\nselect 1;\ncommit;\n", "x.sql")
        self.assertNotIn("begin;", body.lower())
        self.assertNotIn("commit;", body.lower())
        self.assertIn("select 1", body)

    def test_untracked_nested_commit_is_rejected(self):
        with self.assertRaises(MigrationError):
            strip_transaction_wrapper("begin;\nselect 1;\ncommit;\nselect 2;\ncommit;\n", "x.sql")

    def test_incomplete_wrapper_is_rejected(self):
        with self.assertRaises(MigrationError):
            strip_transaction_wrapper("begin;\nselect 1;\n", "x.sql")

    def test_sql_without_wrapper_is_returned_unchanged(self):
        self.assertEqual(strip_transaction_wrapper("select 1;\n", "x.sql"), "select 1;\n")


if __name__ == "__main__":
    unittest.main()

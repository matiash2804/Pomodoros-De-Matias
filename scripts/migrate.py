"""Apply the Neon migrations in order, transactionally and idempotently.

Usage (PowerShell):
    $env:DATABASE_URL_UNPOOLED = "<neon direct connection string>"
    python scripts/migrate.py --dry-run
    python scripts/migrate.py

The runner only knows about the migrations listed in ``migrations/neon.txt``.
``001_pomodoro_sessions.sql`` is the legacy Supabase migration and is
intentionally excluded.
"""
from __future__ import annotations

import argparse
import hashlib
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path

import psycopg

ROOT = Path(__file__).resolve().parents[1]
MIGRATIONS_DIR = ROOT / "migrations"
MANIFEST = MIGRATIONS_DIR / "neon.txt"
MIGRATIONS_TABLE = "public.schema_migrations"

EXPECTED_COLUMNS = {
    "id_estudio": ("text", "NO"),
    "user_id": ("uuid", "NO"),
    "fecha": ("date", "NO"),
    "materia": ("text", "NO"),
    "cantidad": ("integer", "NO"),
    "tiempo": ("integer", "NO"),
    "total_minutos": ("integer", "YES"),
    "created_at": ("timestamp with time zone", "NO"),
    "updated_at": ("timestamp with time zone", "NO"),
}
EXPECTED_INDEXES = {"pomodoro_sessions_user_fecha_idx", "pomodoro_sessions_user_materia_idx"}


class MigrationError(RuntimeError):
    pass


@dataclass(frozen=True, slots=True)
class Migration:
    version: str
    path: Path
    checksum: str


def sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def load_manifest(manifest: Path = MANIFEST) -> list[Migration]:
    if not manifest.is_file():
        raise MigrationError(f"No existe el manifiesto {manifest}")
    versions: list[str] = []
    for raw_line in manifest.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#"):
            continue
        versions.append(line)
    if not versions:
        raise MigrationError("El manifiesto de migraciones está vacío")
    if len(versions) != len(set(versions)):
        raise MigrationError("El manifiesto contiene migraciones repetidas")
    migrations: list[Migration] = []
    for version in versions:
        path = MIGRATIONS_DIR / version
        if not path.is_file():
            raise MigrationError(f"Falta el archivo de migración {version}")
        migrations.append(Migration(version, path, sha256_file(path)))
    return migrations


def strip_transaction_wrapper(sql: str, version: str) -> str:
    """Remove the leading BEGIN; / trailing COMMIT; so the runner can be atomic.

    Migration files keep their own wrapper so they can also be pasted into the
    Neon SQL editor or executed with psql. The runner strips exactly that
    wrapper (ignoring blank lines and ``--`` comments) and rejects any other
    top-level transaction control statement.
    """
    lines = sql.splitlines()

    def significant(line: str) -> bool:
        stripped = line.strip()
        return bool(stripped) and not stripped.startswith("--")

    significant_indexes = [index for index, line in enumerate(lines) if significant(line)]
    if not significant_indexes:
        return sql
    first, last = significant_indexes[0], significant_indexes[-1]
    begins = lines[first].strip().upper() == "BEGIN;"
    ends = lines[last].strip().upper() == "COMMIT;"
    if begins != ends:
        raise MigrationError(f"{version}: BEGIN/COMMIT incompletos")
    if not begins:
        return sql
    body_lines = lines[first + 1:last]
    for line in body_lines:
        if line.strip().upper() in {"COMMIT;", "ROLLBACK;"}:
            raise MigrationError(f"{version}: contiene control de transacción no soportado")
    return "\n".join(body_lines)


def _migrations_table_exists(connection: psycopg.Connection) -> bool:
    return connection.execute(
        "SELECT to_regclass(%s) IS NOT NULL", (MIGRATIONS_TABLE,)
    ).fetchone()[0]


def read_applied(connection: psycopg.Connection) -> dict[str, str]:
    if not _migrations_table_exists(connection):
        return {}
    rows = connection.execute(
        f"SELECT version, checksum FROM {MIGRATIONS_TABLE}"  # noqa: S608 - fixed table name
    ).fetchall()
    return {row[0]: row[1] for row in rows}


def ensure_migrations_table(connection: psycopg.Connection) -> None:
    connection.execute(
        f"""CREATE TABLE IF NOT EXISTS {MIGRATIONS_TABLE} (
                version text PRIMARY KEY,
                checksum text NOT NULL,
                applied_at timestamptz NOT NULL DEFAULT now()
            )"""
    )


def verify_schema(connection: psycopg.Connection) -> dict[str, object]:
    rows = connection.execute(
        """SELECT column_name, data_type, is_nullable
             FROM information_schema.columns
            WHERE table_schema = 'public' AND table_name = 'pomodoro_sessions'"""
    ).fetchall()
    if not rows:
        raise MigrationError("No existe public.pomodoro_sessions. Aplicá las migraciones primero.")
    found = {row[0]: (row[1], row[2]) for row in rows}
    problems: list[str] = []
    for column, (data_type, nullable) in EXPECTED_COLUMNS.items():
        if column not in found:
            problems.append(f"falta la columna {column}")
        elif found[column] != (data_type, nullable):
            problems.append(
                f"{column} es {found[column][0]} nullable={found[column][1]}, "
                f"se esperaba {data_type} nullable={nullable}"
            )
    indexes = {row[0] for row in connection.execute(
        """SELECT indexname FROM pg_indexes
            WHERE schemaname = 'public' AND tablename = 'pomodoro_sessions'"""
    ).fetchall()}
    for index in sorted(EXPECTED_INDEXES - indexes):
        problems.append(f"falta el índice {index}")
    if problems:
        raise MigrationError("Esquema incompatible: " + "; ".join(problems))
    return {"columns": sorted(found), "indexes": sorted(indexes)}


def apply_migrations(connection: psycopg.Connection, *, dry_run: bool = False,
                     migrations: list[Migration] | None = None) -> list[dict[str, str]]:
    migrations = migrations or load_manifest()
    applied = read_applied(connection)
    connection.commit()  # close the read-only implicit transaction
    results: list[dict[str, str]] = []

    if not dry_run:
        with connection.transaction():
            ensure_migrations_table(connection)

    for migration in migrations:
        if migration.version in applied:
            if applied[migration.version] != migration.checksum:
                raise MigrationError(
                    f"{migration.version} ya fue aplicada con otro checksum. "
                    "No se reaplica una migración modificada: creá una nueva migración incremental."
                )
            results.append({"version": migration.version, "status": "skipped",
                            "checksum": migration.checksum})
            continue
        if dry_run:
            results.append({"version": migration.version, "status": "pending",
                            "checksum": migration.checksum})
            continue
        body = strip_transaction_wrapper(migration.path.read_text(encoding="utf-8"),
                                         migration.version)
        with connection.transaction():
            connection.execute(body)
            connection.execute(
                f"INSERT INTO {MIGRATIONS_TABLE} (version, checksum) VALUES (%s, %s)",
                (migration.version, migration.checksum),
            )
        results.append({"version": migration.version, "status": "applied",
                        "checksum": migration.checksum})

    if not dry_run:
        verify_schema(connection)
    return results


def resolve_conninfo(dsn_env: str) -> str:
    dsn = os.getenv(dsn_env, "").strip()
    if dsn:
        return dsn
    if dsn_env == "DATABASE_URL_UNPOOLED":
        fallback = os.getenv("DATABASE_URL", "").strip()
        if fallback:
            print("AVISO: DATABASE_URL_UNPOOLED no está definida; se usa DATABASE_URL.",
                  file=sys.stderr)
            return fallback
    raise SystemExit(
        f"Falta la variable de entorno {dsn_env}. Usá la conexión directa de Neon "
        "(sin -pooler) para migraciones."
    )


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--dry-run", action="store_true", help="mostrar sin aplicar")
    parser.add_argument("--verify-only", action="store_true", help="solo validar el esquema")
    parser.add_argument("--dsn-env", default="DATABASE_URL_UNPOOLED",
                        help="variable de entorno con la cadena de conexión directa")
    args = parser.parse_args(argv)
    conninfo = resolve_conninfo(args.dsn_env)
    try:
        with psycopg.connect(conninfo, prepare_threshold=None) as connection:
            if args.verify_only:
                info = verify_schema(connection)
                print(f"OK esquema verificado: {len(info['columns'])} columnas, "
                      f"{len(info['indexes'])} índices.")
                return 0
            results = apply_migrations(connection, dry_run=args.dry_run)
    except (MigrationError, psycopg.Error) as exc:
        print(f"ERROR: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1
    for result in results:
        print(f"{result['status']:<8} {result['version']} sha256={result['checksum']}")
    if args.dry_run:
        print("Dry run: no se modificó la base de datos.")
    else:
        print("Migraciones aplicadas y esquema verificado.")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

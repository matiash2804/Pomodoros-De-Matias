"""Shared audit/reconciliation helpers for the historical Pomodoro data.

The local CSV and the generated SQL seed are *different snapshots of the same
history*, not independent records. This module parses both, validates them with
the same rules as the API and reconciles them by the stable ``id_estudio`` key
without ever deleting a legitimate record.

Nothing in this module writes to a database or to the source files.
"""
from __future__ import annotations

import csv
import hashlib
import io
import re
import uuid
from dataclasses import dataclass, field
from datetime import date, datetime
from pathlib import Path
from typing import Any, Iterable, Sequence

EXPORT_HEADERS = ["IDEstudio", "Fecha", "Materia", "Cantidad", "Tiempo", "Total minutos"]
REQUIRED_HEADERS = ("idestudio", "fecha", "materia", "cantidad", "tiempo", "totalminutos")
SEED_ROW = re.compile(
    r"\(\s*'((?:[^']|'')*)'\s*,\s*DATE\s+'(\d{4}-\d{2}-\d{2})'\s*,\s*"
    r"'((?:[^']|'')*)'\s*,\s*(\d+)\s*,\s*(\d+)\s*\)",
    re.IGNORECASE,
)


class HistoryError(ValueError):
    """Raised when a historical source cannot be parsed unambiguously."""


@dataclass(frozen=True, slots=True)
class Record:
    id_estudio: str
    fecha: date
    materia: str
    cantidad: int
    tiempo: int
    source: str
    user_id: str | None = None
    declared_total: int | None = None

    @property
    def total_minutos(self) -> int:
        return self.cantidad * self.tiempo

    @property
    def fingerprint(self) -> tuple[date, str, int, int]:
        return (self.fecha, self.materia, self.cantidad, self.tiempo)


@dataclass(slots=True)
class ParseResult:
    records: list[Record] = field(default_factory=list)
    rejected: list[dict[str, Any]] = field(default_factory=list)
    source: str = ""
    path: str = ""
    sha256: str = ""

    @property
    def ok(self) -> bool:
        return not self.rejected


@dataclass(slots=True)
class Reconciliation:
    records: list[Record]
    source_labels: list[str]
    duplicates_by_source: dict[str, int] = field(default_factory=dict)
    supplemental_by_source: dict[str, int] = field(default_factory=dict)
    conflicts: list[dict[str, Any]] = field(default_factory=list)
    content_collisions: list[dict[str, Any]] = field(default_factory=list)

    @property
    def has_conflicts(self) -> bool:
        return bool(self.conflicts)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def normalize_header(name: str) -> str:
    return re.sub(r"\s+", "", name or "").lower()


def parse_minutes(value: str) -> int:
    value = (value or "").strip()
    if re.fullmatch(r"\d{1,3}:\d{2}:\d{2}", value):
        hours, minutes, seconds = map(int, value.split(":"))
        if minutes > 59 or seconds > 59:
            raise HistoryError("duración horaria inválida")
        return hours * 60 + minutes + (1 if seconds >= 30 else 0)
    if re.fullmatch(r"\d+", value):
        return int(value)
    raise HistoryError("se esperaban minutos enteros o HH:MM:SS")


def parse_date(value: str) -> date:
    value = (value or "").strip()
    try:
        return date.fromisoformat(value)
    except ValueError:
        try:
            return datetime.strptime(value, "%d/%m/%Y").date()
        except ValueError as exc:
            raise HistoryError("fecha inválida") from exc


def _decode(raw: bytes) -> str:
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("cp1252")


def _validate_fields(identifier: str, session_date: date, subject: str,
                     quantity: int, duration: int, declared: int | None) -> None:
    if not identifier or len(identifier) > 80:
        raise HistoryError("ID vacío o demasiado largo")
    if len(subject) < 1 or len(subject) > 120:
        raise HistoryError("materia inválida")
    if quantity <= 0 or quantity > 100:
        raise HistoryError("cantidad fuera de rango")
    if duration <= 0 or duration > 600:
        raise HistoryError("duración fuera de rango")
    if quantity * duration > 60000:
        raise HistoryError("total fuera de rango")
    if declared is not None and declared != quantity * duration:
        raise HistoryError("el total no coincide con cantidad x duración")


def read_csv(path: Path, source: str) -> ParseResult:
    """Read an app CSV export or the original spreadsheet CSV."""
    raw = path.read_bytes()
    reader = csv.DictReader(io.StringIO(_decode(raw)))
    fields: dict[str, str] = {}
    for name in reader.fieldnames or []:
        fields.setdefault(normalize_header(name), name)
    for alias in ("tiempo(min)", "tiempoenminutos", "duracion"):
        if "tiempo" not in fields and alias in fields:
            fields["tiempo"] = fields[alias]
    missing = [name for name in REQUIRED_HEADERS if name not in fields]
    if missing:
        raise HistoryError(f"{path.name}: faltan encabezados {', '.join(missing)}")

    result = ParseResult(source=source, path=str(path), sha256=sha256_file(path))
    seen: set[str] = set()
    for line_number, row in enumerate(reader, start=2):
        identifier = ""
        try:
            identifier = str(row.get(fields["idestudio"], "") or "").strip()
            if not identifier:
                raise HistoryError("ID vacío")
            if identifier in seen:
                raise HistoryError("ID repetido en la misma fuente")
            session_date = parse_date(str(row.get(fields["fecha"], "") or ""))
            subject = str(row.get(fields["materia"], "") or "").strip()
            quantity = int(str(row.get(fields["cantidad"], "") or "").strip())
            duration = parse_minutes(str(row.get(fields["tiempo"], "") or ""))
            declared = parse_minutes(str(row.get(fields["totalminutos"], "") or ""))
            _validate_fields(identifier, session_date, subject, quantity, duration, declared)
            raw_owner = str(row.get(fields.get("user_id", ""), "") or "").strip() if "user_id" in fields else ""
            owner = str(uuid.UUID(raw_owner)) if raw_owner else None
            seen.add(identifier)
            result.records.append(Record(identifier, session_date, subject, quantity, duration,
                                         source, owner, declared))
        except (HistoryError, ValueError, TypeError) as exc:
            result.rejected.append({"line": line_number, "id": identifier, "reason": str(exc)})
    return result


def read_seed_sql(path: Path, source: str = "local_seed") -> ParseResult:
    """Parse the SQL seed produced by ``scripts/generate_seed_sql.py``.

    The parser is deliberately strict: it accepts only the generated VALUES
    layout and fails if any row in the VALUES block does not match. This avoids
    silently importing a truncated or manually edited seed.
    """
    text = path.read_text(encoding="utf-8")
    result = ParseResult(source=source, path=str(path), sha256=sha256_file(path))
    match = re.search(r"from\s*\(values\s*(.*?)\s*\)\s*as\s+seed", text, re.IGNORECASE | re.DOTALL)
    if not match:
        raise HistoryError(f"{path.name}: no se encontró el bloque VALUES del seed")
    block = match.group(1)
    values = re.findall(r"\([^()]*\)", block)
    if not values:
        raise HistoryError(f"{path.name}: el bloque VALUES está vacío")
    consumed = 0
    for raw_line in block.splitlines():
        line = raw_line.strip().rstrip(",").strip()
        if not line or line.startswith("--"):
            continue
        row = SEED_ROW.fullmatch(line)
        if not row:
            raise HistoryError(f"{path.name}: fila no reconocida en el seed")
        consumed += 1
        identifier = row.group(1).replace("''", "'").strip()
        subject = row.group(3).replace("''", "'").strip()
        quantity, duration = int(row.group(4)), int(row.group(5))
        try:
            _validate_fields(identifier, date.fromisoformat(row.group(2)), subject,
                             quantity, duration, None)
        except HistoryError as exc:
            raise HistoryError(f"{path.name}: registro inválido ({exc})") from exc
        result.records.append(Record(identifier, date.fromisoformat(row.group(2)), subject,
                                     quantity, duration, source))
    if consumed != len(values):
        raise HistoryError(f"{path.name}: se esperaban {len(values)} filas y se leyeron {consumed}")
    identifiers = [record.id_estudio for record in result.records]
    if len(identifiers) != len(set(identifiers)):
        raise HistoryError(f"{path.name}: IDs repetidos en el seed")
    return result


def summarize(records: Sequence[Record]) -> dict[str, Any]:
    if not records:
        return {"count": 0, "total_minutos": 0, "cycles": 0, "subjects": 0,
                "first_date": None, "last_date": None, "hours": 0, "remainder_minutes": 0}
    total = sum(record.total_minutos for record in records)
    dates = [record.fecha for record in records]
    return {
        "count": len(records),
        "total_minutos": total,
        "hours": total // 60,
        "remainder_minutes": total % 60,
        "cycles": sum(record.cantidad for record in records),
        "subjects": len({record.materia for record in records}),
        "first_date": min(dates).isoformat(),
        "last_date": max(dates).isoformat(),
    }


def reconcile(sources: Sequence[tuple[str, Sequence[Record]]]) -> Reconciliation:
    """Merge sources by ``id_estudio``; earlier sources win.

    The first source is the most authoritative one (a production export when
    available). Rows that only exist in a secondary source are kept, because
    they represent legitimate history that the primary source may not cover.
    Identical content with *different* IDs is reported but never merged: two
    identical Pomodoros on the same day are a legitimate use case.
    """
    if not sources:
        raise HistoryError("no hay fuentes para reconciliar")
    by_id: dict[str, Record] = {}
    ids_by_fingerprint: dict[tuple[date, str, int, int], dict[str, set[str]]] = {}
    labels: list[str] = []
    duplicates: dict[str, int] = {}
    supplemental: dict[str, int] = {}
    conflicts: list[dict[str, Any]] = []

    for label, records in sources:
        if label in labels:
            raise HistoryError(f"fuente duplicada: {label}")
        labels.append(label)
        duplicates.setdefault(label, 0)
        supplemental.setdefault(label, 0)
        seen: set[str] = set()
        for record in records:
            if record.id_estudio in seen:
                raise HistoryError(f"{label}: ID repetido {record.id_estudio}")
            seen.add(record.id_estudio)
            ids_by_fingerprint.setdefault(record.fingerprint, {}).setdefault(label, set()).add(record.id_estudio)
            existing = by_id.get(record.id_estudio)
            if existing is None:
                by_id[record.id_estudio] = record
                if label != labels[0]:
                    supplemental[label] += 1
            elif existing.fingerprint == record.fingerprint:
                duplicates[label] += 1
            else:
                by_id[record.id_estudio] = existing
                if len(conflicts) < 200:
                    conflicts.append({
                        "id_estudio": record.id_estudio,
                        "kept_source": existing.source,
                        "discarded_source": record.source,
                        "kept": _fingerprint_dict(existing),
                        "discarded": _fingerprint_dict(record),
                    })
    # A content collision means: identical content (date, subject, cycles,
    # duration) under *different* IDs in two sources. It may be a duplicated
    # import or two legitimate identical Pomodoros, so it is reported for
    # review and never merged.
    collisions: list[dict[str, Any]] = []
    for fingerprint in sorted(ids_by_fingerprint, key=lambda item: (item[0], item[1], item[2], item[3])):
        per_source = ids_by_fingerprint[fingerprint]
        labels_here = [label for label in labels if label in per_source]
        distinct_ids = set().union(*(per_source[label] for label in labels_here))
        shared_by_all = set.intersection(*(per_source[label] for label in labels_here)) if labels_here else set()
        if len(labels_here) > 1 and distinct_ids != shared_by_all:
            collisions.append({
                "session": {
                    "fecha": fingerprint[0].isoformat(), "materia": fingerprint[1],
                    "cantidad": fingerprint[2], "tiempo": fingerprint[3],
                },
                "ids_by_source": {label: sorted(per_source[label]) for label in labels_here},
            })

    records = sorted(by_id.values(), key=lambda record: (record.fecha, record.id_estudio))
    return Reconciliation(records=records, source_labels=labels,
                          duplicates_by_source=duplicates,
                          supplemental_by_source=supplemental,
                          conflicts=conflicts,
                          content_collisions=collisions)


def _fingerprint_dict(record: Record) -> dict[str, Any]:
    return {"fecha": record.fecha.isoformat(), "materia": record.materia,
            "cantidad": record.cantidad, "tiempo": record.tiempo,
            "total_minutos": record.total_minutos}

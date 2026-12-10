"""Load a KBO Open Data full snapshot into SQLite (thesis 4.1).

Each CSV becomes one table, unchanged, so the relational structure of the register
is preserved. All values are stored as text: identifiers such as NaceCode or
JuridicalForm carry leading zeros that a numeric type would destroy. Empty
fields are stored as NULL.
"""

from __future__ import annotations

import csv
import sqlite3
from pathlib import Path

KBO_FILES: dict[str, str] = {
    "enterprise": "enterprise.csv",
    "establishment": "establishment.csv",
    "branch": "branch.csv",
    "denomination": "denomination.csv",
    "address": "address.csv",
    "contact": "contact.csv",
    "activity": "activity.csv",
    "code": "code.csv",
}

# meta.csv holds the extract number and snapshot date. It is loaded when present,
# so `population` can tell which snapshot it is working on.
META_FILE = "meta.csv"

INDEXES: tuple[str, ...] = (
    "CREATE INDEX IF NOT EXISTS idx_enterprise_number ON enterprise(EnterpriseNumber)",
    "CREATE INDEX IF NOT EXISTS idx_establishment_enterprise ON establishment(EnterpriseNumber)",
    "CREATE INDEX IF NOT EXISTS idx_establishment_number ON establishment(EstablishmentNumber)",
    "CREATE INDEX IF NOT EXISTS idx_branch_enterprise ON branch(EnterpriseNumber)",
    "CREATE INDEX IF NOT EXISTS idx_denomination_entity ON denomination(EntityNumber)",
    "CREATE INDEX IF NOT EXISTS idx_address_entity ON address(EntityNumber)",
    "CREATE INDEX IF NOT EXISTS idx_contact_entity ON contact(EntityNumber)",
    "CREATE INDEX IF NOT EXISTS idx_activity_entity ON activity(EntityNumber)",
    "CREATE INDEX IF NOT EXISTS idx_code_lookup ON code(Category, Code, Language)",
)

BATCH_SIZE = 100_000


def _quote(identifier: str) -> str:
    return '"' + identifier.replace('"', '""') + '"'


def load_table(conn: sqlite3.Connection, table: str, csv_path: Path) -> int:
    """(Re)create `table` from `csv_path` and return the number of rows loaded."""
    with csv_path.open(newline="", encoding="utf-8-sig") as fh:
        reader = csv.reader(fh)
        header = next(reader)
        columns = ", ".join(f"{_quote(col)} TEXT" for col in header)
        placeholders = ", ".join("?" for _ in header)

        conn.execute(f"DROP TABLE IF EXISTS {_quote(table)}")
        conn.execute(f"CREATE TABLE {_quote(table)} ({columns})")
        insert = f"INSERT INTO {_quote(table)} VALUES ({placeholders})"

        batch: list[list[str | None]] = []
        n_rows = 0
        for row in reader:
            batch.append([value if value != "" else None for value in row])
            if len(batch) >= BATCH_SIZE:
                conn.executemany(insert, batch)
                n_rows += len(batch)
                batch.clear()
        if batch:
            conn.executemany(insert, batch)
            n_rows += len(batch)
    conn.commit()
    return n_rows


def load_snapshot(snapshot_dir: Path, db_path: Path) -> dict[str, int]:
    """Load every KBO file in `snapshot_dir` into `db_path`. Returns row counts."""
    missing = [name for name in KBO_FILES.values() if not (snapshot_dir / name).exists()]
    if missing:
        raise FileNotFoundError(f"Missing KBO files in {snapshot_dir}: {', '.join(missing)}")

    db_path.parent.mkdir(parents=True, exist_ok=True)
    counts: dict[str, int] = {}
    with sqlite3.connect(db_path) as conn:
        conn.execute("PRAGMA journal_mode = WAL")
        conn.execute("PRAGMA synchronous = OFF")
        for table, filename in KBO_FILES.items():
            counts[table] = load_table(conn, table, snapshot_dir / filename)
        if (snapshot_dir / META_FILE).exists():
            counts["meta"] = load_table(conn, "meta", snapshot_dir / META_FILE)
        for statement in INDEXES:
            conn.execute(statement)
        conn.commit()
    return counts


def snapshot_info(conn: sqlite3.Connection) -> dict[str, str]:
    """Return the snapshot metadata (ExtractNumber, SnapshotDate, ...), empty if unknown."""
    try:
        return dict(conn.execute("SELECT Variable, Value FROM meta").fetchall())
    except sqlite3.OperationalError:
        return {}

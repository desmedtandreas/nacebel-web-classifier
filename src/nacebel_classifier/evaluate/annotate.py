"""Pooled assessment: candidate lists, annotation sheets and their import (thesis 6.1.3, 6.2.3).

Per enterprise a short list is shown instead of the full catalogue of 977 subclasses:

- the registered VAT main code,
- the artefact's five highest-ranked subclasses,
- two codes drawn at random from sections not otherwise on the list (attention check),

deduplicated and shuffled, without saying where each candidate came from. The origin is
kept in ``eval_candidate`` and never exported. The LLM summary is not shown either, so
the assessment uses the same evidence the summariser received. A full catalogue sheet is
included; assessors record whether they used it.
"""

from __future__ import annotations

import random
import sqlite3
from pathlib import Path

from nacebel_classifier.config import EvaluateConfig

SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_candidate (
    enterprise_number TEXT, code TEXT, position INTEGER,
    from_register INTEGER, artefact_rank INTEGER, is_random INTEGER,
    PRIMARY KEY (enterprise_number, code));
CREATE TABLE IF NOT EXISTS eval_annotation (
    assessor TEXT, enterprise_number TEXT, code TEXT, insufficient INTEGER, used_catalogue INTEGER,
    PRIMARY KEY (assessor, enterprise_number));
"""

ANNOTATION_COLUMNS = ("chosen_code", "insufficient_information", "used_catalogue")


def build_candidates(conn: sqlite3.Connection, cfg: EvaluateConfig) -> int:
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM eval_candidate")
    section_of = dict(conn.execute("SELECT code, section FROM nace_anchor WHERE level = 'subclass'"))
    by_section: dict[str, list[str]] = {}
    for code, section in sorted(section_of.items()):
        by_section.setdefault(section, []).append(code)

    sample = conn.execute(
        "SELECT d.enterprise_number, f.reference_code FROM eval_draw d "
        "JOIN eval_frame f ON f.enterprise_number = d.enterprise_number "
        "WHERE d.status = 'in_sample' ORDER BY d.enterprise_number"
    ).fetchall()
    rows = []
    for number, registered in sample:
        rng = random.Random(f"{cfg.sample_seed}-{number}")
        origin: dict[str, dict[str, int | None]] = {registered: {"register": 1, "rank": None, "random": 0}}
        for rank, code in conn.execute(
            "SELECT rank, code FROM classification WHERE enterprise_number = ? AND level = 'subclass' ORDER BY rank",
            (number,),
        ):
            origin.setdefault(code, {"register": 0, "rank": None, "random": 0})["rank"] = rank
        used_sections = {section_of.get(code) for code in origin}
        free_sections = sorted(s for s in by_section if s not in used_sections)
        for section in rng.sample(free_sections, min(cfg.random_codes_per_list, len(free_sections))):
            origin[rng.choice(by_section[section])] = {"register": 0, "rank": None, "random": 1}

        codes = list(origin)
        rng.shuffle(codes)
        rows += [
            (number, code, pos, origin[code]["register"], origin[code]["rank"], origin[code]["random"])
            for pos, code in enumerate(codes, start=1)
        ]
    conn.executemany("INSERT INTO eval_candidate VALUES (?, ?, ?, ?, ?, ?)", rows)
    conn.commit()
    return len(sample)


def export_sheet(conn: sqlite3.Connection, path: Path) -> int:
    """One Excel file per assessor: an 'Annotate' sheet and a 'Catalogue' sheet."""
    from openpyxl import Workbook
    from openpyxl.styles import Font

    heading = dict(conn.execute("SELECT code, heading FROM nace_anchor WHERE level = 'subclass'"))
    pages = conn.execute(
        "SELECT d.enterprise_number, c.url, p.title, p.meta_description FROM eval_draw d "
        "JOIN link_confirmation c ON c.enterprise_number = d.enterprise_number "
        "JOIN page_content p ON p.enterprise_number = d.enterprise_number "
        "WHERE d.status = 'in_sample' ORDER BY d.enterprise_number"
    ).fetchall()

    wb = Workbook()
    ws = wb.active
    ws.title = "Annotate"
    max_candidates = conn.execute(
        "SELECT MAX(n) FROM (SELECT COUNT(*) AS n FROM eval_candidate GROUP BY enterprise_number)"
    ).fetchone()[0] or 0
    header = ["enterprise_number", "url", "title", "meta_description"]
    header += [f"candidate_{i}" for i in range(1, max_candidates + 1)] + list(ANNOTATION_COLUMNS)
    ws.append(header)
    for cell in ws[1]:
        cell.font = Font(bold=True)
    for number, url, title, meta in pages:
        codes = [r[0] for r in conn.execute(
            "SELECT code FROM eval_candidate WHERE enterprise_number = ? ORDER BY position", (number,))]
        candidates = [f"{c} {heading.get(c, '')}" for c in codes]
        ws.append([number, url, title, meta, *candidates, *[None] * (max_candidates - len(codes)), None, None, None])

    cat = wb.create_sheet("Catalogue")
    cat.append(["code", "heading", "description"])
    for row in conn.execute("SELECT code, heading, text FROM nace_anchor WHERE level = 'subclass' ORDER BY code"):
        cat.append(list(row))
    wb.save(path)
    return len(pages)


def import_sheet(conn: sqlite3.Connection, path: Path, assessor: str) -> int:
    """Read a filled-in 'Annotate' sheet. chosen_code may be written with or without dots."""
    from openpyxl import load_workbook

    conn.executescript(SCHEMA)
    ws = load_workbook(path, read_only=True)["Annotate"]
    rows = ws.iter_rows(values_only=True)
    header = list(next(rows))
    col = {name: header.index(name) for name in ("enterprise_number", *ANNOTATION_COLUMNS)}
    truthy = {"1", "true", "ja", "yes", "x", "waar"}
    records = []
    for row in rows:
        number = row[col["enterprise_number"]]
        if not number:
            continue
        code = str(row[col["chosen_code"]] or "").replace(".", "").strip() or None
        if code and code.isdigit():
            code = code.zfill(5)                    # Excel drops the leading zero of 01110
        insufficient = str(row[col["insufficient_information"]] or "").strip().lower() in truthy
        catalogue = str(row[col["used_catalogue"]] or "").strip().lower() in truthy
        if code or insufficient:
            records.append((assessor, number, None if insufficient else code, int(insufficient), int(catalogue)))
    conn.executemany("INSERT OR REPLACE INTO eval_annotation VALUES (?, ?, ?, ?, ?)", records)
    conn.commit()
    return len(records)

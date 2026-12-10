"""NACEBEL 2025 anchor texts at all five levels (thesis 5.4.2.1, 5.5.2.1, 5.5.4.1).

- Sections, divisions, groups and classes (the four NACE Rev. 2.1 levels) use the
  official English explanatory notes, exported from ShowVoc as Excel.
- Subclasses (the Belgian fifth digit) have no official English text and are taken
  in Dutch from Statbel's provisional NACEBEL 2025 explanatory notes (PDF), so that
  no machine translation enters the pipeline.

An anchor is the heading followed by what the code *includes* (and *also includes*).
Exclusions and implementation rules are left out: they name other activities and
would pull the anchor towards exactly the codes it is meant to exclude.

Codes are stored without dots, as in KBO activity.csv: "A", "01", "011", "0111", "01110".
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from pathlib import Path

LEVELS = ("section", "division", "group", "class", "subclass")
_LEVEL_BY_EXCEL = {"1": "section", "2": "division", "3": "group", "4": "class"}

# PyMuPDF decodes some ligature glyphs of the Statbel PDF to wrong code points.
_GLYPH_FIXES = {
    "ঞ": "ti", "ࢼ": "ti", "\x82": "tt", "hee[": "heeft",
    "ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl",
    "焁": "", "\xa0": " ", "‐": "-", "–": "-",
}


@dataclass(frozen=True)
class Anchor:
    level: str
    code: str          # without dots
    section: str
    heading: str
    text: str          # what gets embedded
    language: str


def _clean(text: str | None) -> str:
    text = text or ""
    for bad, good in _GLYPH_FIXES.items():
        text = text.replace(bad, good)
    text = re.sub(r"[•▪●◦]\s*", "", text)
    return re.sub(r"\s+", " ", text).strip()


def _compact(code: str) -> str:
    return code.replace(".", "").strip()


# --- levels 1-4: ShowVoc / Eurostat Excel ----------------------------------------
def anchors_from_showvoc(xlsx_path: Path) -> list[Anchor]:
    from openpyxl import load_workbook

    sheet = load_workbook(xlsx_path, read_only=True).worksheets[0]
    rows = sheet.iter_rows(values_only=True)
    header = [str(h).strip() for h in next(rows)]
    col = {name: header.index(name) for name in ("Level", "Section", "Code", "Heading", "Includes", "Includes_also")}

    anchors = []
    for row in rows:
        level = _LEVEL_BY_EXCEL.get(str(row[col["Level"]]).strip())
        if level is None:
            continue
        heading = _clean(row[col["Heading"]])
        if level == "section":
            heading = heading.capitalize()            # sections are written in capitals
        body = " ".join(_clean(row[col[c]]) for c in ("Includes", "Includes_also") if row[col[c]])
        anchors.append(Anchor(
            level, _compact(str(row[col["Code"]])), str(row[col["Section"]]).strip(), heading,
            f"{heading}. {body}".strip() if body else heading, "en",
        ))
    return anchors


# --- level 5: Statbel NACEBEL 2025 PDF -----------------------------------------
_SUBCLASS = re.compile(r"^\s*(\d{2}\.\d{3})\s+(\S.*)$")
_OTHER_CODE = re.compile(r"^\s*(?:\d{2}\.\d{1,2}\s+\S|\d{2}\s{2,}[A-Z]|[A-U]\s{2,}[A-Z])")
_FOOTER = re.compile(r"^\s*(NACEBEL 2025 - Beta.*|\d{1,3})\s*$")
# "D?" because the PDF occasionally loses the first letter of a line ("eze subklasse ...").
_STOP = re.compile(r"^\s*(D?eze\s+(sub)?klasse\s+omvat\s+(niet|geen)|IMPLEMENTATIEREGEL)", re.IGNORECASE)


def subclass_blocks(pdf_path: Path) -> dict[str, tuple[str, str]]:
    """{subclass code with dot: (heading, inclusion text)} from the Statbel PDF."""
    import pymupdf

    lines: list[str] = []
    with pymupdf.open(pdf_path) as doc:
        for page in doc:
            lines += page.get_text(sort=True).splitlines()

    blocks: dict[str, tuple[str, list[str]]] = {}
    current: str | None = None
    stopped = False
    for raw in lines:
        if _FOOTER.match(raw):
            continue
        match = _SUBCLASS.match(raw)
        if match:
            current, stopped = match.group(1), False
            blocks[current] = (match.group(2), [])
            continue
        if _OTHER_CODE.match(raw):
            current = None
            continue
        if current is None or stopped:
            continue
        if _STOP.match(raw.replace("\xa0", " ")):
            stopped = True                             # exclusions and rules are left out
            continue
        blocks[current][1].append(raw)
    return {code: (_clean(head), _clean(" ".join(body))) for code, (head, body) in blocks.items()}


def anchors_from_statbel(pdf_path: Path, section_of_division: dict[str, str]) -> list[Anchor]:
    anchors = []
    for code, (heading, body) in subclass_blocks(pdf_path).items():
        compact = _compact(code)
        anchors.append(Anchor(
            "subclass", compact, section_of_division.get(compact[:2], ""), heading,
            f"{heading}. {body}".strip() if body else heading, "nl",
        ))
    return anchors


# --- build and store ------------------------------------------------------------
def build_anchors(showvoc_xlsx: Path, statbel_pdf: Path) -> list[Anchor]:
    upper = anchors_from_showvoc(showvoc_xlsx)
    section_of_division = {a.code: a.section for a in upper if a.level == "division"}
    return upper + anchors_from_statbel(statbel_pdf, section_of_division)


def store_anchors(conn: sqlite3.Connection, anchors: list[Anchor]) -> dict[str, int]:
    conn.execute("DROP TABLE IF EXISTS nace_anchor")
    conn.execute(
        "CREATE TABLE nace_anchor (level TEXT, code TEXT, section TEXT, heading TEXT, text TEXT, "
        "language TEXT, PRIMARY KEY (level, code))"
    )
    conn.executemany(
        "INSERT INTO nace_anchor VALUES (?, ?, ?, ?, ?, ?)",
        [(a.level, a.code, a.section, a.heading, a.text, a.language) for a in anchors],
    )
    conn.commit()
    return {level: sum(1 for a in anchors if a.level == level) for level in LEVELS}

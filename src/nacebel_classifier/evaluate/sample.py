"""Evaluation frame and stratified sample (thesis 6.1.4, 6.2.1, 6.2.2).

Frame: enterprises of the study population with a confirmed website, a homepage that
yielded text, and exactly one VAT main activity in NACEBEL 2025 (59,696 in the thesis).

Sample: per NACEBEL section, min(15, N_h) enterprises drawn at random under a seed, with
an ordered reserve from the same shuffle. When summarisation returns the fallback, the
enterprise is replaced by the next reserve in the same section, so the draw stays random
within the section. Every failure and replacement is recorded.
"""

from __future__ import annotations

import random
import sqlite3
from collections import defaultdict

from nacebel_classifier.config import EvaluateConfig

SCHEMA = """
CREATE TABLE IF NOT EXISTS eval_frame (enterprise_number TEXT PRIMARY KEY, section TEXT, reference_code TEXT);
CREATE TABLE IF NOT EXISTS eval_draw (
    enterprise_number TEXT PRIMARY KEY, section TEXT, draw_order INTEGER,
    role TEXT,            -- 'sample' or 'reserve'
    status TEXT           -- 'pending', 'in_sample', 'replaced', 'unused'
);
"""


def build_frame(conn: sqlite3.Connection) -> dict[str, int]:
    """(Re)create ``eval_frame`` and return N_h per section."""
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM eval_frame")
    conn.execute(
        """
        INSERT INTO eval_frame
        SELECT r.enterprise_number, a.section, r.nace_code
        FROM reference_label r
        JOIN link_confirmation c ON c.enterprise_number = r.enterprise_number
        JOIN page_content p ON p.enterprise_number = r.enterprise_number AND p.text IS NOT NULL
        JOIN nace_anchor a ON a.level = 'subclass' AND a.code = r.nace_code
        """
    )
    conn.commit()
    return dict(conn.execute("SELECT section, COUNT(*) FROM eval_frame GROUP BY section").fetchall())


def draw(conn: sqlite3.Connection, cfg: EvaluateConfig) -> dict[str, int]:
    """Shuffle each section under the seed; the first min(per_section, N_h) form the sample,
    the rest the ordered reserve. Returns the sample size per section."""
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM eval_draw")
    by_section: dict[str, list[str]] = defaultdict(list)
    for number, section in conn.execute("SELECT enterprise_number, section FROM eval_frame ORDER BY enterprise_number"):
        by_section[section].append(number)

    rng = random.Random(cfg.sample_seed)
    rows, sizes = [], {}
    for section in sorted(by_section):
        members = by_section[section]
        rng.shuffle(members)
        take = min(cfg.per_section, len(members))
        sizes[section] = take
        for order, number in enumerate(members):
            role = "sample" if order < take else "reserve"
            rows.append((number, section, order, role, "pending" if role == "sample" else "unused"))
    conn.executemany("INSERT INTO eval_draw VALUES (?, ?, ?, ?, ?)", rows)
    conn.commit()
    return sizes


def fill_sample(conn: sqlite3.Connection, summarize) -> dict[str, int]:
    """Summarise the sample and replace fallbacks from the reserve.

    `summarize(conn, numbers)` must write rows to the ``summary`` table (the summarisation
    step's own function). Returns the final sample size per section; a section that runs
    out of reserves ends smaller than its target.
    """
    while True:
        pending = [r[0] for r in conn.execute(
            "SELECT enterprise_number FROM eval_draw WHERE status = 'pending' ORDER BY section, draw_order")]
        if not pending:
            break
        summarize(conn, pending)
        outcomes = dict(conn.execute(
            f"SELECT enterprise_number, outcome FROM summary WHERE enterprise_number IN ({','.join('?' * len(pending))})",
            pending,
        ).fetchall())
        for number in pending:
            if outcomes.get(number) == "valid":
                conn.execute("UPDATE eval_draw SET status = 'in_sample' WHERE enterprise_number = ?", (number,))
                continue
            conn.execute("UPDATE eval_draw SET status = 'replaced' WHERE enterprise_number = ?", (number,))
            section = conn.execute("SELECT section FROM eval_draw WHERE enterprise_number = ?", (number,)).fetchone()[0]
            nxt = conn.execute(
                "SELECT enterprise_number FROM eval_draw WHERE section = ? AND status = 'unused' "
                "ORDER BY draw_order LIMIT 1", (section,)
            ).fetchone()
            if nxt:
                conn.execute("UPDATE eval_draw SET status = 'pending' WHERE enterprise_number = ?", nxt)
        conn.commit()
    return dict(conn.execute(
        "SELECT section, COUNT(*) FROM eval_draw WHERE status = 'in_sample' GROUP BY section").fetchall())

import sqlite3
from pathlib import Path

import numpy as np
import pymupdf
from openpyxl import Workbook

from nacebel_classifier.classify.nearest import classify_all, top_k
from nacebel_classifier.embed.anchors import _clean, build_anchors, store_anchors
from nacebel_classifier.embed.encode import (
    embed_anchors,
    embed_summaries,
    l2_normalize,
    load,
)


def _showvoc(path: Path) -> None:
    wb = Workbook()
    ws = wb.active
    ws.append(["ID", "Level", "Section", "Code", "Heading", "Implementation_Rule", "Includes", "Includes_also", "Excludes"])
    ws.append(["10", "1", "R", "R", "HUMAN HEALTH AND SOCIAL WORK ACTIVITIES", "", "This section includes health care.", "", ""])
    ws.append(["20", "2", "R", "86", "Human health activities", "", "This division includes:\n- hospitals", "", "This division excludes: x"])
    ws.append(["30", "3", "R", "86.2", "Medical and dental practice activities", "", "", "", ""])
    ws.append(["40", "4", "R", "86.23", "Dental practice care activities", "", "This class includes:\n- dentistry", "This class also includes:\n- orthodontics", "This class excludes: dental labs"])
    wb.save(path)


def _statbel(path: Path) -> None:
    doc = pymupdf.open()
    page = doc.new_page()
    lines = [
        (40, "86.23      Tandartspraktijken"),
        (60, "86.230     Activiteiten van tandartspraktijken"),
        (80, "Deze subklasse omvat:"),
        (80, "- de tandartspraktijken van algemene aard; activiteiten in de mondzorg"),
        (80, "Deze subklasse omvat niet:"),
        (80, "- tandtechnische laboratoria, zie 32.50"),
        (40, "NACEBEL 2025 - Beta V.01                                   7"),
    ]
    for y, (x, text) in enumerate(lines, start=1):
        page.insert_text((x, 60 + 20 * y), text, fontsize=9)
    doc.save(path)


def test_anchor_texts(tmp_path: Path) -> None:
    _showvoc(tmp_path / "nace.xlsx")
    _statbel(tmp_path / "nacebel.pdf")
    anchors = {(a.level, a.code): a for a in build_anchors(tmp_path / "nace.xlsx", tmp_path / "nacebel.pdf")}

    assert anchors[("section", "R")].heading == "Human health and social work activities"
    assert "excludes" not in anchors[("division", "86")].text
    assert anchors[("class", "8623")].text.startswith("Dental practice care activities. This class includes")
    assert "orthodontics" in anchors[("class", "8623")].text

    sub = anchors[("subclass", "86230")]
    assert (sub.section, sub.language) == ("R", "nl")
    assert "activiteiten in de mondzorg" in sub.text
    assert "laboratoria" not in sub.text and "NACEBEL" not in sub.text


def test_broken_pdf_glyphs_are_repaired() -> None:
    # how PyMuPDF decodes the ligatures of the Statbel PDF
    assert _clean("Deze sec\u099ee hee[ betrekking op ac\u08bcviteiten") == "Deze sectie heeft betrekking op activiteiten"
    assert _clean("zonnebloempi\x82en, gedi\ufb00eren\u099eeerde") == "zonnebloempitten, gedifferentieerde"


def test_top_k_is_sorted_cosine() -> None:
    anchors = l2_normalize(np.array([[1, 0], [0, 1], [1, 1]], dtype=np.float32))
    company = l2_normalize(np.array([[1, 0.1]], dtype=np.float32))
    idx, sim = top_k(company, anchors, 3)
    assert idx.tolist() == [[0, 2, 1]]
    assert np.all(np.diff(sim) <= 0) and np.isclose(sim[0, 0], company[0] @ anchors[0])


class KeywordEncoder:
    """Fake encoder: one dimension per keyword, so similarity is keyword overlap."""

    name = "fake"
    words = ("dent", "hospital", "health", "bread")

    def encode(self, texts):
        return np.array([[t.lower().count(w) + 0.01 for w in self.words] for t in texts], dtype=np.float32)


def test_embed_and_classify_flat_per_level(tmp_path: Path) -> None:
    _showvoc(tmp_path / "nace.xlsx")
    _statbel(tmp_path / "nacebel.pdf")
    conn = sqlite3.connect(tmp_path / "kbo.db")
    store_anchors(conn, build_anchors(tmp_path / "nace.xlsx", tmp_path / "nacebel.pdf"))
    conn.execute("CREATE TABLE summary (enterprise_number TEXT, outcome TEXT, summary TEXT)")
    conn.executemany("INSERT INTO summary VALUES (?, ?, ?)", [
        ("A", "valid", "Provides general dentistry and dental care to patients."),
        ("B", "insufficient_information", "Insufficient information. REASON: too_short"),
    ])

    assert embed_anchors(conn, KeywordEncoder())["subclass"] == 1
    assert embed_summaries(conn, KeywordEncoder()) == 1          # only the valid summary
    assert embed_summaries(conn, KeywordEncoder()) == 0          # resumable
    ids, vectors = load(conn, "summary")
    assert ids == ["A"] and np.allclose(np.linalg.norm(vectors, axis=1), 1)

    assert classify_all(conn, k=5) == 1
    best = dict(conn.execute("SELECT level, code FROM classification WHERE rank = 1").fetchall())
    assert best == {"section": "R", "division": "86", "group": "862", "class": "8623", "subclass": "86230"}

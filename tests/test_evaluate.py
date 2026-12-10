import sqlite3
from dataclasses import replace
from pathlib import Path

import pytest
from openpyxl import load_workbook

from nacebel_classifier.config import EvaluateConfig
from nacebel_classifier.evaluate import annotate, sample
from nacebel_classifier.evaluate.report import build_report
from nacebel_classifier.evaluate.stats import (
    cohen_kappa,
    kappa_interval,
    mcnemar,
    stratified_proportion,
)


# --- statistics, checked against the thesis ------------------------------------------
@pytest.mark.parametrize(
    ("po", "kappa", "low", "high"),
    [(0.619, 0.615, 0.558, 0.672), (0.731, 0.721, 0.668, 0.774), (0.794, 0.780, 0.730, 0.830)],
)
def test_kappa_interval_reproduces_table_6_2(po: float, kappa: float, low: float, high: float) -> None:
    pe = (po - kappa) / (1 - kappa)
    k, lo, hi = kappa_interval(po, pe, 286)
    assert (round(k, 3), round(lo, 3), round(hi, 3)) == (kappa, low, high)


def test_kappa_from_labels() -> None:
    k = cohen_kappa(["a", "a", "b", "b"], ["a", "a", "b", "a"])
    assert k.observed == 0.75 and round(k.kappa, 3) == 0.5


def test_mcnemar_reproduces_table_6_8() -> None:
    first = [True] * 60 + [False] * 73 + [True] * 35 + [False] * 118      # artefact matches
    second = [False] * 60 + [True] * 73 + [True] * 35 + [False] * 118     # register matches
    m = mcnemar(first, second)
    assert (m.b, m.c, round(m.chi2, 2), round(m.p_value, 3)) == (60, 73, 1.08, 0.298)


def test_stratified_proportion() -> None:
    est = stratified_proportion({"A": [True, False], "B": [True, True]}, {"A": 100, "B": 300})
    assert est.value == pytest.approx(0.25 * 0.5 + 0.75 * 1.0)
    full = stratified_proportion({"A": [True, False]}, {"A": 2})          # whole stratum sampled
    assert full.ci_low == full.ci_high == 0.5


# --- the evaluation workflow on a tiny register ----------------------------------------
SUBCLASSES = {"62100": "K", "62200": "K", "86230": "R", "47110": "G", "01110": "A", "10710": "C",
              "55100": "I", "68100": "L"}


def _db(path: Path) -> sqlite3.Connection:
    conn = sqlite3.connect(path)
    conn.executescript("""
        CREATE TABLE population (enterprise_number TEXT);
        CREATE TABLE reference_label (enterprise_number TEXT, nace_code TEXT);
        CREATE TABLE link_confirmation (enterprise_number TEXT, url TEXT);
        CREATE TABLE page_content (enterprise_number TEXT, text TEXT, title TEXT, meta_description TEXT);
        CREATE TABLE nace_anchor (level TEXT, code TEXT, section TEXT, heading TEXT, text TEXT, language TEXT);
        CREATE TABLE classification (enterprise_number TEXT, level TEXT, rank INTEGER, code TEXT, similarity REAL);
        CREATE TABLE activity (EntityNumber TEXT, ActivityGroup TEXT, NaceVersion TEXT, NaceCode TEXT, Classification TEXT);
        CREATE TABLE establishment (EstablishmentNumber TEXT, EnterpriseNumber TEXT);
        CREATE TABLE summary (enterprise_number TEXT PRIMARY KEY, outcome TEXT);
    """)
    conn.executemany("INSERT INTO nace_anchor VALUES ('subclass', ?, ?, ?, '', 'nl')",
                     [(c, s, f"heading {c}") for c, s in SUBCLASSES.items()])
    for i in range(30):                                   # 20 IT companies, 10 dentists
        n, code = (f"IT{i:02d}", "62100") if i < 20 else (f"DE{i:02d}", "86230")
        conn.execute("INSERT INTO population VALUES (?)", (n,))
        conn.execute("INSERT INTO reference_label VALUES (?, ?)", (n, code))
        conn.execute("INSERT INTO link_confirmation VALUES (?, ?)", (n, f"https://{n.lower()}.be/"))
        conn.execute("INSERT INTO page_content VALUES (?, 'tekst', 'Titel', NULL)", (n,))
        conn.execute("INSERT INTO activity VALUES (?, '001', '2025', ?, 'MAIN')", (n, code))
        conn.execute("INSERT INTO activity VALUES (?, '006', '2025', ?, 'MAIN')", (n, "62200" if i % 2 else code))
        best = "62200" if code == "62100" and i % 3 == 0 else code
        for level, codes in {"subclass": [best, "62100", "62200", "47110", "10710"],
                             "section": [SUBCLASSES[best], "G", "C"], "division": [best[:2]],
                             "group": [best[:3]], "class": [best[:4]]}.items():
            for rank, c in enumerate(dict.fromkeys(codes), start=1):
                conn.execute("INSERT INTO classification VALUES (?, ?, ?, ?, 0.5)", (n, level, rank, c))
    conn.commit()
    return conn


def test_workflow_sample_replace_annotate_report(tmp_path: Path) -> None:
    conn = _db(tmp_path / "kbo.db")
    cfg = replace(EvaluateConfig(), per_section=5)

    assert sample.build_frame(conn) == {"K": 20, "R": 10}
    assert sample.draw(conn, cfg) == {"K": 5, "R": 5}

    failing = {"IT03", "IT07", "IT11", "DE21", "DE25"}        # summariser fallback for these
    def fake_summarize(c, numbers):
        c.executemany("INSERT OR REPLACE INTO summary VALUES (?, ?)",
                      [(n, "insufficient_information" if n in failing else "valid") for n in numbers])
    sizes = sample.fill_sample(conn, fake_summarize)
    assert sizes == {"K": 5, "R": 5}                          # failures replaced from the reserve
    in_sample = {r[0] for r in conn.execute("SELECT enterprise_number FROM eval_draw WHERE status = 'in_sample'")}
    assert not in_sample & failing
    replaced = {r[0] for r in conn.execute("SELECT enterprise_number FROM eval_draw WHERE status = 'replaced'")}
    assert replaced and replaced <= failing

    assert annotate.build_candidates(conn, cfg) == 10
    for n in in_sample:
        rows = conn.execute("SELECT code, from_register, artefact_rank, is_random FROM eval_candidate "
                            "WHERE enterprise_number = ?", (n,)).fetchall()
        assert sum(r[1] for r in rows) == 1 and sum(r[3] for r in rows) == 2
        random_sections = {SUBCLASSES[r[0]] for r in rows if r[3]}
        other_sections = {SUBCLASSES[r[0]] for r in rows if not r[3]}
        assert not random_sections & other_sections

    sheet = tmp_path / "assessor.xlsx"
    assert annotate.export_sheet(conn, sheet) == 10
    wb = load_workbook(sheet)
    ws = wb["Annotate"]
    header = [c.value for c in ws[1]]
    assert "candidate_1" in header and not any("register" in str(h) for h in header)   # origin hidden
    for assessor, disagree_on in (("assessor_1", set()), ("assessor_2", {"IT00"})):
        wb = load_workbook(sheet)
        ws = wb["Annotate"]
        col = {h: i for i, h in enumerate(header)}
        for row in ws.iter_rows(min_row=2):
            n = row[col["enterprise_number"]].value
            truth = "62100" if n.startswith("IT") else "86230"
            row[col["chosen_code"]].value = "62200" if n in disagree_on else truth
        wb.save(tmp_path / f"{assessor}.xlsx")
        annotate.import_sheet(conn, tmp_path / f"{assessor}.xlsx", assessor)

    report = build_report(conn)
    assert "Inter-assessor agreement (n = 10)" in report
    assert "Register against itself (population 30 with both registrations" in report
    assert "Accuracy against the consensus reference" in report
    assert "McNemar" in report and "No annotations" not in report


def test_excel_leading_zero_is_restored(tmp_path: Path) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    ws = wb.active
    ws.title = "Annotate"
    ws.append(["enterprise_number", *annotate.ANNOTATION_COLUMNS])
    ws.append(["X1", 1110, None, "x"])                    # typed 01110, stored by Excel as 1110
    ws.append(["X2", None, "ja", None])
    wb.save(tmp_path / "s.xlsx")
    conn = sqlite3.connect(":memory:")
    assert annotate.import_sheet(conn, tmp_path / "s.xlsx", "a") == 2
    assert conn.execute("SELECT enterprise_number, code, insufficient, used_catalogue FROM eval_annotation "
                        "ORDER BY 1").fetchall() == [("X1", "01110", 0, 1), ("X2", None, 1, 0)]

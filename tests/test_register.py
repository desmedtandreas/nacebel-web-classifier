import sqlite3
from pathlib import Path

from nacebel_classifier.config import RegisterConfig
from nacebel_classifier.register.load import KBO_FILES, load_snapshot, snapshot_info
from nacebel_classifier.register.population import (
    build_population,
    build_reference_label,
)

ENTERPRISE = """\
"EnterpriseNumber","Status","JuridicalSituation","TypeOfEnterprise","JuridicalForm","JuridicalFormCAC","StartDate"
"0100.000.001","AC","000","2","610","","01-01-2020"
"0100.000.002","AC","020","2","014","","01-01-2020"
"0100.000.003","AC","012","2","610","","01-01-2020"
"0100.000.004","AC","000","2","015","610","01-01-2010"
"0100.000.005","AC","000","2","017","","01-01-2020"
"0100.000.006","AC","000","1","","","01-01-2020"
"""

ACTIVITY = """\
"EntityNumber","ActivityGroup","NaceVersion","NaceCode","Classification"
"0100.000.001","001","2025","62100","MAIN"
"0100.000.001","001","2008","62010","MAIN"
"0100.000.002","001","2025","46900","MAIN"
"0100.000.002","001","2025","47110","MAIN"
"0100.000.004","006","2025","86230","MAIN"
"0100.000.004","001","2025","70200","SECO"
"""


def _snapshot(tmp_path: Path) -> Path:
    snap = tmp_path / "kbo"
    snap.mkdir()
    for name in KBO_FILES.values():
        (snap / name).write_text('"EntityNumber"\n')
    (snap / "enterprise.csv").write_text(ENTERPRISE)
    (snap / "activity.csv").write_text(ACTIVITY)
    (snap / "establishment.csv").write_text('"EstablishmentNumber","StartDate","EnterpriseNumber"\n')
    (snap / "branch.csv").write_text('"Id","StartDate","EnterpriseNumber"\n')
    (snap / "code.csv").write_text('"Category","Code","Language","Description"\n')
    (snap / "meta.csv").write_text('"Variable","Value"\n"SnapshotDate","01-12-2026"\n"ExtractNumber","500"\n')
    return snap


def test_population_and_reference_label(tmp_path: Path) -> None:
    db = tmp_path / "kbo.db"
    counts = load_snapshot(_snapshot(tmp_path), db)
    assert counts["enterprise"] == 6

    with sqlite3.connect(db) as conn:
        # 001 BV normal, 002 NV share-association, 004 converted to BV via CAC.
        # 003 is in bankruptcy, 005 is another form, 006 is a natural person.
        assert build_population(conn, RegisterConfig()) == 3
        members = {r[0] for r in conn.execute("SELECT enterprise_number FROM population")}
        assert members == {"0100.000.001", "0100.000.002", "0100.000.004"}

        # Only 001 has exactly one VAT MAIN code in NACEBEL 2025: 002 has two,
        # 004 has only a social-security main and a VAT secondary.
        assert build_reference_label(conn, RegisterConfig()) == 1
        assert conn.execute("SELECT nace_code FROM reference_label").fetchone()[0] == "62100"


def test_snapshot_info_from_meta(tmp_path: Path) -> None:
    db = tmp_path / "kbo.db"
    load_snapshot(_snapshot(tmp_path), db)
    with sqlite3.connect(db) as conn:
        info = snapshot_info(conn)
    assert (info["ExtractNumber"], info["SnapshotDate"]) == ("500", "01-12-2026")


def test_snapshot_info_without_meta(tmp_path: Path) -> None:
    with sqlite3.connect(tmp_path / "empty.db") as conn:
        assert snapshot_info(conn) == {}

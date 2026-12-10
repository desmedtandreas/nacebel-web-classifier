"""Study population and register reference label (thesis 4.3 and 4.4).

Builds two tables in the KBO database:

- ``population``: active BV and NV companies in a normal legal situation
  (643,640 enterprises in extract 424).
- ``reference_label``: the VAT main activity (group 001, MAIN, NACEBEL 2025) for
  every enterprise in the population that has exactly one such code
  (542,399 enterprises in extract 424).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

from nacebel_classifier.config import RegisterConfig

# Figures reported in the thesis for extract 424 (Table 4.4 and 4.4.3).
EXPECTED_EXTRACT_424 = {"population": 643_640, "bv": 572_610, "nv": 71_030, "labelled": 542_399}


def _placeholders(values: tuple[str, ...]) -> str:
    return ", ".join("?" for _ in values)


def build_population(conn: sqlite3.Connection, cfg: RegisterConfig) -> int:
    """(Re)create the ``population`` table and return its size.

    The legal form is read from JuridicalFormCAC where present (the form after the
    2019 company-law reform) and from JuridicalForm otherwise.
    """
    conn.execute("DROP TABLE IF EXISTS population")
    conn.execute(
        f"""
        CREATE TABLE population AS
        SELECT EnterpriseNumber                         AS enterprise_number,
               COALESCE(JuridicalFormCAC, JuridicalForm) AS legal_form,
               JuridicalSituation                       AS juridical_situation,
               StartDate                                AS start_date
        FROM enterprise
        WHERE COALESCE(JuridicalFormCAC, JuridicalForm) IN ({_placeholders(cfg.legal_forms)})
          AND JuridicalSituation IN ({_placeholders(cfg.juridical_situations)})
        """,
        (*cfg.legal_forms, *cfg.juridical_situations),
    )
    conn.execute("CREATE UNIQUE INDEX idx_population_number ON population(enterprise_number)")
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM population").fetchone()[0]


def build_reference_label(conn: sqlite3.Connection, cfg: RegisterConfig) -> int:
    """(Re)create ``reference_label`` and return the number of labelled enterprises.

    VAT activities are always registered on the enterprise itself (4.2.5), so no
    establishment resolution is needed. Enterprises with more than one VAT main
    code are left unlabelled rather than resolved arbitrarily.
    """
    conn.execute("DROP TABLE IF EXISTS reference_label")
    conn.execute(
        """
        CREATE TABLE reference_label AS
        SELECT p.enterprise_number, MIN(a.NaceCode) AS nace_code
        FROM population AS p
        JOIN activity AS a ON a.EntityNumber = p.enterprise_number
        WHERE a.ActivityGroup = ? AND a.Classification = ? AND a.NaceVersion = ?
        GROUP BY p.enterprise_number
        HAVING COUNT(DISTINCT a.NaceCode) = 1
        """,
        (cfg.reference_activity_group, cfg.reference_classification, cfg.nace_version),
    )
    conn.execute("CREATE UNIQUE INDEX idx_reference_number ON reference_label(enterprise_number)")
    conn.commit()
    return conn.execute("SELECT COUNT(*) FROM reference_label").fetchone()[0]


@dataclass(frozen=True)
class PopulationSummary:
    population: int
    by_legal_form: dict[str, int]
    labelled: int


def summarize(conn: sqlite3.Connection) -> PopulationSummary:
    by_form = dict(
        conn.execute("SELECT legal_form, COUNT(*) FROM population GROUP BY legal_form").fetchall()
    )
    return PopulationSummary(
        population=sum(by_form.values()),
        by_legal_form=by_form,
        labelled=conn.execute("SELECT COUNT(*) FROM reference_label").fetchone()[0],
    )

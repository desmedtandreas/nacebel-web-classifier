"""Promote CommonCrawl matches to website links (``link_confirmation``, pass 3).

Only legal persons in a normal juridical situation that have no link yet: an enterprise
linked by the thesis method keeps that link. An enterprise matched on several domains gets
the best one: tier A before B, then most corroborations, then a domain resembling its
name, then the shortest domain. ``cc_link`` records which domain and tier each link has.
"""

from __future__ import annotations

import json
import sqlite3
from dataclasses import dataclass

from nacebel_classifier.config import CommonCrawlConfig, RegisterConfig

PASS = 3
ROUTE = "commoncrawl"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cc_link (
    enterprise_number TEXT PRIMARY KEY, domain TEXT, tier TEXT, signals TEXT, url TEXT, evidence TEXT);
"""


@dataclass(frozen=True)
class Match:
    enterprise_number: str
    domain: str
    tier: str
    signals: tuple[str, ...]
    url: str
    evidence: str            # 'enterprise_number' (shown on the site) or 'kbo_contact'

    def rank(self) -> tuple:
        return (self.tier, -len(self.signals), "domain_name" not in self.signals, len(self.domain), self.domain)


def to_match(ent: str, domain: str, tier: str, signals: str | None, final_url: str | None,
             evidence: str | None) -> Match:
    chosen = (json.loads(evidence or "{}").get("chosen") or {})
    return Match(ent, domain, tier, tuple(json.loads(signals or "[]")), final_url or f"https://{domain}/",
                 "enterprise_number" if chosen.get("numbers") else "kbo_contact")


def best_matches(conn: sqlite3.Connection, cc: CommonCrawlConfig, reg: RegisterConfig) -> dict[str, Match]:
    tiers = ",".join("?" * len(cc.tiers))
    situations = ",".join("?" * len(reg.juridical_situations))
    rows = conn.execute(
        f"SELECT r.enterprise_number, r.domain, r.tier, r.signals, r.final_url, r.evidence FROM cc_result r "
        f"JOIN enterprise e ON e.EnterpriseNumber = r.enterprise_number "
        f"WHERE r.status = 'matched' AND r.tier IN ({tiers}) AND e.TypeOfEnterprise = ? "
        f"AND e.JuridicalSituation IN ({situations}) "
        f"AND r.enterprise_number NOT IN (SELECT enterprise_number FROM link_confirmation)",
        (*cc.tiers, cc.enterprise_type, *reg.juridical_situations)).fetchall()
    best: dict[str, Match] = {}
    for row in rows:
        m = to_match(*row)
        if m.enterprise_number not in best or m.rank() < best[m.enterprise_number].rank():
            best[m.enterprise_number] = m
    return best


def promote(conn: sqlite3.Connection, cc: CommonCrawlConfig, reg: RegisterConfig) -> dict[str, int]:
    conn.executescript(SCHEMA)
    best = best_matches(conn, cc, reg)
    with conn:
        conn.executemany(
            "INSERT INTO link_confirmation (enterprise_number, pass, host, source, url, evidence, route, page_type) "
            "VALUES (?, ?, ?, NULL, ?, ?, ?, NULL)",
            [(m.enterprise_number, PASS, m.domain, m.url, m.evidence, ROUTE) for m in best.values()])
        conn.executemany(
            "INSERT OR REPLACE INTO cc_link VALUES (?, ?, ?, ?, ?, ?)",
            [(m.enterprise_number, m.domain, m.tier, json.dumps(m.signals), m.url, m.evidence)
             for m in best.values()])
    counts: dict[str, int] = {}
    for m in best.values():
        counts[m.tier] = counts.get(m.tier, 0) + 1
    return counts

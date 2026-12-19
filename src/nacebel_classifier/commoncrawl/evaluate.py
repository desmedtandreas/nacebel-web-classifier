"""Precision of the matcher against a reference set from the KBO itself.

Reference = domains that the KBO WEB field gives for exactly one legal person. The
evaluation run (``cc-match --eval``) does not use the KBO contact fields as a signal, so
the matcher has to find that enterprise on its own. The reference is not flawless either
(a parent company's or an accountant's domain), so differences are worth a manual look.
E-mail domains are left out: they also belong to staff, consultants and sister companies.
"""

from __future__ import annotations

import sqlite3
from collections import Counter, defaultdict

from nacebel_classifier.commoncrawl.register import Register

LEGAL_PERSON = "2"


def reference(conn: sqlite3.Connection) -> dict[str, str]:
    index = Register(conn).contact_domain_index(("WEB",))
    single = {d: next(iter(e)) for d, e in index.items() if len(e) == 1}
    legal = {ent for (ent,) in conn.execute(
        "SELECT EnterpriseNumber FROM enterprise WHERE TypeOfEnterprise = ?", (LEGAL_PERSON,))}
    return {d: e for d, e in single.items() if e in legal}


def evaluate(conn: sqlite3.Connection) -> dict[str, Counter]:
    """Per tier (or status): correct, different, or no link, on the reference domains."""
    gold = reference(conn)
    per: dict[str, Counter] = defaultdict(Counter)
    for domain, status, tier, ent in conn.execute(
            "SELECT domain, status, tier, enterprise_number FROM cc_eval_result"):
        if domain not in gold:
            continue
        key = tier or status
        if tier and status == "natural_person":
            per[key]["different"] += 1       # a natural person chosen where a legal person is listed
        elif ent is None:
            per[key]["no link"] += 1
        elif ent == gold[domain]:
            per[key]["correct"] += 1
        else:
            per[key]["different"] += 1
    return dict(per)


def report(per: dict[str, Counter]) -> str:
    lines = [f"{'tier/status':<20}{'n':>8}{'correct':>9}{'different':>11}{'precision':>11}"]
    for key in ["A", "B"] + sorted(k for k in per if k not in ("A", "B")):
        c = per.get(key)
        if not c:
            continue
        decided = c["correct"] + c["different"]
        precision = f"{100 * c['correct'] / decided:.1f}%" if decided else "-"
        lines.append(f"{key:<20}{sum(c.values()):>8}{c['correct']:>9}{c['different']:>11}{precision:>11}")
    total = sum(sum(c.values()) for c in per.values())
    covered = sum(per[t]["correct"] + per[t]["different"] for t in ("A", "B") if t in per)
    lines.append(f"\nreference domains crawled: {total:,}; linked in tier A/B: {covered:,} "
                 f"({100 * covered / max(1, total):.1f}%)")
    return "\n".join(lines)

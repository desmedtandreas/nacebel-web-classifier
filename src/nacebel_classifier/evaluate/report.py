"""Results of the evaluation (thesis 6.2.4 - 6.4.4) as a Markdown report.

Vocabulary follows 6.3: no source is ground truth, so the report speaks of *matches*
and *diverges from*, never of correct and incorrect. Sample figures are unweighted and
labelled as such; population estimates are weighted by section share.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from dataclasses import dataclass

from nacebel_classifier.embed.anchors import LEVELS
from nacebel_classifier.evaluate.stats import (
    cohen_kappa,
    mcnemar,
    stratified_proportion,
)

_PREFIX = {"division": 2, "group": 3, "class": 4, "subclass": 5}


def at_level(code: str | None, level: str, section_of: dict[str, str]) -> str | None:
    if not code:
        return None
    return section_of.get(code[:5]) if level == "section" else code[: _PREFIX[level]]


@dataclass
class Data:
    section_of: dict[str, str]
    frame_sizes: dict[str, int]
    sample_section: dict[str, str]
    registered: dict[str, str]                                   # VAT main code
    artefact: dict[str, dict[str, list[str]]]                    # enterprise -> level -> ranked codes
    annotations: dict[str, dict[str, str | None]]                # assessor -> enterprise -> code
    candidates: dict[str, dict[str, tuple[int, int | None, int]]]


def load(conn: sqlite3.Connection) -> Data:
    section_of = dict(conn.execute("SELECT code, section FROM nace_anchor WHERE level = 'subclass'"))
    sample = dict(conn.execute("SELECT enterprise_number, section FROM eval_draw WHERE status = 'in_sample'"))
    artefact: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for number, level, code in conn.execute(
        "SELECT enterprise_number, level, code FROM classification ORDER BY enterprise_number, level, rank"
    ):
        if number in sample:
            artefact[number][level].append(code)
    annotations: dict[str, dict[str, str | None]] = defaultdict(dict)
    for assessor, number, code in conn.execute("SELECT assessor, enterprise_number, code FROM eval_annotation"):
        annotations[assessor][number] = code
    candidates: dict[str, dict[str, tuple[int, int | None, int]]] = defaultdict(dict)
    for number, code, reg, rank, rnd in conn.execute(
        "SELECT enterprise_number, code, from_register, artefact_rank, is_random FROM eval_candidate"
    ):
        candidates[number][code] = (reg, rank, rnd)
    return Data(
        section_of=section_of,
        frame_sizes=dict(conn.execute("SELECT section, COUNT(*) FROM eval_frame GROUP BY section")),
        sample_section=sample,
        registered={n: c for n, c in conn.execute("SELECT enterprise_number, reference_code FROM eval_frame") if n in sample},
        artefact=artefact,
        annotations=dict(annotations),
        candidates=candidates,
    )


def _pct(x: float) -> str:
    return f"{100 * x:.1f}%"


def _table(header: list[str], rows: list[list[str]]) -> str:
    lines = ["| " + " | ".join(header) + " |", "|" + "---|" * len(header)]
    return "\n".join(lines + ["| " + " | ".join(r) + " |" for r in rows])


# --- 6.2.4 reliability of the reference -------------------------------------------
def reliability(d: Data, a1: str, a2: str) -> str:
    both = sorted(n for n in d.sample_section if d.annotations[a1].get(n) and d.annotations[a2].get(n))
    rows = []
    for level in reversed(LEVELS):
        k = cohen_kappa(
            [at_level(d.annotations[a1][n], level, d.section_of) for n in both],
            [at_level(d.annotations[a2][n], level, d.section_of) for n in both],
        )
        rows.append([level, _pct(k.observed), f"{k.kappa:.3f}", f"[{k.ci_low:.3f}, {k.ci_high:.3f}]", str(k.categories)])
    return f"### Inter-assessor agreement (n = {len(both)})\n\n" + _table(
        ["Level", "Raw agreement", "Cohen's kappa", "95% CI", "Categories"], rows)


# --- 6.2.5 threats to the reference -----------------------------------------------
def threats(conn: sqlite3.Connection, d: Data) -> str:
    rows = []
    for assessor, chosen in sorted(d.annotations.items()):
        coded = {n: c for n, c in chosen.items() if c and n in d.sample_section}
        outside = sum(1 for n, c in coded.items() if c not in d.candidates[n])
        random_pick = sum(1 for n, c in coded.items() if d.candidates[n].get(c, (0, None, 0))[2])
        catalogue = conn.execute(
            "SELECT SUM(used_catalogue) FROM eval_annotation WHERE assessor = ?", (assessor,)).fetchone()[0] or 0
        rows.append([assessor, str(len(coded)), _pct(outside / len(coded)) if coded else "-",
                     str(catalogue), _pct(random_pick / len(coded)) if coded else "-"])
    return "### Use of the candidate list\n\n" + _table(
        ["Assessor", "Coded", "Outside the list", "Catalogue opened", "Random code chosen"], rows)


# --- 6.4.1 the register against itself ---------------------------------------------
def register_self(conn: sqlite3.Connection, d: Data) -> str:
    """VAT (001, on the enterprise) against social security (006, enterprise and its
    establishments), all NACEBEL 2025 codes, over the whole study population."""
    codes: dict[str, dict[str, set[str]]] = defaultdict(lambda: {"vat": set(), "rsz": set()})
    query = """
        SELECT a.EntityNumber, a.ActivityGroup, a.NaceCode FROM activity a
        JOIN population p ON p.enterprise_number = a.EntityNumber
        WHERE a.NaceVersion = '2025' AND a.ActivityGroup IN ('001', '006')
        UNION ALL
        SELECT e.EnterpriseNumber, a.ActivityGroup, a.NaceCode FROM activity a
        JOIN establishment e ON e.EstablishmentNumber = a.EntityNumber
        JOIN population p ON p.enterprise_number = e.EnterpriseNumber
        WHERE a.NaceVersion = '2025' AND a.ActivityGroup = '006'
    """
    for number, group, code in conn.execute(query):
        codes[number]["vat" if group == "001" else "rsz"].add(code)
    both = {n: c for n, c in codes.items() if c["vat"] and c["rsz"]}

    def sections(s: set[str]) -> set[str | None]:
        return {d.section_of.get(c) for c in s}

    no_code = {n for n, c in both.items() if not c["vat"] & c["rsz"]}
    no_section = {n for n, c in both.items() if not sections(c["vat"]) & sections(c["rsz"])}

    sampled = [n for n in d.sample_section if n in both]
    def estimate(flagged: set[str]) -> str:
        outcomes: dict[str, list[bool]] = defaultdict(list)
        for n in sampled:
            outcomes[d.sample_section[n]].append(n in flagged)
        e = stratified_proportion(outcomes, d.frame_sizes)
        return f"{_pct(e.value)} [{100 * e.ci_low:.1f}, {100 * e.ci_high:.1f}]"

    rows = [
        ["No shared activity code", _pct(len(no_code) / len(both)) if both else "-", estimate(no_code)],
        ["Not in the same section", _pct(len(no_section) / len(both)) if both else "-", estimate(no_section)],
    ]
    return (f"### Register against itself (population {len(both):,} with both registrations; "
            f"sample {len(sampled)})\n\n" + _table(["Comparison", "Population count", "Sample estimate, 95% CI"], rows))


# --- 6.4.2 coverage by the register ------------------------------------------------
def coverage(conn: sqlite3.Connection, d: Data, assessor: str) -> str:
    chosen = {n: c for n, c in d.annotations[assessor].items() if c and n in d.sample_section}
    regs: dict[str, dict[str, set[str]]] = defaultdict(lambda: defaultdict(set))
    query = """
        SELECT a.EntityNumber, a.ActivityGroup, a.Classification, a.NaceCode FROM activity a
        WHERE a.NaceVersion = '2025' AND a.EntityNumber = ?
        UNION ALL
        SELECT e.EnterpriseNumber, a.ActivityGroup, a.Classification, a.NaceCode FROM activity a
        JOIN establishment e ON e.EstablishmentNumber = a.EntityNumber
        WHERE a.NaceVersion = '2025' AND e.EnterpriseNumber = ?
    """
    for n in chosen:
        for _, group, kind, code in conn.execute(query, (n, n)):
            regs[n]["all"].add(code)
            if group == "001" and kind == "MAIN":
                regs[n]["vat_main"].add(code)
            if group == "001" and kind in ("MAIN", "SECO"):
                regs[n]["vat_main_sec"].add(code)
            if group == "006":
                regs[n]["rsz"].add(code)
    rows = []
    for key, label in (("vat_main", "VAT main activity only"), ("vat_main_sec", "VAT main and secondary"),
                       ("rsz", "Social-security registration"), ("all", "All registrations, NACEBEL 2025")):
        present = sum(1 for n, c in chosen.items() if c in regs[n][key])
        mean = sum(len(regs[n][key]) for n in chosen) / len(chosen) if chosen else 0
        rows.append([label, _pct(present / len(chosen)) if chosen else "-", f"{mean:.1f}"])
    return (f"### Presence of the assessed code among registered activities (n = {len(chosen)}, "
            f"unweighted, {assessor})\n\n" + _table(["Registered codes compared", "Assessed code present", "Mean codes"], rows))


# --- 6.4.3 classification performance ----------------------------------------------
def accuracy(d: Data, reference: dict[str, str], title: str) -> str:
    numbers = sorted(reference)
    rows = []
    for k in (1, 3, 5):
        row = [f"Artefact, top-{k}"]
        for level in reversed(LEVELS):
            # the artefact's codes at a level are already codes of that level
            hits = sum(at_level(reference[n], level, d.section_of) in d.artefact[n][level][:k] for n in numbers)
            row.append(_pct(hits / len(numbers)))
        rows.append(row)
    register = ["Register, VAT main"]
    for level in reversed(LEVELS):
        hits = sum(at_level(d.registered[n], level, d.section_of) == at_level(reference[n], level, d.section_of)
                   for n in numbers)
        register.append(_pct(hits / len(numbers)))
    rows.append(register)
    return f"### {title} (n = {len(numbers)}, unweighted)\n\n" + _table(
        ["", "Subclass", "Class", "Group", "Division", "Section"], rows)


# --- 6.4.4 artefact and register compared -------------------------------------------
def paired(d: Data, reference: dict[str, str], title: str) -> str:
    numbers = sorted(reference)
    art = [d.artefact[n]["subclass"][:1] == [reference[n]] for n in numbers]
    reg = [d.registered[n] == reference[n] for n in numbers]
    m = mcnemar(art, reg)
    same = [n for n in numbers if d.artefact[n]["subclass"][:1] == [d.registered[n]]]
    agree = sum(1 for n in same if d.registered[n] == reference[n])
    both_diverge = [n for n, a, r in zip(numbers, art, reg, strict=True) if not a and not r]
    same_wrong = sum(1 for n in both_diverge if d.artefact[n]["subclass"][:1] == [d.registered[n]])
    return (
        f"### Artefact and register compared at subclass level, {title} (n = {len(numbers)})\n\n"
        f"- artefact matches, register diverges (b): {m.b}; register matches, artefact diverges (c): {m.c}\n"
        f"- McNemar chi2 = {m.chi2:.2f}, p = {m.p_value:.3f}"
        f"{' (no detectable difference at 5 %)' if m.p_value >= 0.05 else ''}\n"
        f"- both diverge on {len(both_diverge)}, landing on the same code in {same_wrong}\n"
        f"- where artefact top-1 equals the registered code ({len(same)}), that code matches the reference "
        f"in {agree} ({_pct(agree / len(same)) if same else '-'})"
    )


def build_report(conn: sqlite3.Connection, a1: str = "assessor_1", a2: str = "assessor_2") -> str:
    d = load(conn)
    parts = ["# Evaluation report", register_self(conn, d)]
    if a1 in d.annotations and a2 in d.annotations:
        consensus = {n: d.annotations[a1][n] for n in d.sample_section
                     if d.annotations[a1].get(n) and d.annotations[a1][n] == d.annotations[a2].get(n)}
        parts += [reliability(d, a1, a2), threats(conn, d), coverage(conn, d, a1),
                  accuracy(d, consensus, "Accuracy against the consensus reference")]
        for assessor in (a1, a2):
            ref = {n: c for n, c in d.annotations[assessor].items() if c and n in d.sample_section}
            parts += [accuracy(d, ref, f"Accuracy against {assessor}"), paired(d, ref, assessor)]
    else:
        parts.append("_No annotations from two assessors imported yet: only the register-internal result is shown._")
    return "\n\n".join(parts) + "\n"

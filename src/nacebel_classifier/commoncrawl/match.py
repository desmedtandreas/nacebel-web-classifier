"""Match crawled sites to KBO enterprises, with a tier and the evidence.

Pass 1 collects every enterprise number on every crawled page (``cc_number``), so a number
that appears on many domains can be recognised as a supplier's (web designer, hoster).
Pass 2 decides per domain:

  A  a labelled valid number + >= 1 corroboration (name, domain name, address, phone,
     e-mail, KBO contact field); >= 2 when the site redirects to another domain.
     Or: the domain is in the KBO contact field of one enterprise + >= 2 corroborations.
  B  a labelled number without corroboration, an unlabelled number with corroboration,
     or the KBO contact field + 1 corroboration.

A site whose chosen enterprise is a natural person gets status ``natural_person``: its
tier is kept for evaluation, its identity is not stored.

With ``use_kbo_contact=False`` (evaluation) the KBO WEB/EMAIL fields are not used as a
signal, so the matcher must find the enterprise on its own; results then go to the
``cc_eval_*`` tables.
"""

from __future__ import annotations

import json
import sqlite3
import time
from collections import defaultdict

from nacebel_classifier.commoncrawl.register import Register
from nacebel_classifier.commoncrawl.text import find_numbers, norm_text
from nacebel_classifier.config import CommonCrawlConfig

NATURAL_PERSON = "1"
SIGNAL_WEIGHT = {"kbo_contact": 30, "address": 20, "name": 15, "domain_name": 15, "phone": 15, "email": 10}

NUMBER_SCHEMA = """
DROP TABLE IF EXISTS cc_number;
CREATE TABLE cc_number (
    domain TEXT, digits TEXT, url TEXT, kind TEXT, labeled INT, be_prefix INT, phone_ctx INT,
    credit_ctx INT, in_footer INT, in_jsonld INT, snippet TEXT);
CREATE INDEX idx_cc_number_domain ON cc_number(domain);
"""


def result_schema(prefix: str) -> str:
    return f"""
DROP TABLE IF EXISTS {prefix}_result;
DROP TABLE IF EXISTS {prefix}_candidate;
CREATE TABLE {prefix}_result (
    domain            TEXT PRIMARY KEY,
    status            TEXT,  -- matched | natural_person | ambiguous | platform | parked | unreachable
                             -- | number_not_in_kbo | no_evidence
    tier              TEXT,  -- A | B | NULL
    enterprise_number TEXT,
    name              TEXT,
    score             REAL,
    signals           TEXT,  -- JSON list of corroborations
    reason            TEXT,
    n_candidates      INT,
    crawl_status      TEXT,
    source            TEXT,
    final_url         TEXT,
    evidence          TEXT,  -- JSON
    run_at            TEXT);
CREATE TABLE {prefix}_candidate (
    domain TEXT, enterprise_number TEXT, role TEXT, tier TEXT, score REAL, signals TEXT, evidence TEXT);
CREATE INDEX idx_{prefix}_candidate_domain ON {prefix}_candidate(domain);
"""


def _log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def load_pages(conn: sqlite3.Connection, domain: str, zd) -> list[dict]:
    def unz(b):
        return zd.decompress(b).decode() if b else ""

    rows = conn.execute(
        "SELECT url, kind, title, site_name, text_z, footer_z, jsonld_z, emails, phones, source "
        "FROM cc_page WHERE domain = ? ORDER BY id", (domain,)).fetchall()
    return [{"url": u, "kind": k, "title": t or "", "site_name": sn or "", "text": unz(tz), "footer": unz(fz),
             "jsonld": unz(jz), "emails": set(json.loads(e or "[]")), "phones": set(json.loads(p or "[]")),
             "source": src} for u, k, t, sn, tz, fz, jz, e, p, src in rows]


# --- pass 1 ---------------------------------------------------------------------------
def occurrences(domain: str, pages: list[dict]) -> list[tuple]:
    out = []
    for p in pages:
        footer_digits = {o["digits"] for o in find_numbers(p["footer"])}
        for src, txt in (("text", p["text"]), ("jsonld", p["jsonld"])):
            for o in find_numbers(txt):
                out.append((domain, o["digits"], p["url"], p["kind"], int(o["labeled"]), int(o["be_prefix"]),
                            int(o["phone_ctx"]), int(o["credit_ctx"]), int(o["digits"] in footer_digits),
                            int(src == "jsonld"), o["snippet"]))
    return out


# --- corroboration --------------------------------------------------------------------
def _domain_label(d: str) -> str:
    return d.rsplit(".", 1)[0].split(".")[-1].replace("-", "")


def corroborate(prof: dict, domain: str, redirect_domain: str | None, ntext: str,
                emails: set[str], phones: set[str], use_kbo_contact: bool) -> tuple[list[str], dict]:
    from rapidfuzz import fuzz

    sig, ev = [], {}
    for n in prof["names_norm"]:  # name literally on the site (normalised, without legal form)
        if (len(n) >= 5 or " " in n) and f" {n} " in ntext:
            sig.append("name")
            ev["name"] = n
            break
    for d in filter(None, (domain, redirect_domain)):  # domain name resembles the company name
        label = _domain_label(d)
        for n in prof["names_norm"]:
            compact = n.replace(" ", "")
            if len(compact) < 4 or len(label) < 4:
                continue
            ratio = fuzz.ratio(label, compact)
            if ratio >= 85 or (len(label) >= 5 and label in compact) or (len(compact) >= 5 and compact in label):
                sig.append("domain_name")
                ev["domain_name"] = {"label": label, "name": n, "ratio": round(ratio)}
                break
        if "domain_name" in sig:
            break
    for a in prof["addresses"]:  # postcode + street on the site
        if not a["zip"] or f" {a['zip']} " not in ntext:
            continue
        for street in a["street"]:
            s = norm_text(street).strip()
            if len(s) >= 4 and f" {s} " in ntext:
                sig.append("address")
                ev["address"] = f"{street} {a['house_number'] or ''}, {a['zip']}".strip()
                break
        if "address" in sig:
            break
    if ph := set(prof["phones"]) & phones:
        sig.append("phone")
        ev["phone"] = sorted(ph)
    if em := set(prof["emails"]) & emails:
        sig.append("email")
        ev["email"] = sorted(em)
    if use_kbo_contact:
        hit = [d for d in filter(None, (domain, redirect_domain)) if d in prof["web_domains"]]
        if hit:
            sig.append("kbo_contact")
            ev["kbo_contact"] = hit
    return sig, ev


# --- pass 2 ---------------------------------------------------------------------------
def _new_candidate(ent: str, ent_type: str | None, numbered: bool) -> dict:
    return {"enterprise_number": ent, "type": ent_type, "numbers": set(), "via": set(), "labeled": False,
            "occurrences": 0, "credit_ctx": False, "in_footer": False, "kinds": set(), "urls": set(),
            "snippets": [], "max_freq": 0, "in_jsonld": False, "no_number": not numbered}


def decide(domain: str, fetch: dict, pages: list[dict], occs: list[tuple], reg: Register,
           num_freq: dict[str, int], contact_idx: dict, use_kbo_contact: bool,
           cfg: CommonCrawlConfig) -> tuple[dict, list]:
    res = {"domain": domain, "status": None, "tier": None, "enterprise_number": None, "name": None, "score": None,
           "signals": None, "reason": None, "n_candidates": 0, "crawl_status": fetch["status"],
           "source": fetch["source"], "final_url": fetch["final_url"], "evidence": None}
    if fetch["status"] == "parked" or (fetch.get("cc_status") == "parked" and not pages):
        res.update(status="parked", reason="parked or placeholder page")
        return res, []
    if not pages:
        res.update(status="unreachable", reason=f"live: {fetch['status']}; cc: {fetch.get('cc_status')}")
        return res, []

    redirect = fetch["redirect_domain"]
    ntext = norm_text(" ".join(p["title"] + " " + p["site_name"] + " " + p["text"] for p in pages))
    emails = set().union(*(p["emails"] for p in pages))
    phones = set().union(*(p["phones"] for p in pages))

    # numbers grouped per enterprise
    by_digits = defaultdict(list)
    for o in occs:
        by_digits[o[1]].append(o)
    cands: dict[str, dict] = {}
    not_in_kbo = []
    for digits, found in by_digits.items():
        labeled = any(o[4] for o in found)
        if not labeled and all(o[6] for o in found):
            continue  # probably a phone number that happens to pass the check
        hit = reg.enterprise_of(digits)
        if not hit:
            if labeled:
                not_in_kbo.append({"digits": digits, "snippet": found[0][10]})
            continue
        ent, via, ent_type = hit
        c = cands.setdefault(ent, _new_candidate(ent, ent_type, True))
        c["numbers"].add(digits)
        c["via"].add(via)
        c["labeled"] |= labeled
        c["occurrences"] += len(found)
        c["credit_ctx"] |= any(o[7] for o in found)
        c["in_footer"] |= any(o[8] for o in found)
        c["in_jsonld"] |= any(o[9] for o in found)
        c["kinds"] |= {o[3] for o in found}
        c["urls"] |= {o[2] for o in found}
        c["max_freq"] = max(c["max_freq"], num_freq.get(digits, 1))
        if len(c["snippets"]) < 3:
            best = min(found, key=lambda o: (-o[4], -o[8]))
            c["snippets"].append({"url": best[2], "text": best[10]})

    # without any number: enterprises naming this domain in their KBO contact fields
    if not cands and use_kbo_contact:
        for d in filter(None, (domain, redirect)):
            for ent in contact_idx.get(d, ()):
                cands.setdefault(ent, _new_candidate(ent, None, False))

    for c in cands.values():
        prof = reg.profile(c["enterprise_number"])
        sig, ev = corroborate(prof, domain, redirect, ntext, emails, phones, use_kbo_contact)
        c["signals"], c["sig_ev"] = sig, ev
        c["name"] = prof["official_name"] or (prof["names"][0] if prof["names"] else None)
        strong_id = {"domain_name", "kbo_contact"} & set(sig)
        c["supplier"] = bool(c["numbers"]) and (c["credit_ctx"] or c["max_freq"] > cfg.supplier_domain_freq) \
            and not strong_id and not ({"address", "phone"} & set(sig) and "name" in sig)
        c["score"] = (40 if c["labeled"] else 15 if c["numbers"] else 0) + min(15, 5 * (c["occurrences"] - 1)) \
            + (5 if c["in_footer"] or c["kinds"] & {"legal", "contact"} else 0) \
            + sum(SIGNAL_WEIGHT[s] for s in sig) - (100 if c["supplier"] else 0)

    numbered = [c for c in cands.values() if c["numbers"]]
    real = sorted((c for c in numbered if not c["supplier"]),
                  key=lambda c: (-len(c["signals"]), -c["labeled"], -c["score"]))
    res["n_candidates"] = len(cands)
    min_sig_a = 2 if redirect else 1
    chosen, tier, status, reason = None, None, None, None

    distinct = len({d for c in numbered for d in c["numbers"]})
    if distinct > cfg.platform_distinct_numbers:
        status, reason = "platform", f"{distinct} different valid numbers on the site"
    elif real:
        top, others = real[0], real[1:]
        others_sig = max((len(o["signals"]) for o in others), default=0)
        if not others:
            chosen = top
            if top["labeled"]:
                tier = "A" if len(top["signals"]) >= min_sig_a else "B"
            else:
                tier = "B" if top["signals"] else None
            reason = "only number on the site"
        elif others_sig == 0 and len(top["signals"]) >= 2 and top["labeled"]:
            chosen, tier, reason = top, "A", f"{len(real)} numbers; the only corroborated one"
        elif others_sig == 0 and top["signals"]:
            chosen, tier, reason = top, "B", f"{len(real)} numbers; the only corroborated one (1 signal)"
        elif sum("kbo_contact" in c["signals"] for c in real) == 1 and "kbo_contact" in top["signals"] \
                and top["labeled"]:
            chosen, tier, reason = top, "B", f"{len(real)} numbers; the KBO contact field points to this one"
        else:
            status, reason = "ambiguous", f"{len(real)} numbers, several corroborated or none"
        if chosen and tier is None:
            chosen, status, reason = None, "no_evidence", "only an unlabelled number without corroboration"
    elif numbered:
        status, reason = "no_evidence", "only the numbers of a supplier or web designer"
    elif not_in_kbo:
        status, reason = "number_not_in_kbo", "labelled number not (or no longer) active in the KBO"
    else:
        contact = [c for c in cands.values() if "kbo_contact" in c["signals"]]
        if len(contact) == 1 and len(contact[0]["signals"]) >= 3:  # contact field + >= 2 on the site
            chosen, tier, reason = contact[0], "A", "domain in KBO contact field + corroboration on the site"
        elif len(contact) == 1 and len(contact[0]["signals"]) >= 2:
            chosen, tier, reason = contact[0], "B", "domain in KBO contact field + 1 corroboration"
        else:
            status, reason = "no_evidence", "no number and no KBO contact field with corroboration"

    natural = chosen is not None and (chosen["type"] or reg_type(reg, chosen["enterprise_number"])) == NATURAL_PERSON
    if chosen and natural:
        status, reason = "natural_person", "chosen enterprise is a natural person: not stored"
    elif chosen:
        status = "matched"
        res.update(enterprise_number=chosen["enterprise_number"], name=chosen["name"], score=chosen["score"],
                   signals=json.dumps(chosen["signals"]))
    res.update(status=status, tier=tier, reason=reason)
    res["evidence"] = json.dumps({
        "chosen": _evidence(chosen) if chosen and not natural else None,
        "not_in_kbo": not_in_kbo[:5],
        "redirect_domain": redirect,
    }, ensure_ascii=False)

    rows = []
    for c in cands.values():
        if (c["no_number"] and not c["signals"]) or \
                (c["type"] or reg_type(reg, c["enterprise_number"])) == NATURAL_PERSON:
            continue
        role = "chosen" if c is chosen else "supplier" if c["supplier"] else "alternative"
        rows.append((domain, c["enterprise_number"], role, tier if c is chosen else None, c["score"],
                     json.dumps(c["signals"]), json.dumps(_evidence(c), ensure_ascii=False)))
    return res, rows


def reg_type(reg: Register, ent: str) -> str | None:
    row = reg.conn.execute("SELECT TypeOfEnterprise FROM enterprise WHERE EnterpriseNumber = ?", (ent,)).fetchone()
    return row[0] if row else None


def _evidence(c: dict) -> dict:
    return {"numbers": sorted(c["numbers"]), "via": sorted(c["via"]), "labeled": c["labeled"],
            "occurrences": c["occurrences"], "in_footer": c["in_footer"], "in_jsonld": c["in_jsonld"],
            "credit_ctx": c["credit_ctx"], "domains_with_number": c["max_freq"], "page_kinds": sorted(c["kinds"]),
            "snippets": c["snippets"], "signals": c["sig_ev"], "name": c["name"]}


def run(db_path: str, cfg: CommonCrawlConfig, use_kbo_contact: bool = True) -> dict[tuple, int]:
    import zstandard

    prefix = "cc" if use_kbo_contact else "cc_eval"
    zd = zstandard.ZstdDecompressor()
    conn = sqlite3.connect(db_path)
    fetches = {r[0]: dict(zip(("domain", "status", "final_url", "redirect_domain", "source", "cc_status"), r))
               for r in conn.execute("SELECT domain, status, final_url, redirect_domain, source, cc_status "
                                     "FROM cc_fetch")}
    _log(f"match: {len(fetches):,} crawled domains")
    reg = Register(conn)
    contact_idx = reg.contact_domain_index() if use_kbo_contact else {}

    # pass 1: number frequencies over all crawled domains
    by_domain = {d: occurrences(d, load_pages(conn, d, zd)) if f["source"] != "none" else []
                 for d, f in fetches.items()}
    if use_kbo_contact:
        conn.executescript(NUMBER_SCHEMA)
        with conn:
            for occ in by_domain.values():
                conn.executemany("INSERT INTO cc_number VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)", occ)
    freq: dict[str, set] = defaultdict(set)
    for d, occ in by_domain.items():
        for o in occ:
            freq[o[1]].add(d)
    num_freq = {k: len(v) for k, v in freq.items()}
    _log(f"pass 1: {sum(map(len, by_domain.values())):,} number occurrences")

    # pass 2
    conn.executescript(result_schema(prefix))
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    stats: dict[tuple, int] = defaultdict(int)
    with conn:
        for i, d in enumerate(sorted(fetches), 1):
            res, rows = decide(d, fetches[d], load_pages(conn, d, zd), by_domain[d], reg, num_freq,
                               contact_idx, use_kbo_contact, cfg)
            res["run_at"] = now
            conn.execute(f"INSERT INTO {prefix}_result ({', '.join(res)}) VALUES ({', '.join('?' * len(res))})",
                         list(res.values()))
            conn.executemany(f"INSERT INTO {prefix}_candidate VALUES (?, ?, ?, ?, ?, ?, ?)", rows)
            stats[(res["status"], res["tier"])] += 1
            if i % 20_000 == 0:
                _log(f"pass 2: {i:,}/{len(fetches):,}")
    conn.close()
    return dict(stats)

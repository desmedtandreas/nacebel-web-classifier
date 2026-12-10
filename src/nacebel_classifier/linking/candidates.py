"""Candidate generation (thesis 5.2.2.1 and Listing 5.1).

Three sources, in order of how directly the address originates with the enterprise:

1. the registered web address,
2. the domain of a registered e-mail address, unless that domain is shared by more
   than `shared_domain_threshold` enterprises across the whole register,
3. every registered name (enterprise and establishments), normalised and combined
   with .be, .eu and .com.

A host reachable from several sources is attributed to the strongest one.
"""

from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass
from enum import IntEnum

from nacebel_classifier.config import LinkingConfig
from nacebel_classifier.linking.facts import EnterpriseFacts
from nacebel_classifier.linking.text import alnum


class Source(IntEnum):
    """Lower value = stronger source."""

    REGISTERED_WEB = 1
    EMAIL_DOMAIN = 2
    NAME = 3


@dataclass(frozen=True)
class Candidate:
    host: str          # bare host, without "www."
    source: Source


_HOST_OK = re.compile(r"^(?=.{4,253}$)([a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,63}$")


def normalize_host(value: str | None) -> str | None:
    """Reduce a registered URL or domain to a bare lower-case host, or None."""
    if not value:
        return None
    host = value.strip().lower()
    host = re.sub(r"^[a-z][a-z0-9+.-]*://", "", host)
    host = re.split(r"[/?#\s]", host, maxsplit=1)[0]
    host = host.rsplit("@", 1)[-1].split(":", 1)[0].strip(".")
    host = host.removeprefix("www.")
    return host if _HOST_OK.match(host) else None


def email_domain(value: str | None) -> str | None:
    if not value or "@" not in value:
        return None
    return normalize_host(value.rsplit("@", 1)[1])


def build_shared_domains(conn: sqlite3.Connection, threshold: int) -> set[str]:
    """Count, once over the whole register, the enterprises using each e-mail domain.

    Enterprise and establishment contacts are taken together and a domain is
    counted once per enterprise. Domains above the threshold are stored in
    ``shared_email_domain`` and never become candidates (66 domains in extract 424).
    """
    counts: dict[str, set[str]] = {}
    rows = conn.execute(
        """
        SELECT c.EntityNumber, c.Value FROM contact c
        WHERE c.ContactType = 'EMAIL' AND c.EntityContact = 'ENT'
        UNION ALL
        SELECT e.EnterpriseNumber, c.Value FROM contact c
        JOIN establishment e ON e.EstablishmentNumber = c.EntityNumber
        WHERE c.ContactType = 'EMAIL' AND c.EntityContact = 'EST'
        """
    )
    for enterprise, value in rows:
        domain = email_domain(value)
        if domain:
            counts.setdefault(domain, set()).add(enterprise)

    shared = {d: len(e) for d, e in counts.items() if len(e) > threshold}
    conn.execute("DROP TABLE IF EXISTS shared_email_domain")
    conn.execute("CREATE TABLE shared_email_domain (domain TEXT PRIMARY KEY, enterprises INTEGER)")
    conn.executemany("INSERT INTO shared_email_domain VALUES (?, ?)", shared.items())
    conn.commit()
    return set(shared)


def load_shared_domains(conn: sqlite3.Connection) -> set[str]:
    return {row[0] for row in conn.execute("SELECT domain FROM shared_email_domain")}


def generate(facts: EnterpriseFacts, shared_domains: set[str], cfg: LinkingConfig) -> list[Candidate]:
    """Candidates for one enterprise, strongest source first, deduplicated and capped."""
    raw: list[Candidate] = []
    raw += [Candidate(h, Source.REGISTERED_WEB) for h in map(normalize_host, facts.websites) if h]
    raw += [
        Candidate(d, Source.EMAIL_DOMAIN)
        for d in map(email_domain, facts.emails)
        if d and d not in shared_domains
    ]
    for name in facts.names:
        label = alnum(name)
        if label:
            raw += [Candidate(f"{label}.{tld}", Source.NAME) for tld in cfg.name_tlds]

    best: dict[str, Candidate] = {}
    for candidate in raw:
        if not _HOST_OK.match(candidate.host):
            continue
        current = best.get(candidate.host)
        if current is None or candidate.source < current.source:
            best[candidate.host] = candidate
    # dicts keep insertion order, so the order within one source is the register order
    ordered = sorted(best.values(), key=lambda c: c.source)
    return ordered[: cfg.max_candidates]

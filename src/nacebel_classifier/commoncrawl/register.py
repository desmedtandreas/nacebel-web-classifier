"""KBO lookups for matching: number -> enterprise, enterprise profiles, contact-domain index.

Reads the register tables as ``nacebel load-kbo`` stores them (CSV column names).
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from functools import lru_cache

from nacebel_classifier.commoncrawl.text import (
    email_to_domain,
    name_variants,
    norm_name,
    phone_key,
    to_enterprise,
    to_establishment,
    web_to_domain,
)

# Mail providers: an address there says nothing about the company's own domain.
FREE_MAIL = frozenset({
    "gmail.com", "googlemail.com", "hotmail.com", "hotmail.be", "hotmail.fr", "outlook.com",
    "outlook.be", "live.be", "live.com", "live.fr", "msn.com", "yahoo.com", "yahoo.fr",
    "yahoo.be", "icloud.com", "me.com", "mac.com", "telenet.be", "skynet.be", "proximus.be",
    "scarlet.be", "pandora.be", "belgacom.net", "base.be", "voo.be", "orange.be", "edpnet.be",
    "mail.be", "gmx.com", "gmx.net", "aol.com", "protonmail.com", "proton.me", "web.de",
    "free.fr", "orange.fr", "online.be", "tiscali.be", "advalvas.be", "hotmail.nl", "ziggo.nl",
})

OFFICIAL_NAME = "001"
DUTCH, FRENCH = "2", "1"


class Register:
    def __init__(self, conn: sqlite3.Connection):
        self.conn = conn
        self.enterprise_of = lru_cache(maxsize=200_000)(self._enterprise_of)
        self.profile = lru_cache(maxsize=50_000)(self._profile)

    def _enterprise_of(self, digits: str) -> tuple[str, str, str] | None:
        """10 digits -> (enterprise number, 'enterprise'|'establishment', TypeOfEnterprise)."""
        if digits[0] in "01":
            row = self.conn.execute("SELECT EnterpriseNumber, TypeOfEnterprise FROM enterprise "
                                    "WHERE EnterpriseNumber = ?", (to_enterprise(digits),)).fetchone()
            return (row[0], "enterprise", row[1]) if row else None
        row = self.conn.execute(
            "SELECT e.EnterpriseNumber, e.TypeOfEnterprise FROM establishment es "
            "JOIN enterprise e ON e.EnterpriseNumber = es.EnterpriseNumber "
            "WHERE es.EstablishmentNumber = ?", (to_establishment(digits),)).fetchone()
        return (row[0], "establishment", row[1]) if row else None

    def _profile(self, ent: str) -> dict:
        """Names, addresses, phones, e-mails and web domains of an enterprise and all its
        establishments."""
        c = self.conn
        ids = [ent] + [r[0] for r in c.execute(
            "SELECT EstablishmentNumber FROM establishment WHERE EnterpriseNumber = ?", (ent,))]
        marks = ",".join("?" * len(ids))
        row = c.execute(
            "SELECT Denomination FROM denomination WHERE EntityNumber = ? AND TypeOfDenomination = ? "
            "ORDER BY Language = ? DESC, Language = ? DESC, Language LIMIT 1",
            (ent, OFFICIAL_NAME, DUTCH, FRENCH)).fetchone()
        names = sorted({r[0] for r in c.execute(
            f"SELECT Denomination FROM denomination WHERE EntityNumber IN ({marks}) AND Denomination IS NOT NULL "
            f"AND Denomination != ''", ids)})
        addresses = [
            {"zip": z, "street": [s for s in {snl, sfr} if s], "house_number": hn}
            for z, snl, sfr, hn in c.execute(
                f"SELECT Zipcode, StreetNL, StreetFR, HouseNumber FROM address WHERE EntityNumber IN ({marks}) "
                f"AND (DateStrikingOff IS NULL OR DateStrikingOff = '')", ids)
        ]
        phones, emails, webs = set(), set(), set()
        for kind, value in c.execute(
                f"SELECT ContactType, Value FROM contact WHERE EntityNumber IN ({marks})", ids):
            if not value:
                continue
            if kind in ("TEL", "FAX"):
                if k := phone_key(value):
                    phones.add(k)
            elif kind == "EMAIL":
                emails.add(value.strip().strip("'\"").lower())
                d = email_to_domain(value)
                if d and d not in FREE_MAIL:
                    webs.add(d)
            elif kind == "WEB" and (d := web_to_domain(value)):
                webs.add(d)
        return {
            "enterprise_number": ent,
            "official_name": row[0] if row else None,
            "names": names,
            "names_norm": sorted({n for n in (norm_name(x) for x in name_variants(names)) if n}),
            "addresses": addresses,
            "phones": sorted(phones),
            "emails": sorted(emails),
            "web_domains": sorted(webs),
        }

    def contact_domain_index(self, kinds: tuple[str, ...] = ("WEB", "EMAIL")) -> dict[str, set[str]]:
        """domain -> enterprises giving it as WEB value and/or e-mail domain."""
        index: dict[str, set[str]] = defaultdict(set)
        marks = ",".join("?" * len(kinds))
        for ent, kind, value in self.conn.execute(
                "SELECT coalesce(es.EnterpriseNumber, c.EntityNumber), c.ContactType, c.Value FROM contact c "
                "LEFT JOIN establishment es ON es.EstablishmentNumber = c.EntityNumber "
                f"WHERE c.ContactType IN ({marks})", kinds):
            if not value:
                continue
            d = web_to_domain(value) if kind == "WEB" else email_to_domain(value)
            if d and d not in FREE_MAIL:
                index[d].add(ent)
        return index

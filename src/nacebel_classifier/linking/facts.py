"""Register facts about an enterprise, resolved upwards from its establishments.

Names, addresses and contact details are often filed only on an establishment
(4.2.3, 4.2.4), so every fact is collected at both levels and attached to the
enterprise.
"""

from __future__ import annotations

import sqlite3
from collections import defaultdict
from collections.abc import Iterable, Iterator
from dataclasses import dataclass, field


@dataclass(frozen=True)
class Address:
    zipcode: str
    streets: tuple[str, ...]          # Dutch and French spelling where both exist
    house_number: str | None = None


@dataclass
class EnterpriseFacts:
    number: str                       # dotted form, e.g. "0123.456.789"
    names: list[str] = field(default_factory=list)
    addresses: list[Address] = field(default_factory=list)
    phones: list[str] = field(default_factory=list)
    emails: list[str] = field(default_factory=list)
    websites: list[str] = field(default_factory=list)


# Old SQLite builds cap a statement at 999 parameters; each query uses the list twice.
_BATCH = 400


def _batched(items: list[str], size: int = _BATCH) -> Iterator[list[str]]:
    for i in range(0, len(items), size):
        yield items[i : i + size]


def _both_levels(select: str, table: str, where: str = "") -> str:
    """UNION of a fact registered on the enterprise and on one of its establishments."""
    extra = f" AND {where}" if where else ""
    return f"""
        SELECT t.EntityNumber AS ent, {select} FROM {table} t
        WHERE t.EntityNumber IN ({{ph}}){extra}
        UNION ALL
        SELECT e.EnterpriseNumber AS ent, {select} FROM {table} t
        JOIN establishment e ON e.EstablishmentNumber = t.EntityNumber
        WHERE e.EnterpriseNumber IN ({{ph}}){extra}
    """


_NAMES = _both_levels("t.Denomination", "denomination")
_ADDRESSES = _both_levels(
    "t.Zipcode, t.StreetNL, t.StreetFR, t.HouseNumber", "address", "t.DateStrikingOff IS NULL"
)
_CONTACTS = _both_levels("t.ContactType, t.Value", "contact")


def load_facts(conn: sqlite3.Connection, numbers: Iterable[str]) -> dict[str, EnterpriseFacts]:
    """Bulk-load the facts for many enterprises in a few batched queries."""
    numbers = list(numbers)
    facts = {n: EnterpriseFacts(number=n) for n in numbers}
    names: dict[str, list[str]] = defaultdict(list)

    for batch in _batched(numbers):
        ph = ", ".join("?" for _ in batch)
        args = batch + batch

        for ent, name in conn.execute(_NAMES.format(ph=ph), args):
            if name and name not in names[ent]:
                names[ent].append(name)

        for ent, zipcode, street_nl, street_fr, house in conn.execute(_ADDRESSES.format(ph=ph), args):
            streets = tuple(dict.fromkeys(s for s in (street_nl, street_fr) if s))
            if zipcode and streets:
                address = Address(zipcode, streets, house)
                if address not in facts[ent].addresses:
                    facts[ent].addresses.append(address)

        for ent, kind, value in conn.execute(_CONTACTS.format(ph=ph), args):
            if not value:
                continue
            target = {"TEL": facts[ent].phones, "EMAIL": facts[ent].emails, "WEB": facts[ent].websites}.get(kind)
            if target is not None and value not in target:
                target.append(value)

    for ent, ent_names in names.items():
        facts[ent].names = ent_names
    return facts

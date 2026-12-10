"""Candidate validation: does this page belong to this enterprise? (thesis 5.2.2.2)

A waterfall rather than a score. A page is accepted on the strongest signal found
and that signal is recorded with the confirmation:

1. enterprise number on the page (unique, close to conclusive)
2. a registered address on the page (strong, not unique)
3. a registered telephone number on the page (weakest)

Matching is exact on normalised text. No HTML parser is used: the values sought are
literal strings and the markup is often invalid (5.2.3.1).
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from enum import Enum

from nacebel_classifier.linking.facts import EnterpriseFacts
from nacebel_classifier.linking.text import words


class Evidence(str, Enum):
    ENTERPRISE_NUMBER = "enterprise_number"
    ADDRESS = "address"
    PHONE = "phone"


_SEP = r"[\s.\-/]?"


def enterprise_number_pattern(number: str) -> re.Pattern[str]:
    """0123.456.789, 0123456789 and 0123 456 789 (also inside BE/BTW/TVA prefixes)."""
    digits = re.sub(r"\D", "", number)
    if len(digits) != 10:
        raise ValueError(f"not an enterprise number: {number!r}")
    body = _SEP.join((digits[:4], digits[4:7], digits[7:]))
    return re.compile(rf"(?<!\d){body}(?!\d)")


def phone_pattern(value: str) -> re.Pattern[str] | None:
    """Match a Belgian number in national (09 123 45 67) or international
    (+32 9 123 45 67) notation, whatever separators sit between the digits.

    The number is reduced to its national significant number (no trunk zero, no
    country code); landlines have eight digits, mobiles nine.
    """
    digits = re.sub(r"\D", "", value or "")
    if len(digits) < 8:
        return None
    if digits.startswith("0032"):
        digits = digits[4:]
    elif digits.startswith("32") and len(digits) >= 10:
        digits = digits[2:]
    digits = digits.lstrip("0")
    if len(digits) < 7:
        return None
    sep = r"[\s.\-/()]*"
    body = sep.join(re.escape(d) for d in digits)
    prefix = rf"(?:0|00{sep}32{sep}(?:\(0\))?{sep}|\+{sep}32{sep}(?:\(0\))?{sep})?"
    return re.compile(rf"(?<!\d){prefix}{body}(?!\d)")


@dataclass(frozen=True)
class _AddressPattern:
    zipcode: re.Pattern[str]
    streets: tuple[str, ...]


@dataclass(frozen=True)
class Verifier:
    """Pre-compiled patterns for one enterprise."""

    number: re.Pattern[str]
    addresses: tuple[_AddressPattern, ...]
    phones: tuple[re.Pattern[str], ...]

    @classmethod
    def for_enterprise(cls, facts: EnterpriseFacts) -> Verifier:
        addresses = []
        for address in facts.addresses:
            streets = tuple(s for s in (words(street) for street in address.streets) if s)
            if streets:
                zipcode = re.compile(rf"(?<!\d){re.escape(address.zipcode.strip())}(?!\d)")
                addresses.append(_AddressPattern(zipcode, streets))
        phones = tuple(p for p in (phone_pattern(v) for v in facts.phones) if p)
        return cls(enterprise_number_pattern(facts.number), tuple(addresses), phones)

    def verify(self, page_text: str) -> Evidence | None:
        """Return the strongest evidence found on the page, or None."""
        if self.number.search(page_text):
            return Evidence.ENTERPRISE_NUMBER

        normalized = words(page_text)
        for address in self.addresses:
            if address.zipcode.search(normalized) and any(
                re.search(rf"\b{re.escape(street)}\b", normalized) for street in address.streets
            ):
                return Evidence.ADDRESS

        for phone in self.phones:
            if phone.search(page_text):
                return Evidence.PHONE
        return None

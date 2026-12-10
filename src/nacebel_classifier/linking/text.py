"""Text normalisation shared by candidate generation, verification and discovery.

The thesis uses exact matching on normalised text only (5.2.2.2): no fuzzy
thresholds. Normalisation is therefore the single place where variation in
writing is absorbed, and it is kept deliberately simple.
"""

from __future__ import annotations

import re
import unicodedata

_NON_ALNUM = re.compile(r"[^a-z0-9]")
_NON_ALNUM_SPACE = re.compile(r"[^a-z0-9 ]")
_SPACES = re.compile(r"\s+")


def ascii_lower(text: str | None) -> str:
    """Lower case with diacritics folded to ASCII (é -> e, ü -> u)."""
    if not text:
        return ""
    folded = unicodedata.normalize("NFKD", text).encode("ascii", "ignore").decode("ascii")
    return folded.lower()


def alnum(text: str | None) -> str:
    """ASCII lower case, every non-alphanumeric character removed.

    Used for domain names built from company names (5.2.2.1) and for the page-type
    tokens of discovered links (5.2.3.2): `algemene-voorwaarden`,
    `algemenevoorwaarden` and `/nl/algemene_voorwaarden` all reduce alike.
    """
    return _NON_ALNUM.sub("", ascii_lower(text))


def words(text: str | None) -> str:
    """ASCII lower case, punctuation removed, whitespace collapsed to one space."""
    return _SPACES.sub(" ", _NON_ALNUM_SPACE.sub(" ", ascii_lower(text))).strip()

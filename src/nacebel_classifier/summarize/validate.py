"""Output validation (thesis 5.4.3.2).

An output is accepted when it is non-empty and either

- a single paragraph without headers or bullet points (a summary), or
- exactly the fallback ``Insufficient information. REASON: <label>`` with one of the
  four labels of the closed vocabulary.

Anything else is ``invalid_format`` and triggers one retry.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

VALID = "valid"
INSUFFICIENT = "insufficient_information"
INVALID = "invalid_format"

_FALLBACK = re.compile(r"^'?insufficient information\.?\s*reason:\s*([a-z_]+)\s*'?\.?$", re.IGNORECASE)
_MARKUP_LINE = re.compile(r"^\s*(?:#{1,6}\s|[-*•]\s|\d+[.)]\s|\*\*[^*]+\*\*\s*:?\s*$)")


@dataclass(frozen=True)
class Verdict:
    outcome: str
    reason: str | None = None


def check(output: str | None, labels: tuple[str, ...]) -> Verdict:
    text = (output or "").strip()
    if not text:
        return Verdict(INVALID)

    fallback = _FALLBACK.match(text)
    if fallback:
        label = fallback.group(1).lower()
        return Verdict(INSUFFICIENT, label) if label in labels else Verdict(INVALID)
    if text.lower().startswith("insufficient information"):
        return Verdict(INVALID)                    # fallback with extra text or an unknown label

    paragraphs = re.split(r"\n\s*\n", text)
    if len(paragraphs) != 1 or any(_MARKUP_LINE.match(line) for line in text.splitlines()):
        return Verdict(INVALID)                    # more than one paragraph, headers or bullets
    return Verdict(VALID)

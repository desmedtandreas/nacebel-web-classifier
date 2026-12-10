"""The summarisation prompt (thesis 5.4.2.3), built from the seven components of
Grootendorst (2024): persona, instruction, context, format, audience, tone, data.

The wording is copied verbatim from the thesis. Persona, tone, audience and format
describe behaviour that holds for every company and go into the system prompt
(5.4.3.1, in the order of Listing 5.6); instruction and context are constant too but
sit in the user prompt, directly beside the data they apply to. The data component
is the only part that changes per company.
"""

from __future__ import annotations

PERSONA = (
    "You are an expert business analyst who writes concise, neutral descriptions of companies' "
    "core economic activities for use in an official industry classification system."
)

INSTRUCTION = (
    "Based only on the text provided below, write a description of the company's core economic "
    "activity: what it produces, sells, or provides as a service, and to whom. Do not include the "
    "company name, marketing language, opinions, or any information not present in the text."
)

CONTEXT = (
    "This description will be compared, using semantic similarity, against short official activity "
    "descriptions from the NACEBEL industry classification system. Write in the same style as those "
    "descriptions: factual, activity-focused, and free of promotional language."
)

FORMAT = (
    "Output exactly one paragraph of 3-5 sentences. Do not include a title, headers, bullet points, "
    "or any text besides the paragraph itself. Write in English, regardless of the input language. "
    "If the text does not contain enough information to determine the company's activity, output "
    "exactly: 'Insufficient information. REASON: <label>', where <label> is exactly one of: "
    "too_short (barely any text), no_clear_activity (there is text, but it does not describe what "
    "the company does), homepage_not_accessible (the page is a login screen, cookie wall, "
    "placeholder, error page or similar, so the real content is not shown), other (none of the "
    "above). Use only the label itself, without the explanation in brackets, and output nothing else."
)

AUDIENCE = (
    "The output will be read by an automated embedding and classification system, not a human "
    "reader, so prioritize precise economic-activity terminology over narrative flow or readability."
)

TONE = (
    "Neutral, factual, and formal. Avoid superlatives, subjective claims, or marketing phrasing "
    "(e.g., 'leading', 'innovative', 'best-in-class')."
)

SYSTEM_PROMPT = f"{TONE}\n\n{AUDIENCE}\n\n{FORMAT}\n\n{PERSONA}"   # order of Listing 5.6


def truncate_words(text: str, max_words: int) -> str:
    words = text.split()
    return text if len(words) <= max_words else " ".join(words[:max_words])


def truncate_chars(text: str | None, max_chars: int) -> str:
    return (text or "").strip()[:max_chars]


def user_prompt(text: str, title: str | None, meta: str | None, max_words: int, max_meta_chars: int) -> str:
    """Instruction and context, followed by the data component for one company."""
    return "\n\n".join((
        INSTRUCTION,
        CONTEXT,
        f"Page title: {truncate_chars(title, max_meta_chars)}",
        f"Meta description: {truncate_chars(meta, max_meta_chars)}",
        f"Website text:\n{truncate_words(text, max_words)}",
    ))

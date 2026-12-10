import sqlite3

from nacebel_classifier.config import SummarizeConfig
from nacebel_classifier.summarize.prompt import SYSTEM_PROMPT, user_prompt
from nacebel_classifier.summarize.runner import (
    ModelTimeout,
    summarize_enterprises,
    summarize_one,
)
from nacebel_classifier.summarize.validate import (
    INSUFFICIENT,
    INVALID,
    VALID,
    Verdict,
    check,
)

CFG = SummarizeConfig()
LABELS = CFG.fallback_labels
SUMMARY = ("Bakes and sells bread, pastries and cakes to private customers and catering businesses. "
           "Operates an artisanal bakery with a retail shop.")


def test_validation_rules() -> None:
    assert check(SUMMARY, LABELS).outcome == VALID
    assert check("Insufficient information. REASON: too_short", LABELS) == Verdict(INSUFFICIENT, "too_short")
    assert check("'Insufficient information. REASON: no_clear_activity'", LABELS).reason == "no_clear_activity"
    assert check("Insufficient information. REASON: something_else", LABELS).outcome == INVALID
    assert check("Insufficient information.", LABELS).outcome == INVALID
    assert check("", LABELS).outcome == INVALID
    assert check("## Summary\nBakes bread.", LABELS).outcome == INVALID
    assert check("- bread\n- cakes", LABELS).outcome == INVALID
    assert check("Bakes bread.\n\nAlso sells cakes.", LABELS).outcome == INVALID


def test_prompt_layout_and_limits() -> None:
    assert SYSTEM_PROMPT.startswith("Neutral, factual") and "expert business analyst" in SYSTEM_PROMPT
    prompt = user_prompt("woord " * 2000, "T" * 500, None, max_words=1500, max_meta_chars=300)
    assert prompt.startswith("Based only on the text provided below")
    assert prompt.count("woord") == 1500
    assert "T" * 300 + "\n" in prompt and "T" * 301 not in prompt


class Scripted:
    """Fake model returning scripted outputs; an exception instance is raised."""

    def __init__(self, *outputs) -> None:
        self.outputs = list(outputs)
        self.calls = 0

    def generate(self, system: str, user: str) -> str:
        self.calls += 1
        out = self.outputs.pop(0)
        if isinstance(out, Exception):
            raise out
        return out


def test_retry_once_then_flag() -> None:
    assert summarize_one(Scripted("# Title\n- x", SUMMARY), CFG, "tekst", None, None)[:4] == (VALID, None, SUMMARY, 2)
    assert summarize_one(Scripted(ModelTimeout(), SUMMARY), CFG, "tekst", None, None)[3] == 2
    model = Scripted("# bad", "# still bad", SUMMARY)
    outcome, _, _, attempts, _ = summarize_one(model, CFG, "tekst", None, None)
    assert (outcome, attempts, model.calls) == (INVALID, 2, 2)      # bounded: no third call


def test_checkpoint_and_resume() -> None:
    conn = sqlite3.connect(":memory:")
    conn.execute("CREATE TABLE page_content (enterprise_number TEXT, text TEXT, title TEXT, meta_description TEXT)")
    conn.executemany("INSERT INTO page_content VALUES (?, ?, ?, ?)",
                     [("A", "bakkerij brood", "Bakker", None), ("B", "x", None, None)])
    model = Scripted(SUMMARY, "Insufficient information. REASON: too_short")
    summarize_enterprises(conn, ["A", "B"], model, CFG)
    rows = {r[0]: r[1:] for r in conn.execute(
        "SELECT enterprise_number, outcome, reason, summary_lang, attempts FROM summary")}
    assert rows == {"A": (VALID, None, "en", 1), "B": (INSUFFICIENT, "too_short", None, 1)}

    summarize_enterprises(conn, ["A", "B"], Scripted(), CFG)       # nothing left: no model calls

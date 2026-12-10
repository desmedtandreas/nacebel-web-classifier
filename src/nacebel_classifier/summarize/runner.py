"""LLM summarisation of the extracted homepage text (thesis 5.4.3, Listing 5.6).

- Qwen2.5-7B-Instruct through a local Ollama, temperature 0 and a fixed seed;
- explicit limits instead of library defaults: input words, context window
  (`num_ctx`, Ollama's default of 4,096 tokens would truncate silently), generation
  length (`num_predict`), title/meta length and a per-call wall-clock timeout;
- every output is validated; a failed check or a timeout gets one more attempt,
  after which the company is flagged rather than retried indefinitely;
- one sequential job (the local model serves one request at a time anyway), with a
  checkpoint after every company so an interrupted run resumes where it stopped.
"""

from __future__ import annotations

import sqlite3
import time
from collections.abc import Iterable
from typing import Protocol

from langdetect import DetectorFactory, LangDetectException, detect

from nacebel_classifier.config import SummarizeConfig
from nacebel_classifier.summarize.prompt import SYSTEM_PROMPT, user_prompt
from nacebel_classifier.summarize.validate import INVALID, VALID, check

DetectorFactory.seed = 0

SCHEMA = """
CREATE TABLE IF NOT EXISTS summary (
    enterprise_number TEXT PRIMARY KEY,
    model TEXT, outcome TEXT, reason TEXT, summary TEXT,
    attempts INTEGER, duration_s REAL, source_words INTEGER, summary_lang TEXT);
"""


class ModelTimeout(Exception):
    pass


class ChatModel(Protocol):
    def generate(self, system: str, user: str) -> str: ...


class OllamaModel:
    """Thin wrapper around the Ollama chat API with the limits of 5.4.3.2."""

    def __init__(self, cfg: SummarizeConfig, host: str | None = None) -> None:
        import ollama

        self.cfg = cfg
        self._client = ollama.Client(host=host, timeout=cfg.timeout_s)

    def generate(self, system: str, user: str) -> str:
        import httpx

        try:
            response = self._client.chat(
                model=self.cfg.model,
                messages=[{"role": "system", "content": system}, {"role": "user", "content": user}],
                options={
                    "temperature": self.cfg.temperature,
                    "seed": self.cfg.seed,
                    "num_ctx": self.cfg.num_ctx,
                    "num_predict": self.cfg.num_predict,
                },
            )
        except httpx.TimeoutException as exc:
            raise ModelTimeout from exc
        return response["message"]["content"]


def _language(text: str) -> str | None:
    try:
        return detect(text)
    except LangDetectException:
        return None


def summarize_one(
    model: ChatModel, cfg: SummarizeConfig, text: str, title: str | None, meta: str | None
) -> tuple[str, str | None, str | None, int, float]:
    """Return (outcome, reason, output, attempts, duration in seconds)."""
    prompt = user_prompt(text, title, meta, cfg.max_input_words, cfg.max_meta_chars)
    started = time.monotonic()
    output: str | None = None
    verdict = check(None, cfg.fallback_labels)
    attempts = 0
    while attempts < cfg.max_attempts:
        attempts += 1
        try:
            output = model.generate(SYSTEM_PROMPT, prompt).strip()
        except ModelTimeout:
            output = ""
        verdict = check(output, cfg.fallback_labels)
        if verdict.outcome != INVALID:
            break
    return verdict.outcome, verdict.reason, output, attempts, time.monotonic() - started


def pending(conn: sqlite3.Connection, limit: int | None = None) -> list[str]:
    query = (
        "SELECT p.enterprise_number FROM page_content p "
        "LEFT JOIN summary s ON s.enterprise_number = p.enterprise_number "
        "WHERE p.text IS NOT NULL AND s.enterprise_number IS NULL ORDER BY p.enterprise_number"
    )
    if limit:
        query += f" LIMIT {int(limit)}"
    return [row[0] for row in conn.execute(query)]


def summarize_enterprises(
    conn: sqlite3.Connection, numbers: Iterable[str], model: ChatModel, cfg: SummarizeConfig,
    log_every: int = 25,
) -> None:
    """Summarise the given enterprises, skipping those already done. Also used by the
    evaluation step to summarise only its sample."""
    conn.executescript(SCHEMA)
    done = {row[0] for row in conn.execute("SELECT enterprise_number FROM summary")}
    todo = [n for n in numbers if n not in done]
    for i, number in enumerate(todo, start=1):
        row = conn.execute(
            "SELECT text, title, meta_description FROM page_content WHERE enterprise_number = ?", (number,)
        ).fetchone()
        if row is None or row[0] is None:
            continue
        text, title, meta = row
        outcome, reason, output, attempts, duration = summarize_one(model, cfg, text, title, meta)
        conn.execute(
            "INSERT INTO summary VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                number, cfg.model, outcome, reason, output, attempts, round(duration, 2),
                len(text.split()), _language(output) if outcome == VALID else None,
            ),
        )
        conn.commit()                                   # checkpoint after every company
        if i % log_every == 0 or i == len(todo):
            print(f"[{time.strftime('%H:%M:%S')}] summarised {i:,}/{len(todo):,}", flush=True)


def run(db_path: str, cfg: SummarizeConfig, limit: int | None = None, host: str | None = None) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    summarize_enterprises(conn, pending(conn, limit), OllamaModel(cfg, host), cfg)
    conn.close()

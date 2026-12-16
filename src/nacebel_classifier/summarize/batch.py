"""Summarise on another machine, such as a free Kaggle GPU notebook.

Not part of the thesis method: only a way to run the same step (5.4.3) faster. The
prompt, model settings, validation and retry rule are those of `runner.summarize_one`;
what changes is the hardware and that several companies are summarised at once.

1. `export_inputs` writes one JSON line per company with exactly the input the prompt
   uses: the text already cut to `max_input_words` (so the prompt is identical) plus
   the word count of the full text (the `source_words` column).
2. `summarize_file` reads that file on the GPU machine, sends the companies to one or
   more Ollama servers in parallel and appends every result as a JSON line. It skips
   companies already present in its output file or in earlier output files, and stops
   cleanly at a deadline so a time-limited session keeps what it finished.
3. `import_results` loads those lines into a table with the layout of `summary`.
"""

from __future__ import annotations

import gzip
import json
import sqlite3
import time
from collections.abc import Iterable, Iterator, Sequence
from concurrent.futures import FIRST_COMPLETED, ThreadPoolExecutor, wait
from pathlib import Path
from typing import IO

from nacebel_classifier.config import SummarizeConfig
from nacebel_classifier.summarize.prompt import truncate_words
from nacebel_classifier.summarize.runner import ChatModel, _language, summarize_one
from nacebel_classifier.summarize.validate import VALID

COLUMNS = ("enterprise_number", "model", "outcome", "reason", "summary",
           "attempts", "duration_s", "source_words", "summary_lang")


def _open(path: Path, mode: str) -> IO[str]:
    if path.suffix == ".gz":
        return gzip.open(path, mode + "t", encoding="utf-8")
    return path.open(mode, encoding="utf-8")


def _read_lines(path: Path) -> Iterator[dict]:
    with _open(path, "r") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:            # last line of a session cut off mid-write
                continue


def export_inputs(conn: sqlite3.Connection, path: Path, cfg: SummarizeConfig,
                  only_pending: bool = False) -> int:
    """Write the summarisation input of every company with homepage text."""
    query = ("SELECT p.enterprise_number, p.text, p.title, p.meta_description FROM page_content p "
             "WHERE p.text IS NOT NULL")
    if only_pending:
        query += (" AND NOT EXISTS (SELECT 1 FROM summary s "
                  "WHERE s.enterprise_number = p.enterprise_number)")
    query += " ORDER BY p.enterprise_number"
    n = 0
    with _open(path, "w") as fh:
        for number, text, title, meta in conn.execute(query):
            fh.write(json.dumps({
                "enterprise_number": number,
                "text": truncate_words(text, cfg.max_input_words),
                "source_words": len(text.split()),
                "title": title,
                "meta": meta,
            }, ensure_ascii=False) + "\n")
            n += 1
    return n


def done_numbers(paths: Iterable[Path]) -> set[str]:
    done: set[str] = set()
    for path in paths:
        if path.exists():
            done.update(row["enterprise_number"] for row in _read_lines(path))
    return done


def summarize_file(
    inputs: Path, output: Path, models: Sequence[ChatModel], cfg: SummarizeConfig,
    workers_per_model: int = 1, earlier_outputs: Iterable[Path] = (),
    deadline: float | None = None, limit: int | None = None, log_every: int = 250,
) -> int:
    """Summarise every company in `inputs` not yet in `output` or `earlier_outputs`.

    `deadline` is a `time.time()` value: no new company starts after it. Returns the
    number of companies summarised in this call."""
    done = done_numbers([output, *earlier_outputs])
    todo = [row for row in _read_lines(inputs) if row["enterprise_number"] not in done]
    if limit is not None:
        todo = todo[:limit]
    print(f"[{time.strftime('%H:%M:%S')}] {len(done):,} already done, {len(todo):,} to do", flush=True)

    slots = [model for model in models for _ in range(workers_per_model)]
    free = list(range(len(slots)))
    written = 0

    def work(slot: int, row: dict) -> dict:
        outcome, reason, out, attempts, duration = summarize_one(
            slots[slot], cfg, row["text"], row.get("title"), row.get("meta"))
        return {
            "enterprise_number": row["enterprise_number"], "model": cfg.model,
            "outcome": outcome, "reason": reason, "summary": out, "attempts": attempts,
            "duration_s": round(duration, 2), "source_words": row["source_words"],
            "summary_lang": _language(out) if outcome == VALID else None,
        }

    rows = iter(todo)
    with _open(output, "a") as fh, ThreadPoolExecutor(max_workers=len(slots)) as pool:
        running = {}

        def submit_next() -> bool:
            if deadline is not None and time.time() >= deadline:
                return False
            row = next(rows, None)
            if row is None:
                return False
            slot = free.pop()
            running[pool.submit(work, slot, row)] = slot
            return True

        while free and submit_next():
            pass
        while running:
            finished, _ = wait(running, return_when=FIRST_COMPLETED)
            for future in finished:
                free.append(running.pop(future))
                result = future.result()
                fh.write(json.dumps(result, ensure_ascii=False) + "\n")   # only this thread writes
                fh.flush()
                written += 1
                if written % log_every == 0 or written == len(todo):
                    print(f"[{time.strftime('%H:%M:%S')}] summarised {written:,}/{len(todo):,}",
                          flush=True)
                submit_next()
    if written < len(todo):
        print(f"[{time.strftime('%H:%M:%S')}] stopped at the deadline: {len(todo) - written:,} left",
              flush=True)
    return written


def import_results(conn: sqlite3.Connection, paths: Iterable[Path], table: str) -> int:
    """Load result lines into `table` (same columns as `summary`); later lines win."""
    if not table.isidentifier():
        raise ValueError(f"not a table name: {table!r}")
    conn.execute(
        f"CREATE TABLE IF NOT EXISTS {table} (enterprise_number TEXT PRIMARY KEY, model TEXT, "
        "outcome TEXT, reason TEXT, summary TEXT, attempts INTEGER, duration_s REAL, "
        "source_words INTEGER, summary_lang TEXT)"
    )
    n = 0
    for path in paths:
        for row in _read_lines(path):
            conn.execute(f"INSERT OR REPLACE INTO {table} VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
                         tuple(row.get(c) for c in COLUMNS))
            n += 1
    conn.commit()
    return n

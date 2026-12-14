"""Run retrieval and extraction over every confirmed website (thesis 5.3).

Resumable through ``page_content`` itself:

- no row yet                         -> waiting for the HTTP phase;
- phase 'http' and text IS NULL      -> waiting for the browser phase;
- text present, or phase 'browser'   -> done (a page that fails in the browser too is
  not retried, so a dead site does not cost a browser run on every restart).
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from concurrent.futures import BrokenExecutor, Executor
from dataclasses import asdict, replace

import aiohttp

from nacebel_classifier.config import ExtractionConfig
from nacebel_classifier.extraction.extract import PageContent, extract_page
from nacebel_classifier.extraction.retrieve import (
    BrowserFetcher,
    Retrieved,
    fetch_http,
    homepage_of,
)
from nacebel_classifier.resources import (
    process_pool,
    raise_open_file_limit,
    safe_concurrency,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS page_content (
    enterprise_number TEXT PRIMARY KEY,
    url TEXT, final_url TEXT, phase TEXT, outcome TEXT,
    text TEXT, word_count INTEGER, title TEXT, meta_description TEXT, og_type TEXT,
    has_json_ld INTEGER, declared_lang TEXT, detected_lang TEXT);
"""

_COLUMNS = (
    "enterprise_number", "url", "final_url", "phase", "outcome", "text", "word_count", "title",
    "meta_description", "og_type", "has_json_ld", "declared_lang", "detected_lang",
)


def _log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def _row(enterprise: str, phase: str, got: Retrieved, page: PageContent | None) -> tuple:
    values = {"enterprise_number": enterprise, "url": got.url, "final_url": got.final_url, "phase": phase}
    if page is None:
        values["outcome"] = "no_text" if got.outcome == "ok" else got.outcome
    else:
        values["outcome"] = "ok"
        values.update(asdict(page))
        values["has_json_ld"] = int(page.has_json_ld)
    return tuple(values.get(col) for col in _COLUMNS)


def _store(conn: sqlite3.Connection, rows: list[tuple]) -> None:
    placeholders = ", ".join("?" for _ in _COLUMNS)
    conn.executemany(f"INSERT OR REPLACE INTO page_content VALUES ({placeholders})", rows)
    conn.commit()


async def _extract_all(
    enterprise_urls: list[tuple[str, str]], phase: str, fetch, concurrency: int, pool: Executor
) -> list[tuple]:
    loop = asyncio.get_running_loop()
    sem = asyncio.Semaphore(concurrency)

    async def one(enterprise: str, url: str) -> tuple:
        async with sem:
            got = await fetch(url)
        page = None
        if got.markup:
            # parsing is CPU work: other processes, so it uses several cores and never blocks the loop
            try:
                page = await loop.run_in_executor(pool, extract_page, got.markup, got.final_url)
            except BrokenExecutor:         # the process pool died: every next page would fail too
                raise
            except Exception as exc:  # noqa: BLE001 - one odd page must not end the run
                _log(f"extraction failed for {enterprise}: {type(exc).__name__}: {exc}")
                got = replace(got, outcome="extract_error")
        return _row(enterprise, phase, got, page)

    return await asyncio.gather(*(one(e, u) for e, u in enterprise_urls))


async def run_async(
    db_path: str, cfg: ExtractionConfig, user_agent: str, limit: int | None = None,
    use_browser: bool = True, chunk_size: int = 1_000,
) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    limit_sql = f" LIMIT {int(limit)}" if limit else ""
    pool = process_pool(cfg.cpu_workers)
    http_concurrency = safe_concurrency(cfg.http_concurrency, raise_open_file_limit())

    # phase 1: plain HTTP for every confirmed website without a row yet
    pending = [
        (e, homepage_of(url))
        for e, url in conn.execute(
            "SELECT c.enterprise_number, c.url FROM link_confirmation c "
            "LEFT JOIN page_content p ON p.enterprise_number = c.enterprise_number "
            "WHERE p.enterprise_number IS NULL ORDER BY c.enterprise_number" + limit_sql
        )
    ]
    pending = [(e, u) for e, u in pending if u]
    _log(f"http phase: {len(pending):,} homepages")
    async with aiohttp.ClientSession(headers={"User-Agent": user_agent}) as session:
        async def fetch(url: str) -> Retrieved:
            return await fetch_http(session, url, cfg)

        for start in range(0, len(pending), chunk_size):
            rows = await _extract_all(pending[start : start + chunk_size], "http", fetch, http_concurrency, pool)
            _store(conn, rows)
            _log(f"http phase: {min(start + chunk_size, len(pending)):,}/{len(pending):,}")

    # phase 2: browser, only where the HTTP phase gave no usable text
    if use_browser:
        retry = conn.execute(
            "SELECT enterprise_number, url FROM page_content WHERE phase = 'http' AND text IS NULL "
            "ORDER BY enterprise_number"
        ).fetchall()
        _log(f"browser phase: {len(retry):,} homepages")
        if retry:
            async with BrowserFetcher(cfg, user_agent) as browser:
                for start in range(0, len(retry), chunk_size):
                    rows = await _extract_all(
                        retry[start : start + chunk_size], "browser", browser.fetch, cfg.browser_concurrency, pool
                    )
                    _store(conn, rows)
                    _log(f"browser phase: {min(start + chunk_size, len(retry)):,}/{len(retry):,}")

    pool.shutdown()
    usable, total = conn.execute(
        "SELECT SUM(text IS NOT NULL), COUNT(*) FROM page_content"
    ).fetchone()
    _log(f"usable text for {usable or 0:,} of {total:,} confirmed websites")
    conn.close()


def run(db_path: str, cfg: ExtractionConfig, user_agent: str, limit: int | None = None, use_browser: bool = True) -> None:
    asyncio.run(run_async(db_path, cfg, user_agent, limit, use_browser))

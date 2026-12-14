"""Run the linking passes over the study population and store every outcome.

Resumable: progress is kept per enterprise and per pass, so an interrupted run
simply starts again where it stopped. Everything needed for the tables of 5.2.4 is
stored, not only the confirmations: host outcomes (Table 5.1), request outcomes
(Table 5.2), robots.txt status and refusals (5.2.4.3).
"""

from __future__ import annotations

import asyncio
import sqlite3
import time
from collections.abc import Awaitable, Callable
from concurrent.futures import BrokenExecutor

from nacebel_classifier.config import LinkingConfig
from nacebel_classifier.linking import candidates as cand
from nacebel_classifier.linking.facts import load_facts
from nacebel_classifier.linking.net import DnsCache, Fetcher, make_session
from nacebel_classifier.linking.pipeline import Linker, LinkOutcome
from nacebel_classifier.linking.verify import Verifier
from nacebel_classifier.resources import (
    cpu_workers,
    process_pool,
    raise_open_file_limit,
    safe_concurrency,
)

SCHEMA = """
CREATE TABLE IF NOT EXISTS link_progress (
    enterprise_number TEXT, pass INTEGER, confirmed INTEGER,
    PRIMARY KEY (enterprise_number, pass));
CREATE TABLE IF NOT EXISTS link_confirmation (
    enterprise_number TEXT PRIMARY KEY, pass INTEGER, host TEXT, source INTEGER,
    url TEXT, evidence TEXT, route TEXT, page_type TEXT);
CREATE TABLE IF NOT EXISTS link_host (
    enterprise_number TEXT, host TEXT, source INTEGER, dns_status TEXT,
    content_scheme TEXT, abandoned INTEGER);
CREATE TABLE IF NOT EXISTS link_evaluation (
    enterprise_number TEXT, pass INTEGER, host TEXT, scheme TEXT, path TEXT, outcome TEXT);
CREATE TABLE IF NOT EXISTS link_robots_refusal (
    enterprise_number TEXT, pass INTEGER, host TEXT, scheme TEXT, path TEXT);
CREATE TABLE IF NOT EXISTS link_robots (
    host TEXT, scheme TEXT, status TEXT, crawl_delay REAL, PRIMARY KEY (host, scheme));
CREATE INDEX IF NOT EXISTS idx_link_host_ent ON link_host(enterprise_number);
"""


def _log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def _pending(conn: sqlite3.Connection, pass_no: int, limit: int | None) -> list[str]:
    if pass_no == 1:
        query = """
            SELECT p.enterprise_number FROM population p
            LEFT JOIN link_progress g ON g.enterprise_number = p.enterprise_number AND g.pass = 1
            WHERE g.enterprise_number IS NULL ORDER BY p.enterprise_number"""
    else:
        query = """
            SELECT g.enterprise_number FROM link_progress g
            LEFT JOIN link_progress g2 ON g2.enterprise_number = g.enterprise_number AND g2.pass = 2
            WHERE g.pass = 1 AND g.confirmed = 0 AND g2.enterprise_number IS NULL
              AND EXISTS (SELECT 1 FROM link_host h WHERE h.enterprise_number = g.enterprise_number
                          AND h.content_scheme IS NOT NULL)
            ORDER BY g.enterprise_number"""
    if limit:
        query += f" LIMIT {int(limit)}"
    return [row[0] for row in conn.execute(query)]


def _store(conn: sqlite3.Connection, pass_no: int, outcomes: list[LinkOutcome], fetcher: Fetcher) -> None:
    for out in outcomes:
        e = out.enterprise
        conn.execute("INSERT OR REPLACE INTO link_progress VALUES (?, ?, ?)", (e, pass_no, int(bool(out.confirmation))))
        if out.confirmation:
            c = out.confirmation
            conn.execute(
                "INSERT OR REPLACE INTO link_confirmation VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (e, pass_no, c.host, int(c.source), c.url, c.evidence.value, c.route, c.page_type),
            )
        if pass_no == 1:
            conn.executemany(
                "INSERT INTO link_host VALUES (?, ?, ?, ?, ?, ?)",
                [(e, h.host, int(h.source), h.dns_status, h.content_scheme, int(h.abandoned)) for h in out.hosts],
            )
        conn.executemany(
            "INSERT INTO link_evaluation VALUES (?, ?, ?, ?, ?, ?)", [(e, pass_no, *ev) for ev in out.evaluations]
        )
        conn.executemany(
            "INSERT INTO link_robots_refusal VALUES (?, ?, ?, ?, ?)", [(e, pass_no, *r) for r in out.refusals]
        )
    conn.executemany(
        "INSERT OR IGNORE INTO link_robots VALUES (?, ?, ?, ?)",
        [(host, scheme, r.status, r.crawl_delay) for host, scheme, r in fetcher.robots_seen()],
    )
    conn.commit()


async def _run_chunk(
    numbers: list[str], work: Callable[[str], Awaitable[LinkOutcome]], concurrency: int
) -> list[LinkOutcome]:
    """Outcomes of one chunk. An enterprise that raises is logged and left out, so one odd
    website cannot end a run of days; without a progress row it is retried on the next start."""
    sem = asyncio.Semaphore(concurrency)

    async def one(number: str) -> LinkOutcome | None:
        async with sem:
            try:
                return await work(number)
            except BrokenExecutor:         # the process pool died: every next enterprise would fail too
                raise
            except Exception as exc:  # noqa: BLE001 - logged and retried on the next start
                _log(f"skipped {number}, left pending: {type(exc).__name__}: {exc}")
                return None

    return [o for o in await asyncio.gather(*(one(n) for n in numbers)) if o is not None]


async def run_pass(
    db_path: str, pass_no: int, cfg: LinkingConfig, limit: int | None = None, chunk_size: int = 2_000
) -> None:
    conn = sqlite3.connect(db_path)
    conn.executescript(SCHEMA)
    if not conn.execute("SELECT name FROM sqlite_master WHERE name = 'shared_email_domain'").fetchone():
        _log("counting e-mail domains over the whole register")
        cand.build_shared_domains(conn, cfg.shared_domain_threshold)
    shared = cand.load_shared_domains(conn)

    pending = _pending(conn, pass_no, limit)
    open_files = raise_open_file_limit()
    requests = safe_concurrency(cfg.request_concurrency, open_files)
    pool = process_pool(cfg.cpu_workers)
    _log(f"pass {pass_no}: {len(pending):,} enterprises to process "
         f"({requests} concurrent requests, {cpu_workers(cfg.cpu_workers)} CPU workers, open-file limit {open_files})")

    async with make_session(cfg) as session:
        fetcher = Fetcher(session, cfg, requests)
        dns_cache = DnsCache(cfg.dns_lifetime_s, cfg.dns_concurrency, cfg.dns_nameservers)
        linker = Linker(fetcher, dns_cache, cfg, pool)
        done = confirmed = 0

        for start in range(0, len(pending), chunk_size):
            numbers = pending[start : start + chunk_size]
            facts = load_facts(conn, numbers)
            verifiers = {n: Verifier.for_enterprise(f) for n, f in facts.items()}

            if pass_no == 1:
                async def work(n: str, facts=facts, verifiers=verifiers) -> LinkOutcome:
                    return await linker.first_pass(n, cand.generate(facts[n], shared, cfg), verifiers[n])
            else:
                hosts: dict[str, list] = {}
                placeholders = ", ".join("?" for _ in numbers)
                for e, host, scheme, source in conn.execute(
                    f"""SELECT enterprise_number, host, content_scheme, source FROM link_host
                        WHERE content_scheme IS NOT NULL AND enterprise_number IN ({placeholders})""",
                    numbers,
                ):
                    hosts.setdefault(e, []).append((host, scheme, cand.Source(source)))

                async def work(n: str, hosts=hosts, verifiers=verifiers) -> LinkOutcome:
                    return await linker.second_pass(n, hosts.get(n, []), verifiers[n])

            outcomes = await _run_chunk(numbers, work, cfg.enterprise_concurrency)
            _store(conn, pass_no, outcomes, fetcher)
            done += len(outcomes)
            confirmed += sum(1 for o in outcomes if o.confirmation)
            message = f"pass {pass_no}: {done:,}/{len(pending):,} done, {confirmed:,} confirmed"
            if pass_no == 1:
                # validity check of 5.2.4.1: an overloaded resolver reports failures as
                # non-existent domains; the thesis run had 1.16 % temporary failures
                hosts = [h for o in outcomes for h in o.hosts]
                temp = sum(1 for h in hosts if h.dns_status == "temp_failure")
                share = temp / len(hosts) if hosts else 0.0
                message += f", DNS temporary failures {share:.1%}"
                if share > 0.03:
                    message += "  <-- resolver overloaded? lower dns_concurrency or set dns_nameservers"
            _log(message)
    pool.shutdown()
    conn.close()


def run(db_path: str, pass_no: int, cfg: LinkingConfig, limit: int | None = None) -> None:
    asyncio.run(run_pass(db_path, pass_no, cfg, limit))

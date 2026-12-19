"""The registered domains of one TLD seen by CommonCrawl, from its columnar index.

The index of a crawl is about 300 Parquet files sorted by SURT key ('be,example)/...').
Reading only their footers tells which files hold the TLD (usually two), so the query
touches a few row groups instead of the whole index. Result: table ``cc_domain``, one
row per domain with the crawls it appeared in.
"""

from __future__ import annotations

import gzip
import sqlite3
import time
import urllib.request

from nacebel_classifier.config import CommonCrawlConfig

DATA = "https://data.commoncrawl.org/"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cc_domain (
    domain TEXT PRIMARY KEY, crawls TEXT, pages INTEGER);
"""


def _log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


def index_files(crawl: str) -> list[str]:
    with urllib.request.urlopen(f"{DATA}crawl-data/{crawl}/cc-index-table.paths.gz", timeout=120) as r:
        paths = gzip.decompress(r.read()).decode().split()
    return [DATA + p for p in paths if "/subset=warc/" in p]


def surt_range(tld: str) -> tuple[str, str]:
    """All SURT keys of a TLD lie in [lo, hi)."""
    return f"{tld},", f"{tld}-"


def files_for_tld(con, files: list[str], tld: str) -> list[str]:
    lo, hi = surt_range(tld)
    keep = []
    for url in files:
        first, last = con.execute(
            "SELECT min(stats_min_value), max(stats_max_value) FROM parquet_metadata(?) "
            "WHERE path_in_schema = 'url_surtkey'", [url]).fetchone()
        if first < hi and last >= lo:
            keep.append(url)
    return keep


def domains_of_crawl(con, crawl: str, tld: str) -> list[tuple[str, int]]:
    """(registered domain, pages with HTTP 200) for one crawl."""
    files = files_for_tld(con, index_files(crawl), tld)
    _log(f"{crawl}: {len(files)} index files hold .{tld}")
    return count_domains(con, files, tld)


def count_domains(con, files: list[str], tld: str) -> list[tuple[str, int]]:
    lo, hi = surt_range(tld)
    return con.execute(
        "SELECT lower(url_host_registered_domain), count(*) FROM read_parquet(?) "
        "WHERE url_surtkey >= ? AND url_surtkey < ? AND fetch_status = 200 "
        "AND url_host_registered_domain IS NOT NULL GROUP BY 1", [files, lo, hi]).fetchall()


def merge(per_crawl: dict[str, list[tuple[str, int]]], tld: str, excluded: set[str]) -> list[tuple[str, str, int]]:
    """One row per domain: the crawls it was seen in (newest first) and its page count."""
    seen: dict[str, list] = {}
    for crawl in sorted(per_crawl, reverse=True):
        for domain, pages in per_crawl[crawl]:
            if not domain.endswith(f".{tld}") or domain in excluded:
                continue
            row = seen.setdefault(domain, [[], 0])
            row[0].append(crawl)
            row[1] += pages
    return [(d, ",".join(c), n) for d, (c, n) in sorted(seen.items())]


def build(conn: sqlite3.Connection, cfg: CommonCrawlConfig) -> int:
    import duckdb

    con = duckdb.connect()
    con.execute("INSTALL httpfs; LOAD httpfs; SET threads = 2;")  # the server rate-limits eager clients
    per_crawl = {crawl: domains_of_crawl(con, crawl, cfg.tld) for crawl in cfg.crawls}
    rows = merge(per_crawl, cfg.tld, set(cfg.excluded_domains))
    conn.executescript(SCHEMA)
    conn.execute("DELETE FROM cc_domain")
    conn.executemany("INSERT INTO cc_domain VALUES (?, ?, ?)", rows)
    conn.commit()
    return len(rows)

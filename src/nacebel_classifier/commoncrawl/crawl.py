"""Live crawl of the CommonCrawl domains, with the CommonCrawl archive as fallback.

Per domain: the homepage plus at most ``max_subpages`` legal, contact and about pages
linked from it, fetched one after another with a short pause. Only what matching needs is
kept (visible text, footer text, JSON-LD, e-mails, phones; zstd-compressed), not the HTML.
Resumable: domains already in ``cc_fetch`` are skipped.

The fallback (``--fallback``) takes the domains whose live crawl failed or gave almost no
text and looks for the same page types in the crawls the domain appeared in.
"""

from __future__ import annotations

import asyncio
import gc
import io
import json
import os
import re
import shutil
import sqlite3
import time
from concurrent.futures import Executor, ThreadPoolExecutor
from urllib.parse import urljoin, urlsplit
from urllib.robotparser import RobotFileParser

from nacebel_classifier.commoncrawl.text import (
    find_emails,
    find_phones,
    registered_domain,
)
from nacebel_classifier.config import CommonCrawlConfig
from nacebel_classifier.resources import (
    process_pool,
    raise_open_file_limit,
    safe_concurrency,
)

ROBOTS_TOKEN = "nacebel-web-classifier"
ARCHIVE = "https://data.commoncrawl.org/"

SCHEMA = """
CREATE TABLE IF NOT EXISTS cc_fetch (
    domain          TEXT PRIMARY KEY,
    status          TEXT,      -- ok | parked | thin | dns_error | connect_error | timeout | tls_error
                               -- | http_error | not_html | robots_blocked | error
    http_status     INTEGER,
    final_url       TEXT,
    redirect_domain TEXT,      -- registered domain after redirects, if different
    source          TEXT,      -- live | cc | none
    pages           INTEGER,
    error           TEXT,
    fetched_at      TEXT,
    cc_status       TEXT       -- set by the archive fallback
);
CREATE TABLE IF NOT EXISTS cc_page (
    id          INTEGER PRIMARY KEY,
    domain      TEXT NOT NULL,
    url         TEXT NOT NULL,
    source      TEXT NOT NULL,   -- live | cc:<crawl id>
    http_status INTEGER,
    kind        TEXT,            -- home | legal | contact | about
    title       TEXT,
    site_name   TEXT,
    text_z      BLOB,
    footer_z    BLOB,
    jsonld_z    BLOB,
    emails      TEXT,            -- JSON
    phones      TEXT,            -- JSON
    fetched_at  TEXT
);
CREATE INDEX IF NOT EXISTS idx_cc_page_domain ON cc_page(domain);
"""


def _log(message: str) -> None:
    print(f"[{time.strftime('%Y-%m-%d %H:%M:%S')}] {message}", flush=True)


# --- HTML -> text --------------------------------------------------------------------
_PARKED_RE = re.compile(
    r"(domain (?:name )?(?:is|may be) for sale|buy this domain|this domain is for sale|"
    r"domein(?:naam)? (?:is )?te koop|ce (?:nom de )?domaine est (?:a|à) vendre|"
    r"domain parking|parkingcrew|sedoparking|sedo\.com|dan\.com|hugedomains|afternic|"
    r"this domain (?:has been|is) registered|deze domeinnaam is geregistreerd|"
    r"is geregistreerd (?:bij|via)|ce domaine a été (?:enregistré|réservé)|"
    r"default web ?site page|welcome to nginx|apache2 (?:ubuntu|debian) default page|"
    r"plesk default page|^\s*index of /|future home of something quite cool)",
    re.IGNORECASE | re.MULTILINE,
)
# A hoster's placeholder ("site en construction ... OVHcloud"): only when the page is short.
_HOSTER_RE = re.compile(r"ovhcloud|one\.com|combell|hostinger|strato|godaddy|nameweb|versio|vimexx|"
                        r"mijndomein|transip|ionos|registrar|hosting", re.IGNORECASE)
_CONSTRUCTION_RE = re.compile(r"en construction|under construction|in aanbouw|in opbouw|coming soon|"
                              r"binnenkort online|bientôt en ligne|geparkeerd|parked", re.IGNORECASE)


def is_parked(title: str, text: str) -> bool:
    head = title + "\n" + text[:3000]
    if _PARKED_RE.search(head):
        return True
    return len(text) < 2500 and bool(_HOSTER_RE.search(head)) and bool(_CONSTRUCTION_RE.search(head))


LINK_KEYWORDS = [  # (regex on href + anchor text, weight, kind)
    (re.compile(r"mentions[\s\-_]*l[eé]gales|impressum|colofon|colophon|disclaimer|juridisch|legal|wettelijk|"
                r"informations?[\s\-_]*l[eé]gales|wettelijke[\s\-_]*vermelding", re.IGNORECASE), 5, "legal"),
    (re.compile(r"privacy|gdpr|rgpd|avg|vie[\s\-_]*priv[eé]e|donn[eé]es[\s\-_]*personnelles", re.IGNORECASE), 4, "legal"),
    (re.compile(r"voorwaarden|conditions|terms|cgv|cgu|verkoop|vente", re.IGNORECASE), 4, "legal"),
    (re.compile(r"contact", re.IGNORECASE), 4, "contact"),
    (re.compile(r"over[\s\-_]*(?:ons|mij)|about|qui[\s\-_]*sommes|a[\s\-_]*propos|wie[\s\-_]*zijn|bedrijf|"
                r"entreprise|company", re.IGNORECASE), 2, "about"),
    (re.compile(r"cookie", re.IGNORECASE), 1, "legal"),
]
_SKIP_EXT = re.compile(r"\.(pdf|jpe?g|png|gif|svg|webp|zip|docx?|xlsx?|pptx?|mp4|mp3|ics)(\?|$)", re.IGNORECASE)


def decode(raw: bytes, content_type: str | None) -> str:
    enc = None
    if content_type:
        m = re.search(r"charset=([\w\-]+)", content_type, re.IGNORECASE)
        if m:
            enc = m.group(1)
    if not enc:
        m = re.search(rb"<meta[^>]+charset=[\"']?([\w\-]+)", raw[:4096], re.IGNORECASE)
        if m:
            enc = m.group(1).decode("ascii", "ignore")
    try:
        return raw.decode(enc or "utf-8", errors="replace")
    except LookupError:
        return raw.decode("utf-8", errors="replace")


def parse_html(html: str, base_url: str, max_text: int) -> dict:
    from selectolax.lexbor import LexborHTMLParser

    tree = LexborHTMLParser(html)
    jsonld = [n.text(deep=True) for n in tree.css('script[type="application/ld+json"]')]
    title_node = tree.css_first("title")
    title = " ".join(title_node.text().split()) if title_node else ""
    node = tree.css_first('meta[property="og:site_name"]')
    site_name = (node.attributes.get("content") or "") if node else ""
    links, mail_tel = [], []
    for a in tree.css("a[href]"):
        href = (a.attributes.get("href") or "").strip()
        if href.lower().startswith(("mailto:", "tel:")):
            mail_tel.append(href)
            continue
        links.append((urljoin(base_url, href), " ".join(a.text().split())[:80]))
    for sel in ("script", "style", "noscript", "svg", "template", "iframe"):
        for n in tree.css(sel):
            n.decompose()
    footer_parts = [t for n in tree.css('footer, [class*="footer" i], [id*="footer" i]')
                    if (t := n.text(separator=" "))]
    body = tree.body or tree.root
    text = body.text(separator=" ") if body else ""
    text = re.sub(r"[ \t\r\f\v\xa0]+", " ", text)
    text = re.sub(r"\n\s*", "\n", text).strip()
    footer = re.sub(r"\s+", " ", " ".join(footer_parts)).strip()
    extra = " ".join(mail_tel)
    return {
        "title": title[:300], "site_name": site_name[:200],
        "text": text[:max_text], "footer": footer[:20_000], "jsonld": "\n".join(jsonld)[:50_000],
        "emails": sorted(find_emails(text + " " + extra.replace("mailto:", " ")))[:50],
        "phones": sorted(find_phones(text + " " + extra.replace("tel:", " ")))[:50],
        "links": links, "parked": is_parked(title, text),
    }


def pick_subpages(links: list[tuple[str, str]], site_domain: str, home_url: str,
                  max_pages: int, max_per_kind: int) -> list[tuple[str, str]]:
    scored: dict[str, tuple[float, str]] = {}
    for url, anchor in links:
        parts = urlsplit(url)
        if parts.scheme not in ("http", "https") or not parts.hostname:
            continue
        if registered_domain(parts.hostname) != site_domain or _SKIP_EXT.search(parts.path):
            continue
        clean = parts._replace(fragment="").geturl()
        if clean.rstrip("/") == home_url.rstrip("/"):
            continue
        hay = f"{parts.path} {parts.query} {anchor}"
        best, kind = 0, None
        for rx, weight, k in LINK_KEYWORDS:
            if rx.search(hay) and weight > best:
                best, kind = weight, k
        if best and (clean not in scored or scored[clean][0] < best):
            scored[clean] = (best - len(parts.path) / 1000, kind)  # shorter path slightly better
    out, kinds = [], {}
    for url, (_, kind) in sorted(scored.items(), key=lambda kv: -kv[1][0]):
        if kinds.get(kind, 0) >= max_per_kind:
            continue
        kinds[kind] = kinds.get(kind, 0) + 1
        out.append((url, kind))
        if len(out) >= max_pages:
            break
    return out


def parse_page(html: str | bytes, base_url: str, ctype: str | None, site_domain: str | None,
               limits: tuple[int, int, int]) -> dict:
    """Runs in a worker process: decode, parse, compress and (for a homepage) pick the
    subpages. Returns only what the main process needs."""
    import zstandard

    max_text, max_pages, max_per_kind = limits
    if isinstance(html, bytes):
        html = decode(html, ctype)
    p = parse_html(html, base_url, max_text)
    zc = zstandard.ZstdCompressor(level=3)
    out = {k: p[k] for k in ("title", "site_name", "emails", "phones", "parked")}
    out["text_len"] = len(p["text"])
    out["text_z"] = zc.compress(p["text"].encode())
    out["footer_z"] = zc.compress(p["footer"].encode())
    out["jsonld_z"] = zc.compress(p["jsonld"].encode())
    if site_domain:
        out["subpages"] = pick_subpages(p["links"], site_domain, base_url, max_pages, max_per_kind)
    return out


class Parser:
    """Parses in a process pool (or inline when none is given, as in the tests)."""

    def __init__(self, cfg: CommonCrawlConfig, pool: Executor | None = None):
        self.limits = (cfg.max_text_chars, cfg.max_subpages, cfg.max_subpages_per_kind)
        self.pool = pool

    async def __call__(self, html, base_url, ctype=None, site_domain=None) -> dict:
        if self.pool is None:
            return parse_page(html, base_url, ctype, site_domain, self.limits)
        return await asyncio.get_running_loop().run_in_executor(
            self.pool, parse_page, html, base_url, ctype, site_domain, self.limits)


# --- storage ------------------------------------------------------------------------
def save(conn: sqlite3.Connection, res: dict) -> None:
    now = time.strftime("%Y-%m-%dT%H:%M:%S")
    with conn:
        conn.execute(
            "INSERT OR REPLACE INTO cc_fetch(domain, status, http_status, final_url, redirect_domain, source, "
            "pages, error, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (res["domain"], res["status"], res.get("http_status"), res.get("final_url"),
             res.get("redirect_domain"), res["source"], len(res["pages"]), res.get("error"), now))
        add_pages(conn, res["domain"], res["pages"], now)


def add_pages(conn: sqlite3.Connection, domain: str, pages: list[dict], now: str) -> None:
    conn.executemany(
        "INSERT INTO cc_page(domain, url, source, http_status, kind, title, site_name, text_z, footer_z, "
        "jsonld_z, emails, phones, fetched_at) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        [(domain, p["url"], p["source"], p.get("http_status"), p["kind"], p["title"], p["site_name"],
          p["text_z"], p["footer_z"], p["jsonld_z"], json.dumps(p["emails"]), json.dumps(p["phones"]), now)
         for p in pages])


# --- live crawl ---------------------------------------------------------------------
class FetchError(Exception):
    def __init__(self, status: str, msg: str = "", http_status: int | None = None):
        super().__init__(msg)
        self.status, self.msg, self.http_status = status, msg, http_status


async def fetch(client, url: str, max_bytes: int):
    import httpx

    try:
        async with client.stream("GET", url) as r:
            ctype = r.headers.get("content-type", "")
            if r.status_code >= 400:
                raise FetchError("http_error", f"HTTP {r.status_code}", r.status_code)
            if ctype and "html" not in ctype.lower():
                raise FetchError("not_html", ctype, r.status_code)
            buf = bytearray()
            async for chunk in r.aiter_bytes():
                buf += chunk
                if len(buf) > max_bytes:
                    break
            return r, bytes(buf), ctype
    except FetchError:
        raise
    except httpx.ConnectError as e:
        s = str(e).lower()
        if "certificate" in s or "ssl" in s or "tls" in s:
            raise FetchError("tls_error", str(e)[:200]) from e
        if "nodename" in s or "name or service" in s or "getaddrinfo" in s or "name resolution" in s:
            raise FetchError("dns_error", str(e)[:200]) from e
        raise FetchError("connect_error", str(e)[:200]) from e
    except httpx.TimeoutException as e:
        raise FetchError("timeout", type(e).__name__) from e
    except httpx.TooManyRedirects as e:
        raise FetchError("http_error", "too many redirects") from e
    except (httpx.HTTPError, UnicodeError, ValueError) as e:
        raise FetchError("error", f"{type(e).__name__}: {str(e)[:200]}") from e


class Robots:
    def __init__(self, client):
        self.client, self.cache = client, {}

    async def allowed(self, url: str) -> bool:
        p = urlsplit(url)
        key = f"{p.scheme}://{p.netloc}"
        if key not in self.cache:
            rp = RobotFileParser()
            try:
                r = await self.client.get(key + "/robots.txt", timeout=10)
                if r.status_code >= 400 or "html" in r.headers.get("content-type", ""):
                    rp.allow_all = True
                else:
                    rp.parse(r.text.splitlines())
            except Exception:  # noqa: BLE001 - unreachable robots.txt: no known restrictions
                rp.allow_all = True
            self.cache[key] = rp
        return self.cache[key].can_fetch(ROBOTS_TOKEN, url)


async def crawl_domain(client, domain: str, cfg: CommonCrawlConfig, parse: Parser) -> dict:
    res = {"domain": domain, "source": "none", "pages": [], "status": "error"}
    robots = Robots(client)
    last_err, home = None, None
    for start in (f"https://{domain}/", f"https://www.{domain}/", f"http://{domain}/"):
        try:
            if not await robots.allowed(start):
                last_err = FetchError("robots_blocked", start)
                continue
            r, raw, ctype = await fetch(client, start, cfg.max_page_bytes)
            home = (str(r.url), r.status_code, raw, ctype)
            break
        except FetchError as e:
            last_err = e  # a DNS error on the bare domain: www may still exist
    if home is None:
        res["status"] = last_err.status if last_err else "error"
        res["error"] = last_err.msg if last_err else None
        res["http_status"] = last_err.http_status if last_err else None
        return res

    final_url, status_code, raw, ctype = home
    site_domain = registered_domain(urlsplit(final_url).hostname or domain)
    res.update(final_url=final_url, http_status=status_code, source="live",
               redirect_domain=site_domain if site_domain != domain else None)
    parsed = await parse(raw, final_url, ctype, site_domain)
    subpages = parsed.pop("subpages")
    res["pages"].append({**parsed, "url": final_url, "kind": "home", "source": "live", "http_status": status_code})
    if parsed["parked"]:
        res["status"] = "parked"
        return res

    t0 = time.monotonic()
    for url, kind in subpages:
        if time.monotonic() - t0 > cfg.domain_budget_s:
            break
        await asyncio.sleep(cfg.per_request_delay_s)
        try:
            if not await robots.allowed(url):
                continue
            r, sub_raw, sub_ctype = await fetch(client, url, cfg.max_page_bytes)
        except FetchError:
            continue
        if registered_domain(urlsplit(str(r.url)).hostname or "") != site_domain:
            continue  # the subpage leads to another domain
        p = await parse(sub_raw, str(r.url), sub_ctype)
        res["pages"].append({**p, "url": str(r.url), "kind": kind, "source": "live", "http_status": r.status_code})

    res["status"] = "ok" if sum(p["text_len"] for p in res["pages"]) >= cfg.thin_text_chars else "thin"
    return res


def _disk_ok(path: str, cfg: CommonCrawlConfig) -> bool:
    return shutil.disk_usage(path).free > cfg.min_free_disk_gb * 1024**3


async def run_live(db_path: str, cfg: CommonCrawlConfig, user_agent: str, limit: int | None = None) -> None:
    import httpx

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    conn.executescript(SCHEMA)
    todo = [d for (d,) in conn.execute(
        "SELECT domain FROM cc_domain WHERE domain NOT IN (SELECT domain FROM cc_fetch) ORDER BY domain")]
    if limit:
        todo = todo[:limit]
    gc.collect()
    gc.freeze()  # fixed lists need not be walked by the garbage collector again and again
    concurrency = safe_concurrency(cfg.live_concurrency, raise_open_file_limit() // 3)
    _log(f"live: {len(todo):,} domains to crawl, {concurrency} at a time")
    loop = asyncio.get_running_loop()
    loop.set_default_executor(ThreadPoolExecutor(max_workers=128))  # DNS lookups run in threads
    pool = process_pool(cfg.parse_workers)
    parse = Parser(cfg, pool)
    limits = httpx.Limits(max_connections=concurrency * 2, max_keepalive_connections=concurrency)
    timeout = httpx.Timeout(cfg.request_timeout_s, connect=cfg.connect_timeout_s)
    headers = {"User-Agent": user_agent, "Accept-Language": "nl-BE,nl;q=0.9,fr;q=0.8,en;q=0.5"}
    queue: asyncio.Queue[str] = asyncio.Queue()
    for d in todo:
        queue.put_nowait(d)
    stop = asyncio.Event()
    stats: dict[str, int] = {}
    t0 = time.monotonic()

    # One shared connection pool, but a client (= cookie jar) per domain: a shared jar grows
    # with every site and is walked on every request, which slowed the earlier crawl down.
    transport = httpx.AsyncHTTPTransport(limits=limits)
    async with transport:
        async def worker() -> None:
            while not stop.is_set():
                try:
                    d = queue.get_nowait()
                except asyncio.QueueEmpty:
                    return
                client = httpx.AsyncClient(transport=transport, headers=headers, follow_redirects=True,
                                           max_redirects=5, timeout=timeout)
                try:
                    res = await asyncio.wait_for(crawl_domain(client, d, cfg, parse), cfg.domain_budget_s + 60)
                except TimeoutError:
                    res = {"domain": d, "source": "none", "pages": [], "status": "timeout", "error": "domain budget"}
                except Exception as e:  # noqa: BLE001 - one domain must not end the run
                    res = {"domain": d, "source": "none", "pages": [], "status": "error",
                           "error": f"{type(e).__name__}: {str(e)[:200]}"}
                save(conn, res)
                stats[res["status"]] = stats.get(res["status"], 0) + 1
                n = sum(stats.values())
                if n % 1000 == 0:
                    _log(f"live: {n:,}/{len(todo):,}  {n / (time.monotonic() - t0):.1f} domains/s  "
                         f"{dict(sorted(stats.items()))}")
                    if not _disk_ok(os.path.dirname(os.path.abspath(db_path)), cfg):
                        _log("less free disk than configured: crawl stopped (resumable)")
                        stop.set()

        await asyncio.gather(*(worker() for _ in range(concurrency)))
    pool.shutdown()
    _log(f"live done: {dict(sorted(stats.items()))} in {time.monotonic() - t0:.0f} s")
    conn.close()


# --- archive fallback ---------------------------------------------------------------
FALLBACK_STATUSES = ("dns_error", "connect_error", "timeout", "tls_error", "http_error", "not_html",
                     "robots_blocked", "error", "thin")


def cc_pick(records: list[dict], domain: str, max_pages: int, max_per_kind: int) -> list[tuple[dict, str]]:
    """The homepage and the best legal/contact/about pages among a domain's captures."""
    homes, scored = [], {}
    for rec in records:
        u = urlsplit(rec["url"])
        if registered_domain(u.hostname or "") != domain:
            continue
        if u.path in ("", "/") and not u.query:
            homes.append(rec)
            continue
        best, kind = 0, None
        for rx, weight, k in LINK_KEYWORDS:
            if rx.search(u.path + " " + u.query) and weight > best:
                best, kind = weight, k
        if best and not _SKIP_EXT.search(u.path):
            key = u.path.rstrip("/")
            if key not in scored or scored[key][0] < best:
                scored[key] = (best - len(u.path) / 1000, kind, rec)
    if not homes:  # homepage only captured as a redirect: the shortest URL stands in
        rest = [r for r in records if registered_domain(urlsplit(r["url"]).hostname or "") == domain
                and not _SKIP_EXT.search(urlsplit(r["url"]).path)]
        if rest:
            homes = [min(rest, key=lambda r: len(r["url"]))]
    out = []
    if homes:  # prefer https and www, as an ordinary visitor would get
        homes.sort(key=lambda r: (not r["url"].startswith("https"), "www." not in r["url"]))
        out.append((homes[0], "home"))
    kinds: dict[str, int] = {}
    for _, kind, rec in sorted(scored.values(), key=lambda t: -t[0]):
        if kinds.get(kind, 0) >= max_per_kind:
            continue
        kinds[kind] = kinds.get(kind, 0) + 1
        out.append((rec, kind))
        if len(out) >= 1 + max_pages:
            break
    return out


async def cc_captures(client, crawl: str, domain: str) -> list[dict]:
    """HTML captures with status 200 of a domain in one crawl."""
    import httpx

    from nacebel_classifier.commoncrawl.ccindex import get_index

    for attempt in range(4):
        try:
            records = await get_index(crawl).lookup(client, domain)
            break
        except httpx.HTTPError:
            await asyncio.sleep(5 * (attempt + 1))
    else:
        raise FetchError("cc_index_unavailable")
    return [r for r in records if str(r.get("status")) == "200"
            and "html" in (r.get("mime-detected") or r.get("mime") or "")]


async def cc_fetch_record(client, rec: dict, max_bytes: int) -> str | None:
    import httpx
    from warcio.archiveiterator import ArchiveIterator

    off, ln = int(rec["offset"]), int(rec["length"])
    for attempt in range(4):
        try:
            r = await client.get(ARCHIVE + rec["filename"], headers={"Range": f"bytes={off}-{off + ln - 1}"},
                                 timeout=60)
            if r.status_code in (403, 429, 503):  # rate limited: wait longer each time
                await asyncio.sleep(30 * (attempt + 1))
                continue
            r.raise_for_status()
            for record in ArchiveIterator(io.BytesIO(r.content)):
                if record.rec_type == "response":
                    raw = record.content_stream().read(max_bytes)
                    ctype = record.http_headers.get_header("Content-Type") if record.http_headers else None
                    return decode(raw, ctype)
            return None
        except httpx.HTTPError:
            await asyncio.sleep(3 * (attempt + 1))
    return None


async def run_fallback(db_path: str, cfg: CommonCrawlConfig, user_agent: str) -> None:
    import httpx
    import zstandard

    from nacebel_classifier.commoncrawl.ccindex import get_index

    conn = sqlite3.connect(db_path)
    conn.execute("PRAGMA journal_mode=WAL")
    marks = ",".join("?" * len(FALLBACK_STATUSES))
    todo = conn.execute(
        f"SELECT f.domain, f.status, d.crawls FROM cc_fetch f JOIN cc_domain d USING (domain) "
        f"WHERE f.cc_status IS NULL AND f.status IN ({marks})", FALLBACK_STATUSES).fetchall()
    _log(f"fallback: {len(todo):,} domains")
    for crawl in sorted({c for *_, crawls in todo for c in crawls.split(",")}):
        await asyncio.get_running_loop().run_in_executor(None, get_index(crawl).ensure_loaded)
        _log(f"fallback: index of {crawl} loaded")
    parse = Parser(cfg, None)  # few pages: parsing inline is fine
    sem = asyncio.Semaphore(cfg.fallback_concurrency)
    stats: dict[str, int] = {}
    zd = zstandard.ZstdDecompressor()

    async with httpx.AsyncClient(headers={"User-Agent": user_agent}, follow_redirects=True) as client:
        async def one(domain: str, live_status: str, crawls: str) -> None:
            async with sem:
                pages, cc_status = [], "no_captures"
                try:
                    for crawl in crawls.split(","):
                        picks = cc_pick(await cc_captures(client, crawl, domain), domain,
                                        cfg.max_subpages, cfg.max_subpages_per_kind)
                        for rec, kind in picks:
                            html = await cc_fetch_record(client, rec, cfg.max_page_bytes)
                            if not html:
                                continue
                            p = await parse(html, rec["url"])
                            if kind == "home" and p["parked"]:
                                cc_status, pages = "parked", []
                                break
                            pages.append({**p, "url": rec["url"], "kind": kind, "source": f"cc:{crawl}",
                                          "http_status": int(rec.get("status", 200))})
                        if pages or cc_status == "parked":
                            break
                    if pages:
                        cc_status = "ok"
                except FetchError as e:
                    cc_status = e.status
                except Exception as e:  # noqa: BLE001
                    cc_status = f"error:{type(e).__name__}"
                if live_status == "thin" and pages:
                    # replace only if the archived version really has more text (script-rendered
                    # sites are usually just as empty in CommonCrawl)
                    live_len = sum(len(zd.decompress(t)) for (t,) in conn.execute(
                        "SELECT text_z FROM cc_page WHERE domain = ?", (domain,)) if t)
                    if sum(p["text_len"] for p in pages) <= max(cfg.thin_text_chars, 2 * live_len):
                        pages, cc_status = [], "not_better"
                with conn:
                    if live_status == "thin" and pages:
                        conn.execute("DELETE FROM cc_page WHERE domain = ?", (domain,))
                    add_pages(conn, domain, pages, time.strftime("%Y-%m-%dT%H:%M:%S"))
                    conn.execute(
                        "UPDATE cc_fetch SET cc_status = ?, source = CASE WHEN ? THEN 'cc' ELSE source END, "
                        "pages = (SELECT count(*) FROM cc_page WHERE domain = ?) WHERE domain = ?",
                        (cc_status, bool(pages), domain, domain))
                stats[cc_status] = stats.get(cc_status, 0) + 1
                if sum(stats.values()) % 250 == 0:
                    _log(f"fallback: {sum(stats.values()):,}/{len(todo):,} {stats}")

        await asyncio.gather(*(one(*row) for row in todo))
    _log(f"fallback done: {stats}")
    conn.close()


def run(db_path: str, cfg: CommonCrawlConfig, user_agent: str, fallback: bool = False,
        limit: int | None = None) -> None:
    if fallback:
        asyncio.run(run_fallback(db_path, cfg, user_agent))
    else:
        asyncio.run(run_live(db_path, cfg, user_agent, limit))

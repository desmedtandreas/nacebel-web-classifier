import asyncio
import sqlite3
from concurrent.futures import ThreadPoolExecutor
from dataclasses import replace
from pathlib import Path

import pytest
from aiohttp import web

from nacebel_classifier.config import ExtractionConfig
from nacebel_classifier.extraction.extract import extract_page
from nacebel_classifier.extraction.retrieve import homepage_of
from nacebel_classifier.extraction.runner import run_async

BODY = (
    "Wij zijn een familiebakkerij in Antwerpen. Elke ochtend bakken wij vers brood, "
    "pistolets en taarten met ambachtelijke ingrediënten voor particulieren en horeca."
)

STATIC = f"""<!doctype html><html lang="en"><head><title>Bakkerij De Smet</title>
<meta name="description" content="Ambachtelijke bakker">
<meta property="og:type" content="website">
<script type="application/ld+json">{{"@type": "Bakery"}}</script></head>
<body><nav>Home | Over ons | Contact</nav><main><article><p>{BODY}</p></article></main>
<footer>Cookies | Privacy</footer></body></html>"""

# The text only appears after a script has run: invisible to plain HTTP.
SCRIPTED = f"""<!doctype html><html><head><title>App</title></head><body><div id="app"></div>
<script>document.getElementById('app').innerHTML = '<main><article><p>{BODY}</p></article></main>';</script>
</body></html>"""


def test_extract_page_text_metadata_and_languages() -> None:
    page = extract_page(STATIC, "https://bakkerij.be/")
    assert page is not None
    assert "familiebakkerij" in page.text and "Cookies" not in page.text
    assert (page.title, page.meta_description, page.og_type) == ("Bakkerij De Smet", "Ambachtelijke bakker", "website")
    assert page.has_json_ld
    assert page.declared_lang == "en" and page.detected_lang == "nl"   # declared language is wrong
    assert extract_page("<html><body><img src='x.png'></body></html>") is None


def test_homepage_of() -> None:
    assert homepage_of("https://www.shop.be/nl/algemene-voorwaarden?x=1") == "https://www.shop.be/"


async def _scenario(db: Path, use_browser: bool) -> set[str]:
    seen_agents: set[str] = set()

    async def handler(request: web.Request) -> web.Response:
        seen_agents.add(request.headers.get("User-Agent", ""))
        pages = {"/static/": STATIC, "/scripted/": SCRIPTED}
        if request.path not in pages:
            return web.Response(status=404)
        return web.Response(text=pages[request.path], content_type="text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]

    # homepage_of keeps scheme and host only, so each "site" gets its own host alias
    conn = sqlite3.connect(db)
    conn.execute("CREATE TABLE link_confirmation (enterprise_number TEXT, url TEXT)")
    base = f"http://127.0.0.1:{port}"
    conn.executemany(
        "INSERT INTO link_confirmation VALUES (?, ?)",
        [("A", f"{base}/static/"), ("B", f"{base}/scripted/"), ("C", f"{base}/missing/")],
    )
    conn.commit()
    conn.close()

    import nacebel_classifier.extraction.runner as r
    original = r.homepage_of
    r.homepage_of = lambda url: url          # serve the three test pages from one local host
    try:
        cfg = replace(ExtractionConfig(), browser_wait_s=0.2)
        await run_async(str(db), cfg, "test-agent/1.0", use_browser=use_browser)
    finally:
        r.homepage_of = original
        await runner.cleanup()
    return seen_agents


def _rows(db: Path) -> dict[str, tuple]:
    with sqlite3.connect(db) as conn:
        return {r[0]: r[1:] for r in conn.execute(
            "SELECT enterprise_number, phase, outcome, text IS NOT NULL FROM page_content")}


def test_http_phase_only(tmp_path: Path) -> None:
    db = tmp_path / "kbo.db"
    agents = asyncio.run(_scenario(db, use_browser=False))
    assert agents == {"test-agent/1.0"}
    rows = _rows(db)
    assert rows["A"] == ("http", "ok", 1)
    assert rows["B"] == ("http", "no_text", 0)
    assert rows["C"] == ("http", "http_404", 0)


def _raise_on_page(markup: str, url: str | None = None):
    raise ValueError("odd page")


def test_failing_page_does_not_end_the_run(monkeypatch: pytest.MonkeyPatch) -> None:
    import nacebel_classifier.extraction.runner as r
    from nacebel_classifier.extraction.retrieve import Retrieved

    async def fetch(url: str) -> Retrieved:
        return Retrieved(url, url, "ok", STATIC)

    monkeypatch.setattr(r, "extract_page", _raise_on_page)
    with ThreadPoolExecutor(1) as pool:
        rows = asyncio.run(r._extract_all([("A", "https://a.be/")], "http", fetch, 1, pool))
    row = dict(zip(r._COLUMNS, rows[0], strict=True))
    assert (row["outcome"], row["text"]) == ("extract_error", None)


def _chromium_available() -> bool:
    try:
        from playwright.sync_api import Error, sync_playwright
    except ImportError:
        return False
    try:
        with sync_playwright() as p:
            p.chromium.launch(headless=True).close()
        return True
    except Error:
        return False


@pytest.mark.skipif(not _chromium_available(), reason="headless Chromium not installed")
def test_browser_recovers_scripted_page(tmp_path: Path) -> None:
    db = tmp_path / "kbo.db"
    asyncio.run(_scenario(db, use_browser=True))
    rows = _rows(db)
    assert rows["A"] == ("http", "ok", 1)          # not retried
    assert rows["B"] == ("browser", "ok", 1)       # recovered by rendering
    assert rows["C"] == ("browser", "http_404", 0)  # retried, still failing, not retried again

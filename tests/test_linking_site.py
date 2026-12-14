"""End-to-end check of both passes against a small local website."""

import asyncio
from dataclasses import replace
from urllib.parse import urlsplit

from aiohttp import web

from nacebel_classifier.config import LinkingConfig
from nacebel_classifier.linking.candidates import Candidate, Source
from nacebel_classifier.linking.facts import EnterpriseFacts
from nacebel_classifier.linking.net import DnsStatus, Fetcher, make_session
from nacebel_classifier.linking.pipeline import Linker, Route
from nacebel_classifier.linking.verify import Evidence, Verifier

NUMBER = "0123.456.789"

PAGES = {
    "/": '<a href="/nl/juridische-info">Algemene voorwaarden</a><a href="/geheim">Privacy</a>',
    "/contact": "Mail ons gerust.",
    "/nl/juridische-info": f"Ondernemingsnummer BE {NUMBER}",
    "/geheim": f"BTW {NUMBER}",
    "/robots.txt": "User-agent: *\nDisallow: /geheim\n",
}


class FakeDns:
    async def lookup(self, host: str) -> str:
        return DnsStatus.NXDOMAIN if host.startswith("www.") else DnsStatus.OK


async def _serve() -> tuple[web.AppRunner, str]:
    async def handler(request: web.Request) -> web.Response:
        body = PAGES.get(request.path)
        if body is None:
            return web.Response(status=404)
        return web.Response(text=body, content_type="text/plain" if request.path.endswith(".txt") else "text/html")

    app = web.Application()
    app.router.add_get("/{tail:.*}", handler)
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    port = site._server.sockets[0].getsockname()[1]
    return runner, f"127.0.0.1:{port}"


async def _scenario(executor=None) -> None:
    runner, host = await _serve()
    cfg = replace(LinkingConfig(), schemes=("http",), min_interval_per_host_s=0.0)
    verifier = Verifier.for_enterprise(EnterpriseFacts(number=NUMBER))
    try:
        async with make_session(cfg) as session:
            linker = Linker(Fetcher(session, cfg, 10), FakeDns(), cfg, executor)

            first = await linker.first_pass("E1", [Candidate(host, Source.NAME)], verifier)
            assert first.confirmation is None
            content = [h for h in first.hosts if h.content_scheme]
            assert [(h.host, h.content_scheme) for h in content] == [(host, "http")]
            assert {(p, o) for _, _, p, o in first.evaluations} == {("", "content"), ("/contact", "content")}

            second = await linker.second_pass("E1", [(host, "http", Source.NAME)], verifier)
            c = second.confirmation
            assert c is not None
            assert (c.route, c.page_type, c.evidence) == (Route.LINK_SCORED, "terms", Evidence.ENTERPRISE_NUMBER)
            assert c.url.endswith("/nl/juridische-info")
    finally:
        await runner.cleanup()


async def _robots_scenario() -> None:
    """A page refused by robots.txt is logged as a refusal and never requested."""
    original = PAGES["/"]
    PAGES["/"] = '<a href="/geheim">Privacy</a>'
    runner, host = await _serve()
    cfg = replace(LinkingConfig(), schemes=("http",), min_interval_per_host_s=0.0)
    verifier = Verifier.for_enterprise(EnterpriseFacts(number=NUMBER))
    try:
        async with make_session(cfg) as session:
            linker = Linker(Fetcher(session, cfg, 10), FakeDns(), cfg)
            out = await linker.second_pass("E1", [(host, "http", Source.NAME)], verifier)
            assert out.confirmation is None
            assert (host, "http", "/geheim") in out.refusals
            assert all(path != "/geheim" for _, _, path, _ in out.evaluations)
    finally:
        PAGES["/"] = original
        await runner.cleanup()


async def _crawl_delay_scenario() -> None:
    """A host asking for more than the limit is abandoned in pass 2 too, without waiting."""
    original = PAGES["/robots.txt"]
    PAGES["/robots.txt"] = "User-agent: *\nCrawl-delay: 86400\n"
    runner, host = await _serve()
    cfg = replace(LinkingConfig(), schemes=("http",), min_interval_per_host_s=0.0)
    verifier = Verifier.for_enterprise(EnterpriseFacts(number=NUMBER))
    try:
        async with make_session(cfg) as session:
            linker = Linker(Fetcher(session, cfg, 10), FakeDns(), cfg)
            out = await asyncio.wait_for(linker.second_pass("E1", [(host, "http", Source.NAME)], verifier), 5)
            assert out.confirmation is None and out.evaluations == []
    finally:
        PAGES["/robots.txt"] = original
        await runner.cleanup()


def test_excessive_crawl_delay_is_not_waited_out_in_pass_two() -> None:
    asyncio.run(_crawl_delay_scenario())


async def _many_sitemaps_scenario() -> None:
    """Only the first few sitemaps declared in robots.txt are tried."""
    original = dict(PAGES)
    runner, host = await _serve()
    PAGES["/"] = "Welkom"
    PAGES["/robots.txt"] = "\n".join(f"Sitemap: http://{host}/sitemap{i}.xml" for i in range(300))
    cfg = replace(LinkingConfig(), schemes=("http",), min_interval_per_host_s=0.0)
    verifier = Verifier.for_enterprise(EnterpriseFacts(number=NUMBER))
    try:
        async with make_session(cfg) as session:
            linker = Linker(Fetcher(session, cfg, 10), FakeDns(), cfg)
            linker._same_host_path = lambda url, _host: urlsplit(url).path   # the test host has a port
            out = await linker.second_pass("E1", [(host, "http", Source.NAME)], verifier)
            tried = [path for _, _, path, _ in out.evaluations if "sitemap" in path]
            assert tried == [f"/sitemap{i}.xml" for i in range(cfg.max_declared_sitemaps)]
    finally:
        PAGES.clear()
        PAGES.update(original)
        await runner.cleanup()


def test_declared_sitemaps_are_capped() -> None:
    asyncio.run(_many_sitemaps_scenario())


def test_two_passes_against_local_site() -> None:
    asyncio.run(_scenario())


def test_two_passes_with_cpu_work_in_other_processes() -> None:
    """Verification and link parsing run in a process pool on a real run."""
    from nacebel_classifier.resources import process_pool

    with process_pool(2) as pool:
        asyncio.run(_scenario(pool))


def test_open_file_limit_is_raised() -> None:
    from nacebel_classifier.resources import raise_open_file_limit, safe_concurrency

    limit = raise_open_file_limit(4096)
    assert limit >= 256
    assert safe_concurrency(300, 256) == 128 and safe_concurrency(300, 8192) == 300


def test_robots_refusal_is_logged() -> None:
    asyncio.run(_robots_scenario())

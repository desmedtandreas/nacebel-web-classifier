"""Enterprise-to-website linking, final implementation (thesis 5.2.3.5, Listing 5.5).

Two passes over the cohort:

- **Pass 1** (*which address is the site?*): every candidate host, bare and with
  ``www.``, is resolved; every host that resolves is requested at the homepage and at
  ``/contact`` and the text is validated. The first confirmation ends the work for
  that enterprise.
- **Pass 2** (*which page of that site proves it?*): for enterprises left unconfirmed
  that had at least one host returning content, each such host is revisited,
  strongest source first. The homepage is read again (control arm, route
  ``homepage_retry``), its internal links are classified, ranked and the best four
  visited (``link_scored``), and if that does not confirm, the sitemap is consulted
  (``sitemap_scored``).

Browser rendering and redirect following are not part of the final implementation
(5.2.3.3).
"""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from concurrent.futures import Executor
from dataclasses import dataclass, field
from typing import Any
from urllib.parse import urlsplit

from nacebel_classifier.config import LinkingConfig
from nacebel_classifier.linking.candidates import Candidate, Source
from nacebel_classifier.linking.discovery import (
    DiscoveredPage,
    links_from_html,
    rank,
    urls_from_sitemap,
)
from nacebel_classifier.linking.net import DnsCache, DnsStatus, Fetcher, FetchResult
from nacebel_classifier.linking.verify import Evidence, Verifier


class Route:
    FIXED_PATH = "fixed_path"
    HOMEPAGE_RETRY = "homepage_retry"
    LINK_SCORED = "link_scored"
    SITEMAP_SCORED = "sitemap_scored"


@dataclass(frozen=True)
class Confirmation:
    host: str
    source: Source
    url: str
    evidence: Evidence
    route: str
    page_type: str | None = None


@dataclass(frozen=True)
class HostRecord:
    host: str                      # as requested, possibly with "www."
    source: Source
    dns_status: str
    content_scheme: str | None     # scheme on which a page returned content, if any
    abandoned: bool = False        # crawl delay above the limit


@dataclass
class LinkOutcome:
    enterprise: str
    confirmation: Confirmation | None = None
    hosts: list[HostRecord] = field(default_factory=list)
    evaluations: list[tuple[str, str, str, str]] = field(default_factory=list)  # host, scheme, path, outcome
    refusals: list[tuple[str, str, str]] = field(default_factory=list)          # host, scheme, path


class Linker:
    def __init__(
        self, fetcher: Fetcher, dns_cache: DnsCache, cfg: LinkingConfig, executor: Executor | None = None
    ) -> None:
        self.fetcher = fetcher
        self.dns = dns_cache
        self.cfg = cfg
        self.executor = executor

    async def _cpu(self, fn: Callable[..., Any], *args: Any) -> Any:
        """Run page-level CPU work (regexes over up to 3 MB) off the event loop, so one
        large page cannot stall the open requests into false timeouts."""
        if self.executor is None:
            return fn(*args)
        return await asyncio.get_running_loop().run_in_executor(self.executor, fn, *args)

    async def _request(
        self, out: LinkOutcome, scheme: str, host: str, path: str, max_bytes: int | None = None
    ) -> FetchResult | None:
        """robots.txt check, fetch and log one evaluation. None if robots refuses."""
        rules = await self.fetcher.robots(scheme, host)
        if not rules.allows(f"{scheme}://{host}{path or '/'}"):
            out.refusals.append((host, scheme, path))
            return None
        result = await self.fetcher.fetch(scheme, host, path, max_bytes or self.cfg.max_page_bytes)
        out.evaluations.append((host, scheme, path, result.outcome))
        return result

    # -- pass 1 ---------------------------------------------------------------
    async def first_pass(self, enterprise: str, candidates: list[Candidate], verifier: Verifier) -> LinkOutcome:
        out = LinkOutcome(enterprise)
        for candidate in candidates:
            for host in (candidate.host, f"www.{candidate.host}"):
                status = await self.dns.lookup(host)
                if status != DnsStatus.OK:
                    out.hosts.append(HostRecord(host, candidate.source, status, None))
                    continue
                confirmation, record = await self._fixed_paths(out, host, candidate.source, verifier)
                out.hosts.append(record)
                if confirmation:
                    out.confirmation = confirmation
                    return out
        return out

    async def _fixed_paths(
        self, out: LinkOutcome, host: str, source: Source, verifier: Verifier
    ) -> tuple[Confirmation | None, HostRecord]:
        content_scheme: str | None = None
        for scheme in self.cfg.schemes:
            rules = await self.fetcher.robots(scheme, host)
            if rules.crawl_delay > self.cfg.max_crawl_delay_s:
                return None, HostRecord(host, source, DnsStatus.OK, content_scheme, abandoned=True)
            for path in self.cfg.fixed_paths:
                result = await self._request(out, scheme, host, path)
                if result is None:
                    continue
                if not result.has_content:
                    if not result.outcome.isdigit():
                        break                  # transport failure: other paths on this scheme fail alike
                    continue
                content_scheme = content_scheme or scheme
                evidence = await self._cpu(verifier.verify, result.text)
                if evidence:
                    confirmation = Confirmation(host, source, result.url, evidence, Route.FIXED_PATH)
                    return confirmation, HostRecord(host, source, DnsStatus.OK, content_scheme)
            if content_scheme:
                break                          # content on this scheme: do not try the other one
        return None, HostRecord(host, source, DnsStatus.OK, content_scheme)

    # -- pass 2 ---------------------------------------------------------------
    async def second_pass(
        self, enterprise: str, content_hosts: list[tuple[str, str, Source]], verifier: Verifier
    ) -> LinkOutcome:
        """`content_hosts`: (host, scheme, source) that returned content in pass 1."""
        out = LinkOutcome(enterprise)
        for host, scheme, source in sorted(content_hosts, key=lambda h: h[2]):
            confirmation = await self._discover(out, host, scheme, source, verifier)
            if confirmation:
                out.confirmation = confirmation
                return out
        return out

    async def _visit(
        self, out: LinkOutcome, host: str, scheme: str, source: Source, pages: list[DiscoveredPage],
        verifier: Verifier, route: str,
    ) -> Confirmation | None:
        for page in pages:
            result = await self._request(out, scheme, host, page.path)
            if result and result.has_content:
                evidence = await self._cpu(verifier.verify, result.text)
                if evidence:
                    return Confirmation(host, source, result.url, evidence, route, page.page_type)
        return None

    async def _discover(
        self, out: LinkOutcome, host: str, scheme: str, source: Source, verifier: Verifier
    ) -> Confirmation | None:
        # robots.txt is read again in this pass and may differ from pass 1 (unreachable then,
        # changed since). Without this check a delay of a day would be waited out.
        rules = await self.fetcher.robots(scheme, host)
        if rules.crawl_delay > self.cfg.max_crawl_delay_s:
            return None

        base = f"{scheme}://{host}/"
        homepage = await self._request(out, scheme, host, "")
        if homepage is None or not homepage.has_content:
            return None

        # control arm: the identical request that failed in pass 1
        evidence = await self._cpu(verifier.verify, homepage.text)
        if evidence:
            return Confirmation(host, source, homepage.url, evidence, Route.HOMEPAGE_RETRY)

        tried = set(self.cfg.fixed_paths)
        links = await self._cpu(links_from_html, homepage.url or base, homepage.text)
        ranked = rank(links, self.cfg.page_type_priority, self.cfg.max_discovered_pages, exclude=tried)
        confirmation = await self._visit(out, host, scheme, source, ranked, verifier, Route.LINK_SCORED)
        if confirmation:
            return confirmation

        tried |= {p.path for p in ranked}
        sitemap_pages = await self._sitemap_pages(out, host, scheme, base, tried)
        return await self._visit(out, host, scheme, source, sitemap_pages, verifier, Route.SITEMAP_SCORED)

    async def _sitemap_pages(
        self, out: LinkOutcome, host: str, scheme: str, base: str, exclude: set[str]
    ) -> list[DiscoveredPage]:
        """Pages from the first sitemap found: declared in robots.txt, else the
        conventional locations. A sitemap index is followed one level down."""
        rules = await self.fetcher.robots(scheme, host)
        declared = [self._same_host_path(url, host) for url in rules.sitemaps]
        usable = list(dict.fromkeys(p for p in declared if p))
        locations = usable[: self.cfg.max_declared_sitemaps] or list(self.cfg.sitemap_paths)

        for location in locations:
            xml = await self._request(out, scheme, host, location, self.cfg.sitemap_max_bytes)
            if xml is None or not xml.has_content or "<loc" not in xml.text.lower():
                continue
            is_index, items = await self._cpu(urls_from_sitemap, base, xml.text, self.cfg.sitemap_max_urls)
            if is_index:
                child = next((p for p in (self._same_host_path(u, host) for u in items) if p), None)
                if child is None:
                    return []
                xml = await self._request(out, scheme, host, child, self.cfg.sitemap_max_bytes)
                if xml is None or not xml.has_content:
                    return []
                _, items = await self._cpu(urls_from_sitemap, base, xml.text, self.cfg.sitemap_max_urls)
            return rank(
                [(path, "") for path in items],
                self.cfg.page_type_priority, self.cfg.max_discovered_pages, exclude=exclude,
            )
        return []

    @staticmethod
    def _same_host_path(url: str, host: str) -> str | None:
        try:
            parts = urlsplit(url)
        except ValueError:         # malformed sitemap URL
            return None
        if (parts.hostname or "").removeprefix("www.") != host.removeprefix("www."):
            return None
        return (parts.path or "/") + (f"?{parts.query}" if parts.query else "")

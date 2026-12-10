"""Network layer of the linking step: DNS, robots.txt, politeness and fetching.

Collection conduct (5.2.3.1), inherited by every iteration:

- requests carry a user agent naming the project as non-commercial research;
- robots.txt is fetched once per scheme and host and cached; every refused path is
  logged rather than skipped silently;
- a missing robots.txt or a 4xx answer means everything is allowed (RFC 9309); a 5xx
  answer or an unreachable host is *also* treated as allowed, a deliberate deviation
  from the RFC that is recorded per host so it can be audited;
- a declared crawl delay is honoured, and a host declaring more than five seconds is
  abandoned;
- at most one request is in flight per host, at least one second apart.
"""

from __future__ import annotations

import asyncio
import ssl
import time
from dataclasses import dataclass, field
from urllib.robotparser import RobotFileParser

import aiohttp
import dns.asyncresolver
import dns.exception
import dns.resolver

from nacebel_classifier.config import LinkingConfig

UA_TOKEN = "nacebel-web-classifier"


# --- DNS ------------------------------------------------------------------------
class DnsStatus:
    OK = "ok"
    NXDOMAIN = "nxdomain"          # definitively non-existent
    NO_ADDRESS = "no_address"      # name exists but has no A/AAAA record
    TEMP_FAILURE = "temp_failure"  # resolver could not answer now


class DnsCache:
    """Resolve each host once. Runs as its own stage, before any page is requested:
    roughly two thirds of name-constructed hosts do not exist (Table 5.1)."""

    def __init__(self, lifetime_s: float = 5.0, concurrency: int = 100, nameservers: tuple[str, ...] = ()) -> None:
        self._resolver = dns.asyncresolver.Resolver()
        if nameservers:
            self._resolver.nameservers = list(nameservers)
        self._lifetime = lifetime_s
        self._sem = asyncio.Semaphore(concurrency)
        self._cache: dict[str, str] = {}

    async def lookup(self, host: str) -> str:
        if host not in self._cache:
            async with self._sem:
                self._cache[host] = await self._resolve(host)
        return self._cache[host]

    async def _resolve(self, host: str) -> str:
        for record in ("A", "AAAA"):
            try:
                await self._resolver.resolve(host, record, lifetime=self._lifetime)
                return DnsStatus.OK
            except dns.resolver.NXDOMAIN:
                return DnsStatus.NXDOMAIN
            except dns.resolver.NoAnswer:
                continue
            except (dns.exception.Timeout, dns.resolver.NoNameservers, dns.resolver.NoResolverConfiguration):
                return DnsStatus.TEMP_FAILURE
            except dns.exception.DNSException:
                return DnsStatus.TEMP_FAILURE
        return DnsStatus.NO_ADDRESS


# --- fetching -----------------------------------------------------------------
@dataclass(frozen=True)
class FetchResult:
    url: str
    outcome: str                   # "content", an HTTP status such as "404", or an error class
    text: str | None = None

    @property
    def has_content(self) -> bool:
        return self.text is not None


@dataclass
class RobotsRules:
    status: str                    # "ok", "absent" (4xx / missing) or "unreachable" (5xx / error)
    parser: RobotFileParser | None = None
    crawl_delay: float = 0.0
    sitemaps: list[str] = field(default_factory=list)

    def allows(self, url: str) -> bool:
        return self.parser is None or self.parser.can_fetch(UA_TOKEN, url)


class Fetcher:
    """Polite HTTP client shared by the whole run."""

    def __init__(self, session: aiohttp.ClientSession, cfg: LinkingConfig, concurrency: int) -> None:
        self.session = session
        self.cfg = cfg
        self._global = asyncio.Semaphore(concurrency)
        self._host_locks: dict[str, asyncio.Lock] = {}
        self._host_last: dict[str, float] = {}
        self._host_delay: dict[str, float] = {}
        self._robots: dict[tuple[str, str], RobotsRules] = {}
        self._robots_pending: dict[tuple[str, str], asyncio.Task[RobotsRules]] = {}

    # one request in flight per host, at least `interval` apart
    async def _gated(self, host: str, url: str, max_bytes: int) -> FetchResult:
        lock = self._host_locks.setdefault(host, asyncio.Lock())
        async with lock:
            interval = max(self.cfg.min_interval_per_host_s, self._host_delay.get(host, 0.0))
            wait = self._host_last.get(host, 0.0) + interval - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            async with self._global:
                try:
                    return await self._get(url, max_bytes)
                finally:
                    self._host_last[host] = time.monotonic()

    async def _get(self, url: str, max_bytes: int) -> FetchResult:
        timeout = aiohttp.ClientTimeout(total=self.cfg.request_timeout_s)
        try:
            async with self.session.get(url, timeout=timeout, allow_redirects=True) as resp:
                if resp.status >= 400:
                    return FetchResult(url, str(resp.status))
                body = await resp.content.read(max_bytes)
                text = body.decode(resp.charset or "utf-8", errors="ignore")
                return FetchResult(str(resp.url), "content", text)
        except TimeoutError:
            return FetchResult(url, "timeout")
        except (aiohttp.ClientSSLError, ssl.SSLError):
            return FetchResult(url, "tls_error")
        except aiohttp.ClientConnectorError:
            return FetchResult(url, "connection_error")
        except (aiohttp.ClientError, UnicodeError, LookupError, ValueError) as exc:
            return FetchResult(url, type(exc).__name__)

    async def robots(self, scheme: str, host: str) -> RobotsRules:
        key = (scheme, host)
        if key in self._robots:
            return self._robots[key]
        if key not in self._robots_pending:
            self._robots_pending[key] = asyncio.ensure_future(self._load_robots(scheme, host))
        rules = await self._robots_pending[key]
        self._robots[key] = rules
        self._host_delay[host] = max(self._host_delay.get(host, 0.0), rules.crawl_delay)
        return rules

    async def _load_robots(self, scheme: str, host: str) -> RobotsRules:
        result = await self._gated(host, f"{scheme}://{host}/robots.txt", 512 * 1024)
        if result.has_content:
            parser = RobotFileParser()
            parser.parse(result.text.splitlines())
            delay = float(parser.crawl_delay(UA_TOKEN) or 0.0)
            return RobotsRules("ok", parser, delay, list(parser.site_maps() or []))
        if result.outcome.isdigit() and 400 <= int(result.outcome) < 500:
            return RobotsRules("absent")
        return RobotsRules("unreachable")            # deviation from RFC 9309, recorded

    def robots_seen(self) -> list[tuple[str, str, RobotsRules]]:
        """(host, scheme, rules) for every robots.txt resolved so far."""
        return [(host, scheme, rules) for (scheme, host), rules in self._robots.items()]

    async def fetch(self, scheme: str, host: str, path: str, max_bytes: int) -> FetchResult:
        """Fetch one page without consulting robots.txt (callers check `allows` first)."""
        return await self._gated(host, f"{scheme}://{host}{path or '/'}", max_bytes)


def make_session(cfg: LinkingConfig) -> aiohttp.ClientSession:
    connector = aiohttp.TCPConnector(limit=0, ttl_dns_cache=300)
    return aiohttp.ClientSession(connector=connector, headers={"User-Agent": cfg.user_agent})

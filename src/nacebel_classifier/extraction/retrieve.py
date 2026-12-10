"""Homepage retrieval in two phases (thesis 5.3.2.1, 5.3.3.1, Listing 5.8).

Only the homepage is retrieved: it is where an enterprise states what it does,
whereas the page that confirmed the link is usually a contact or legal page.

1. a plain asynchronous HTTP request, capped at 3 MB, rejecting non-HTML responses;
2. only where that did not yield usable text: a headless Chromium (Playwright), one
   isolated context per page, waiting for `domcontentloaded` and then two seconds
   for scripts to run. About ten times more expensive per page.

Every request carries the identifying user agent. Retrieval is read-only.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import Self
from urllib.parse import urlsplit

import aiohttp

from nacebel_classifier.config import ExtractionConfig


@dataclass(frozen=True)
class Retrieved:
    url: str
    final_url: str | None
    outcome: str                   # "ok", "http_<status>", "not_html", "timeout", ...
    markup: str | None = None


def homepage_of(confirmed_url: str) -> str | None:
    """scheme://host/ of the confirmed URL, whatever path the confirmation was on."""
    parts = urlsplit(confirmed_url)
    if not parts.scheme or not parts.netloc:
        return None
    return f"{parts.scheme}://{parts.netloc}/"


async def fetch_http(session: aiohttp.ClientSession, url: str, cfg: ExtractionConfig) -> Retrieved:
    try:
        timeout = aiohttp.ClientTimeout(total=cfg.http_timeout_s)
        async with session.get(url, timeout=timeout, allow_redirects=True) as resp:
            final = str(resp.url)
            if resp.status >= 400:
                return Retrieved(url, final, f"http_{resp.status}")
            content_type = resp.headers.get("Content-Type", "")
            if content_type and "html" not in content_type.lower():
                return Retrieved(url, final, "not_html")
            body = await resp.content.read(cfg.max_page_bytes)
            try:
                encoding = resp.get_encoding()
            except (LookupError, RuntimeError):
                encoding = "utf-8"
            return Retrieved(url, final, "ok", body.decode(encoding, errors="ignore"))
    except TimeoutError:
        return Retrieved(url, None, "timeout")
    except aiohttp.ClientSSLError:
        return Retrieved(url, None, "tls_error")
    except aiohttp.ClientConnectorError:
        return Retrieved(url, None, "connection_error")
    except (aiohttp.ClientError, UnicodeError, LookupError, ValueError) as exc:
        return Retrieved(url, None, type(exc).__name__)


class BrowserFetcher:
    """Headless Chromium shared by the whole run; one fresh context per page."""

    def __init__(self, cfg: ExtractionConfig, user_agent: str) -> None:
        self.cfg = cfg
        self.user_agent = user_agent
        self._playwright = None
        self._browser = None

    async def __aenter__(self) -> Self:
        from playwright.async_api import async_playwright

        self._playwright = await async_playwright().start()
        self._browser = await self._playwright.chromium.launch(headless=True)
        return self

    async def __aexit__(self, *exc: object) -> None:
        if self._browser:
            await self._browser.close()
        if self._playwright:
            await self._playwright.stop()

    async def fetch(self, url: str) -> Retrieved:
        from playwright.async_api import Error as PlaywrightError
        from playwright.async_api import TimeoutError as PlaywrightTimeout

        context = await self._browser.new_context(user_agent=self.user_agent)
        try:
            page = await context.new_page()
            response = await page.goto(
                url, wait_until="domcontentloaded", timeout=self.cfg.browser_timeout_s * 1000
            )
            if response is not None and response.status >= 400:
                return Retrieved(url, page.url, f"http_{response.status}")
            await page.wait_for_timeout(self.cfg.browser_wait_s * 1000)
            return Retrieved(url, page.url, "ok", await page.content())
        except PlaywrightTimeout:
            return Retrieved(url, None, "timeout")
        except PlaywrightError as exc:
            message = str(exc).lower()
            if "err_name_not_resolved" in message:
                return Retrieved(url, None, "dns_error")
            if "err_cert" in message or "ssl" in message:
                return Retrieved(url, None, "tls_error")
            return Retrieved(url, None, "connection_error")
        finally:
            await context.close()

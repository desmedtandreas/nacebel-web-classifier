"""Page discovery: links from the homepage and URLs from the sitemap (5.2.3.2, 5.2.3.4).

Instead of guessing where an identifying page lives, the site's own links are read.
Each internal link is classified into a page type by matching keywords against both
its path and its anchor text, after both are reduced to unbroken runs of letters
and digits. Substring matching makes the list broader than it looks: `voorwaarden`
also catches `gebruiksvoorwaarden`, `legal` catches `informations-legales`.

Extraction is by regular expression, as everywhere in the linking step.
"""

from __future__ import annotations

import html
import re
from dataclasses import dataclass
from urllib.parse import urljoin, urlsplit

from nacebel_classifier.linking.text import alnum

# Dutch, French, English and German, already in `alnum` form (no hyphens, no accents).
# Reconstructed: the original list was lost. Keywords that are substrings of common
# unrelated words (e.g. "tos" in "photos", "location" for car rental) are left out.
PAGE_TYPE_KEYWORDS: dict[str, tuple[str, ...]] = {
    "terms": (
        "voorwaarden", "disclaimer", "juridisch", "wettelijk", "colofon",
        "conditions", "cgv", "cgu", "mentionslegales", "legal", "avertissement",
        "terms", "imprint",
        "impressum", "agb", "geschaftsbedingungen", "nutzungsbedingungen", "rechtliche",
    ),
    "privacy": (
        "privacy", "cookie", "avg", "gdpr",
        "vieprivee", "confidentialite", "rgpd", "donneespersonnelles",
        "dataprotection",
        "datenschutz",
    ),
    "about": (
        "overons", "wiezijnwij", "onsbedrijf", "bedrijfsinfo",
        "apropos", "quisommesnous", "notreentreprise",
        "about", "company", "whoweare",
        "uberuns", "ueberuns", "unternehmen",
    ),
    "contact": (
        "contact", "kontakt", "contacteer", "contactez", "nouscontacter", "bereikbaarheid",
        "routebeschrijving", "findus", "anfahrt",
    ),
}

_SKIP_EXTENSIONS = re.compile(
    r"\.(?:pdf|jpe?g|png|gif|svg|webp|zip|docx?|xlsx?|pptx?|mp[34]|avi|mov|css|js|xml|ico)$", re.IGNORECASE
)
_A_START = re.compile(r"<a\b[^>]*>", re.IGNORECASE)
_HREF = re.compile(r"""\bhref\s*=\s*(?:"([^"]*)"|'([^']*)'|([^\s>]+))""", re.IGNORECASE)
_A_END = re.compile(r"</a\s*>", re.IGNORECASE)
_MAX_ANCHOR_CHARS = 1_000          # anchor text beyond this is not a navigation label
_TAG = re.compile(r"<[^>]+>")
_LOC = re.compile(r"<loc>\s*(.*?)\s*</loc>", re.IGNORECASE | re.DOTALL)
_SITEMAP_INDEX = re.compile(r"<sitemapindex\b", re.IGNORECASE)


@dataclass(frozen=True)
class DiscoveredPage:
    path: str          # path plus query, as requested from the same host
    page_type: str


def classify(path: str, anchor_text: str = "") -> str | None:
    """Page type for a link, using the priority order on ties; None if no keyword."""
    tokens = (alnum(path), alnum(anchor_text))
    for page_type, keywords in PAGE_TYPE_KEYWORDS.items():
        if any(k in token for token in tokens for k in keywords):
            return page_type
    return None


def _same_site(host: str, other: str) -> bool:
    strip = lambda h: h.lower().removeprefix("www.")
    return strip(host) == strip(other)


def _internal_path(base_url: str, href: str) -> str | None:
    href = html.unescape(href).strip()
    if not href or href.startswith(("#", "mailto:", "tel:", "javascript:", "data:")):
        return None
    try:
        parts = urlsplit(urljoin(base_url, href))
    except ValueError:             # malformed link, e.g. "http://[site]/": not a page to visit
        return None
    if parts.scheme not in ("http", "https") or not _same_site(urlsplit(base_url).hostname or "", parts.hostname or ""):
        return None
    path = parts.path or "/"
    if _SKIP_EXTENSIONS.search(path):
        return None
    return path + (f"?{parts.query}" if parts.query else "")


def links_from_html(base_url: str, markup: str) -> list[tuple[str, str]]:
    """Every internal link on the page as (path, anchor text).

    Linear in the page size: each start tag is matched once and its anchor text is looked
    for within a bounded window, so an unclosed <a> on a large page cannot make the scan
    quadratic.
    """
    found: list[tuple[str, str]] = []
    for start in _A_START.finditer(markup):
        href = _HREF.search(start.group(0))
        if not href:
            continue
        window = markup[start.end() : start.end() + _MAX_ANCHOR_CHARS]
        end = _A_END.search(window)
        inner = window[: end.start()] if end else ""
        path = _internal_path(base_url, next(g for g in href.groups() if g is not None))
        if path:
            found.append((path, html.unescape(_TAG.sub(" ", inner))))
    return found


def urls_from_sitemap(base_url: str, xml: str, max_urls: int) -> tuple[bool, list[str]]:
    """Return (is_index, internal paths) for a sitemap or sitemap index."""
    locs = [html.unescape(loc) for loc in _LOC.findall(xml)[:max_urls]]
    if _SITEMAP_INDEX.search(xml):
        return True, locs                          # absolute URLs of child sitemaps
    return False, [p for p in (_internal_path(base_url, loc) for loc in locs) if p]


def _normalized_path(path: str) -> str:
    return "" if path in ("", "/") else path


def rank(
    pages: list[tuple[str, str]],
    priority: tuple[str, ...],
    limit: int,
    exclude: set[str] = frozenset(),
) -> list[DiscoveredPage]:
    """Classify (path, anchor text) pairs, rank them by page type and keep the best.

    Paths in `exclude` (already requested earlier) are dropped: a confirmation there
    would measure the instability of the web rather than the reach of discovery.
    Variants such as `/contact/` or `/nl/contact` stay in play.
    """
    order = {t: i for i, t in enumerate(priority)}
    typed: dict[str, str] = {}
    for path, anchor in pages:
        key = _normalized_path(path)
        if key in exclude or key in typed:
            continue
        page_type = classify(path, anchor)
        if page_type in order:
            typed[key] = page_type
    ranked = sorted(typed.items(), key=lambda item: order[item[1]])  # stable within a type
    return [DiscoveredPage(path or "/", t) for path, t in ranked[:limit]]

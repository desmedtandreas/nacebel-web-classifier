"""Reduce a retrieved homepage to text and metadata (thesis 5.3.2.2, 5.3.3.2).

- main text: trafilatura keeps the primary content block and drops navigation,
  cookie banners and footers, the most repetitive text on the web;
- metadata, read from the same markup so no page is fetched twice: title, meta
  description, og:type, and whether JSON-LD structured data is present;
- language, recorded twice on purpose: the declared `lang` attribute (absent on
  ~10 % of pages, wrong on another ~12 %) and the language detected in the text.

The same function serves both retrieval phases, so plain-HTTP and browser pages are
processed by one code path.
"""

from __future__ import annotations

import warnings
from dataclasses import dataclass

import trafilatura
from bs4 import BeautifulSoup, XMLParsedAsHTMLWarning
from langdetect import DetectorFactory, LangDetectException, detect

warnings.filterwarnings("ignore", category=XMLParsedAsHTMLWarning)
DetectorFactory.seed = 0           # langdetect is random by default; make it reproducible

MIN_CHARS_FOR_LANGDETECT = 20


@dataclass(frozen=True)
class PageContent:
    text: str
    word_count: int
    title: str | None
    meta_description: str | None
    og_type: str | None
    has_json_ld: bool
    declared_lang: str | None
    detected_lang: str | None


def _meta(soup: BeautifulSoup, **attrs: str) -> str | None:
    tag = soup.find("meta", attrs=attrs)
    value = tag.get("content", "").strip() if tag else ""
    return value or None


def extract_page(markup: str, url: str | None = None) -> PageContent | None:
    """Text and metadata for one page, or None when no usable text is found."""
    text = (trafilatura.extract(markup, include_comments=False, url=url) or "").strip()
    if not text:
        return None

    soup = BeautifulSoup(markup, "lxml")
    title = soup.title.get_text(" ", strip=True) if soup.title else ""
    html_tag = soup.find("html")
    declared = (html_tag.get("lang") or "").strip() if html_tag else ""

    detected = None
    if len(text) >= MIN_CHARS_FOR_LANGDETECT:
        try:
            detected = detect(text)
        except LangDetectException:
            detected = None

    return PageContent(
        text=text,
        word_count=len(text.split()),
        title=title or None,
        meta_description=_meta(soup, name="description"),
        og_type=_meta(soup, property="og:type"),
        has_json_ld=soup.find("script", attrs={"type": "application/ld+json"}) is not None,
        declared_lang=declared or None,
        detected_lang=detected,
    )

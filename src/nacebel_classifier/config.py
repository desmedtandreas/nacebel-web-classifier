"""Central configuration for the pipeline.

Every value here is taken from the UA thesis (Desmedt & Gebruers, 2026) and the
section that motivates it is noted next to it. Change values here, never inline.
Values not stated in the thesis are marked as such.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

DATA_DIR = Path("data")


# --- Chapter 4: register and study population ---------------------------------
@dataclass(frozen=True)
class RegisterConfig:
    db_path: Path = DATA_DIR / "kbo.db"
    # 4.1: the thesis used extract 424 (snapshot 17 July 2026). The snapshot in use
    # is read from its meta.csv by load-kbo, not configured here.
    # 4.4.1: BV (610) and NV (014) only. JuridicalFormCAC is used where present,
    # else JuridicalForm.
    legal_forms: tuple[str, ...] = ("610", "014")
    # 4.4.2: normal situation (000) and association of shares in one hand (020).
    juridical_situations: tuple[str, ...] = ("000", "020")
    # 4.3.2: reference label = VAT main activity in NACEBEL 2025.
    reference_activity_group: str = "001"
    reference_classification: str = "MAIN"
    nace_version: str = "2025"


# --- 5.2: enterprise-to-website linking ---------------------------------------
@dataclass(frozen=True)
class LinkingConfig:
    shared_domain_threshold: int = 50         # 5.2.2.1 / 5.2.3.1 (yielded 66 domains)
    name_tlds: tuple[str, ...] = ("be", "eu", "com")  # 5.2.2.1
    max_candidates: int = 12                  # Listing 5.1
    fixed_paths: tuple[str, ...] = ("", "/contact")  # 5.2.3.1
    schemes: tuple[str, ...] = ("https", "http")
    max_crawl_delay_s: float = 5.0            # host abandoned above this
    min_interval_per_host_s: float = 1.0      # 1 in flight per host, >= 1 s apart
    request_timeout_s: float = 5.0            # not stated in the thesis; July code used 5 s
    max_page_bytes: int = 3 * 1024 * 1024     # same cap as extraction (5.3.3.1)
    dns_lifetime_s: float = 5.0               # not stated in the thesis
    request_concurrency: int = 300            # open requests overall (July code: 300)
    enterprise_concurrency: int = 200         # enterprises processed side by side
    dns_concurrency: int = 100                # open DNS lookups; a home router chokes on more
    dns_nameservers: tuple[str, ...] = ()     # empty = the system resolver; e.g. ("1.1.1.1", "8.8.8.8")
    cpu_workers: int | None = None            # processes for page verification; None = half the cores
    # 5.2.3.2: page discovery
    page_type_priority: tuple[str, ...] = ("terms", "privacy", "about", "contact")
    max_discovered_pages: int = 4
    # 5.2.3.4: sitemap
    sitemap_paths: tuple[str, ...] = ("/sitemap.xml", "/sitemap_index.xml", "/wp-sitemap.xml")
    # Not in the thesis: spam sites declare hundreds of dead sitemaps in robots.txt, and at
    # one polite request at a time a single one of them stalls a whole chunk.
    max_declared_sitemaps: int = 5
    sitemap_max_bytes: int = 2 * 1024 * 1024
    sitemap_max_urls: int = 5_000
    # 5.2.3.1: identifying user agent; names the project and where to reach it.
    user_agent: str = (
        "nacebel-web-classifier/1.0 (non-commercial academic research; "
        "+https://github.com/desmedtandreas/nacebel-web-classifier)"
    )


# --- 5.3: content retrieval and extraction ------------------------------------
@dataclass(frozen=True)
class ExtractionConfig:
    max_page_bytes: int = 3 * 1024 * 1024     # 5.3.3.1
    browser_wait_s: float = 2.0               # domcontentloaded + fixed wait
    browser_timeout_s: float = 20.0           # Listing 5.3
    http_timeout_s: float = 10.0              # not stated in the thesis; July code used 10 s
    http_concurrency: int = 100               # July code: 100
    browser_concurrency: int = 4              # July code used 8 on a server; 4 keeps a laptop cool
    cpu_workers: int | None = None            # processes for trafilatura; None = half the cores


# --- 5.4: LLM summarisation ---------------------------------------------------
@dataclass(frozen=True)
class SummarizeConfig:
    model: str = "qwen2.5:7b-instruct"        # 5.4.2.2, via Ollama
    temperature: float = 0.0                  # 5.4.3.1
    seed: int = 42                            # fixed for reproducibility
    max_input_words: int = 1_500              # 5.4.3.2
    num_ctx: int = 8_192
    num_predict: int = 200
    max_meta_chars: int = 300                 # title and meta description, each
    timeout_s: float = 120.0
    max_attempts: int = 2
    fallback_labels: tuple[str, ...] = (
        "too_short", "no_clear_activity", "homepage_not_accessible", "other",
    )


# --- 5.5 / 5.6: representation and classification ----------------------------
@dataclass(frozen=True)
class EmbedConfig:
    model: str = "BAAI/bge-m3"                # 5.5.2.2
    levels: tuple[str, ...] = ("section", "division", "group", "class", "subclass")


@dataclass(frozen=True)
class ClassifyConfig:
    top_k: tuple[int, ...] = (1, 3, 5)        # 5.6.5 / 6.3


# --- Chapter 6: evaluation ----------------------------------------------------
# Not part of the default pipeline run. Reproduces the academic evaluation of the
# thesis (manual reference, kappa, McNemar) and is invoked separately.
@dataclass(frozen=True)
class EvaluateConfig:
    per_section: int = 15                     # 6.1.4: min(15, N_h)
    sample_seed: int = 42
    random_codes_per_list: int = 2            # 6.1.3 attention check
    alpha: float = 0.05                       # McNemar


@dataclass(frozen=True)
class Config:
    register: RegisterConfig = field(default_factory=RegisterConfig)
    linking: LinkingConfig = field(default_factory=LinkingConfig)
    extraction: ExtractionConfig = field(default_factory=ExtractionConfig)
    summarize: SummarizeConfig = field(default_factory=SummarizeConfig)
    embed: EmbedConfig = field(default_factory=EmbedConfig)
    classify: ClassifyConfig = field(default_factory=ClassifyConfig)
    evaluate: EvaluateConfig = field(default_factory=EvaluateConfig)


CONFIG = Config()

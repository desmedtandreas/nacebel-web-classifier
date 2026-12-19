"""CommonCrawl extension: no network, no real KBO (an in-memory register instead)."""

import asyncio
import json
import sqlite3

import pytest

from nacebel_classifier.commoncrawl.text import (
    find_numbers,
    mod97_ok,
    norm_name,
    registered_domain,
    web_to_domain,
)
from nacebel_classifier.config import CommonCrawlConfig, RegisterConfig

CFG = CommonCrawlConfig(per_request_delay_s=0.0)

# valid check digits: 97 - (first eight mod 97)
NUMBER = "0123456749"         # company on the site
SUPPLIER = "0987654394"       # web designer
PERSON = "0700000104"         # natural person


def _valid(first8: str) -> str:
    return first8 + f"{97 - int(first8) % 97:02d}"


def test_check_digits_of_fixtures() -> None:
    for n in (NUMBER, SUPPLIER, PERSON):
        assert n == _valid(n[:8]) and mod97_ok(n)
    assert not mod97_ok("0123456748")


# --- text ----------------------------------------------------------------------------
def test_find_numbers_labels_and_context() -> None:
    found = find_numbers("Acme BV - BTW BE 0123.456.749 - Tel. 0123 456 749")
    assert [f["digits"] for f in found] == [NUMBER, NUMBER]
    assert found[0]["labeled"] and found[0]["be_prefix"]
    assert found[1]["phone_ctx"]

    # nine digits (old VAT notation) only with a label
    assert find_numbers("BTW 123.456.749")[0]["digits"] == NUMBER
    assert find_numbers("ref 123456749") == []

    credit = find_numbers("Webdesign door Pixel BV, BTW 0987.654.394")
    assert credit[0]["credit_ctx"]

    assert find_numbers("IBAN BE68 0123 4567 4900 and https://x.be/0123456749") == []


def test_names_and_domains() -> None:
    assert norm_name("Bakkerij De Smet B.V.B.A.") == "bakkerij de smet"
    assert norm_name("ACME NV") == "acme"
    assert registered_domain("www.shop.acme.be") == "acme.be"
    assert web_to_domain("http://www.Acme.be/nl/contact") == "acme.be"


# --- crawl ---------------------------------------------------------------------------
def test_parked_and_subpages() -> None:
    from nacebel_classifier.commoncrawl.crawl import is_parked, pick_subpages

    assert is_parked("", "This domain is for sale!")
    assert not is_parked("Acme", "We bake bread every day. " * 50)
    links = [
        ("https://acme.be/privacy", "Privacy"), ("https://acme.be/fr/vie-privee", "Vie privée"),
        ("https://acme.be/nl/privacybeleid", "Privacy"), ("https://acme.be/contact", "Contact"),
        ("https://acme.be/disclaimer", "Disclaimer"), ("https://other.be/contact", "Contact"),
        ("https://acme.be/brochure.pdf", "Legal"), ("https://acme.be/", "Home"),
    ]
    picked = pick_subpages(links, "acme.be", "https://acme.be/", max_pages=5, max_per_kind=2)
    urls = [u for u, _ in picked]
    assert urls[0] == "https://acme.be/disclaimer"           # strongest legal keyword first
    assert "https://acme.be/contact" in urls
    assert sum(k == "legal" for _, k in picked) == 2         # not every privacy variant
    assert not any("other.be" in u or u.endswith(".pdf") for u in urls)


HOME = """<html><head><title>Acme</title><meta property="og:site_name" content="Acme"></head>
<body><h1>Acme bakery</h1><p>Fresh bread in Gent.</p><a href="/juridisch">Juridisch</a>
<a href="mailto:info@acme.be">mail</a><footer>Acme BV</footer></body></html>"""
LEGAL = """<html><body><p>Acme BV, Kerkstraat 1, 9000 Gent. BTW BE 0123.456.749.
Webdesign: Pixel BV, BTW 0987.654.394</p><footer>(c) Acme</footer></body></html>"""


def _mock_client():
    httpx = pytest.importorskip("httpx")

    def handler(request):
        url = str(request.url)
        if url.endswith("/robots.txt"):
            return httpx.Response(200, text="User-agent: *\nDisallow: /private", headers={"content-type": "text/plain"})
        if url == "https://acme.be/":
            return httpx.Response(200, text=HOME, headers={"content-type": "text/html; charset=utf-8"})
        if url == "https://acme.be/juridisch":
            return httpx.Response(200, text=LEGAL, headers={"content-type": "text/html"})
        return httpx.Response(404)

    return httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True)


def test_crawl_domain_and_storage() -> None:
    pytest.importorskip("selectolax")
    zstandard = pytest.importorskip("zstandard")
    from nacebel_classifier.commoncrawl.crawl import SCHEMA, Parser, crawl_domain, save

    thin = asyncio.run(crawl_domain(_mock_client(), "acme.be", CFG, Parser(CFG)))
    assert thin["status"] == "thin"                          # under 300 characters over both pages
    cfg = CommonCrawlConfig(per_request_delay_s=0.0, thin_text_chars=50)
    res = asyncio.run(crawl_domain(_mock_client(), "acme.be", cfg, Parser(cfg)))
    assert res["status"] == "ok" and res["source"] == "live"
    assert [p["kind"] for p in res["pages"]] == ["home", "legal"]
    assert res["pages"][0]["emails"] == ["info@acme.be"]

    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    save(conn, res)
    text_z, = conn.execute("SELECT text_z FROM cc_page WHERE kind = 'legal'").fetchone()
    assert "0123.456.749" in zstandard.ZstdDecompressor().decompress(text_z).decode()
    assert conn.execute("SELECT status, pages FROM cc_fetch").fetchone() == ("ok", 2)


def test_crawl_domain_unreachable() -> None:
    httpx = pytest.importorskip("httpx")
    from nacebel_classifier.commoncrawl.crawl import Parser, crawl_domain

    def handler(request):
        raise httpx.ConnectError("[Errno 8] nodename nor servname provided", request=request)

    client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
    res = asyncio.run(crawl_domain(client, "gone.be", CFG, Parser(CFG)))
    assert res["status"] == "dns_error" and res["pages"] == []


def test_archive_pick() -> None:
    from nacebel_classifier.commoncrawl.crawl import cc_pick

    recs = [{"url": u} for u in ("http://acme.be/", "https://www.acme.be/", "https://www.acme.be/contact",
                                 "https://www.acme.be/blog/post", "https://other.be/privacy")]
    picked = cc_pick(recs, "acme.be", max_pages=5, max_per_kind=2)
    assert picked[0] == ({"url": "https://www.acme.be/"}, "home")
    assert [k for _, k in picked] == ["home", "contact"]


def test_cluster_index_lookup_blocks() -> None:
    from nacebel_classifier.commoncrawl.ccindex import (
        ZipnumIndex,
        parse_block,
        surt_prefix,
    )

    idx = ZipnumIndex("TEST")
    idx.load_lines(["a,x)/ 1\tf0\t0\t10", "be,acme)/ 1\tf1\t10\t10", "be,b)/ 1\tf2\t20\t10", "c,y)/ 1\tf3\t30\t10"])
    assert surt_prefix("acme.be") == "be,acme"
    assert [b[0] for b in idx.blocks_for("be,acme")] == ["f0", "f1"]
    block = 'be,acme)/ 2026 {"url": "https://acme.be/"}\nbe,acmeshop)/ 2026 {"url": "https://acmeshop.be/"}'
    assert parse_block(block, "be,acme") == [{"url": "https://acme.be/"}]


# --- domains -------------------------------------------------------------------------
def test_domains_from_index(tmp_path) -> None:
    duckdb = pytest.importorskip("duckdb")
    from nacebel_classifier.commoncrawl.domains import (
        count_domains,
        files_for_tld,
        merge,
    )

    con = duckdb.connect()
    for i, rows in enumerate([[("at,x)/", "x.at", 200)],
                              [("be,acme)/", "acme.be", 200), ("be,acme)/a", "acme.be", 200),
                               ("be,acme)/b", "acme.be", 404), ("be,b)/", "b.be", 200)]]):
        path = tmp_path / f"part-{i}.parquet"
        con.execute("CREATE OR REPLACE TABLE t (url_surtkey VARCHAR, url_host_registered_domain VARCHAR, "
                    "fetch_status INTEGER)")
        con.executemany("INSERT INTO t VALUES (?, ?, ?)", rows)
        con.execute(f"COPY t TO '{path}' (FORMAT parquet)")
    files = files_for_tld(con, [str(tmp_path / "part-0.parquet"), str(tmp_path / "part-1.parquet")], "be")
    assert files == [str(tmp_path / "part-1.parquet")]
    assert sorted(count_domains(con, files, "be")) == [("acme.be", 2), ("b.be", 1)]

    merged = merge({"CC-1": [("acme.be", 2), ("google.be", 9)], "CC-2": [("acme.be", 3), ("x.nl", 1)]},
                   "be", {"google.be"})
    assert merged == [("acme.be", "CC-2,CC-1", 5)]


# --- match ---------------------------------------------------------------------------
def _register() -> sqlite3.Connection:
    conn = sqlite3.connect(":memory:")
    conn.executescript("""
        CREATE TABLE enterprise (EnterpriseNumber TEXT, Status TEXT, JuridicalSituation TEXT,
            TypeOfEnterprise TEXT, JuridicalForm TEXT, JuridicalFormCAC TEXT, StartDate TEXT);
        CREATE TABLE establishment (EstablishmentNumber TEXT, StartDate TEXT, EnterpriseNumber TEXT);
        CREATE TABLE denomination (EntityNumber TEXT, Language TEXT, TypeOfDenomination TEXT, Denomination TEXT);
        CREATE TABLE address (EntityNumber TEXT, TypeOfAddress TEXT, CountryNL TEXT, CountryFR TEXT,
            Zipcode TEXT, MunicipalityNL TEXT, MunicipalityFR TEXT, StreetNL TEXT, StreetFR TEXT,
            HouseNumber TEXT, Box TEXT, ExtraAddressInfo TEXT, DateStrikingOff TEXT);
        CREATE TABLE contact (EntityNumber TEXT, EntityContact TEXT, ContactType TEXT, Value TEXT);
        CREATE TABLE link_confirmation (enterprise_number TEXT PRIMARY KEY, pass INTEGER, host TEXT,
            source INTEGER, url TEXT, evidence TEXT, route TEXT, page_type TEXT);
    """)
    conn.executemany("INSERT INTO enterprise VALUES (?, 'AC', '000', ?, ?, NULL, NULL)", [
        ("0123.456.749", "2", "610"), ("0987.654.394", "2", "610"), ("0700.000.104", "1", None)])
    conn.executemany("INSERT INTO denomination VALUES (?, '2', '001', ?)", [
        ("0123.456.749", "Acme BV"), ("0987.654.394", "Pixel BV"), ("0700.000.104", "Peeters, Jan")])
    conn.execute("INSERT INTO address VALUES ('0123.456.749', 'REGO', 'België', NULL, '9000', 'Gent', NULL, "
                 "'Kerkstraat', NULL, '1', NULL, NULL, NULL)")
    conn.execute("INSERT INTO contact VALUES ('0123.456.749', 'ENT', 'WEB', 'www.acme.be')")
    return conn


def _page(text: str, kind: str = "home") -> dict:
    return {"url": f"https://acme.be/{kind}", "kind": kind, "title": "", "site_name": "", "text": text,
            "footer": "", "jsonld": "", "emails": set(), "phones": set(), "source": "live"}


FETCH = {"status": "ok", "final_url": "https://acme.be/", "redirect_domain": None, "source": "live", "cc_status": None}


def _decide(pages, domain="acme.be", num_freq=None, use_contact=True, extra=()):
    pytest.importorskip("rapidfuzz")
    from nacebel_classifier.commoncrawl.match import decide, occurrences
    from nacebel_classifier.commoncrawl.register import Register

    conn = _register()
    conn.executemany("INSERT INTO enterprise VALUES (?, 'AC', '000', '2', '610', NULL, NULL)",
                     [(f"{d[:4]}.{d[4:7]}.{d[7:]}",) for d in extra])
    reg = Register(conn)
    occs = occurrences(domain, pages)
    return decide(domain, FETCH, pages, occs, reg, num_freq or {}, reg.contact_domain_index() if use_contact else {},
                  use_contact, CFG)


def test_match_labelled_number_with_corroboration_is_tier_a() -> None:
    res, rows = _decide([_page("Acme BV, Kerkstraat 1, 9000 Gent. BTW BE 0123.456.749. "
                               "Webdesign door Pixel BV, BTW 0987.654.394", "legal")])
    assert (res["status"], res["tier"], res["enterprise_number"]) == ("matched", "A", "0123.456.749")
    # 'acme' is too short (< 5 characters) to count as the name on the page
    assert set(json.loads(res["signals"])) == {"address", "domain_name", "kbo_contact"}
    roles = {r[1]: r[2] for r in rows}
    assert roles == {"0123.456.749": "chosen", "0987.654.394": "supplier"}


def test_match_without_corroboration_is_tier_b() -> None:
    res, _ = _decide([_page("Welcome. BTW BE 0123.456.749")], domain="unrelated-name.be", use_contact=False)
    assert (res["status"], res["tier"]) == ("matched", "B")


def test_match_supplier_only_and_platform() -> None:
    res, _ = _decide([_page("Webdesign door Pixel: BTW 0987.654.394")], domain="client.be", use_contact=False)
    assert res["status"] == "no_evidence"

    listed = [_valid(f"0{i:07d}") for i in range(100, 117)]   # 17 enterprises in the register
    res, _ = _decide([_page(" ".join(f"BTW BE {n}" for n in listed))], domain="gids.be", use_contact=False,
                     extra=listed)
    assert res["status"] == "platform"
    res, _ = _decide([_page(" ".join(f"BTW BE {n}" for n in listed))], domain="gids.be", use_contact=False)
    assert res["status"] == "number_not_in_kbo"               # numbers the register does not know


def test_match_natural_person_is_not_stored() -> None:
    res, rows = _decide([_page("Jan Peeters, schrijnwerker. BTW BE 0700.000.104")], domain="janpeeters.be",
                        use_contact=False)
    assert res["status"] == "natural_person" and res["tier"] in ("A", "B")
    assert res["enterprise_number"] is None and res["name"] is None
    assert "0700" not in res["evidence"] and rows == []


# --- link and evaluate ------------------------------------------------------------------
def _with_results(rows) -> sqlite3.Connection:
    from nacebel_classifier.commoncrawl.match import result_schema

    conn = _register()
    conn.executescript(result_schema("cc") + result_schema("cc_eval"))
    for table, domain, status, tier, ent, signals, numbers in rows:
        ev = json.dumps({"chosen": {"numbers": numbers} if ent else None})
        conn.execute(f"INSERT INTO {table} (domain, status, tier, enterprise_number, signals, final_url, evidence) "
                     "VALUES (?, ?, ?, ?, ?, ?, ?)", (domain, status, tier, ent, json.dumps(signals),
                                                       f"https://www.{domain}/", ev))
    return conn


def test_link_promotes_best_domain_for_new_legal_persons() -> None:
    from nacebel_classifier.commoncrawl.link import promote

    conn = _with_results([
        ("cc_result", "acme.be", "matched", "A", "0123.456.749", ["name", "domain_name"], [NUMBER]),
        ("cc_result", "acme-bakery.be", "matched", "A", "0123.456.749", ["name"], [NUMBER]),
        ("cc_result", "pixel.be", "matched", "B", "0987.654.394", [], [SUPPLIER]),
        ("cc_result", "janpeeters.be", "natural_person", "A", None, [], []),
    ])
    conn.execute("INSERT INTO link_confirmation VALUES ('0987.654.394', 1, 'pixel.com', 1, 'https://pixel.com/', "
                 "'address', 'fixed_path', NULL)")
    counts = promote(conn, CFG, RegisterConfig())
    assert counts == {"A": 1}
    assert conn.execute("SELECT enterprise_number, pass, host, url, evidence, route FROM link_confirmation "
                        "WHERE pass = 3").fetchall() == [
        ("0123.456.749", 3, "acme.be", "https://www.acme.be/", "enterprise_number", "commoncrawl")]
    assert promote(conn, CFG, RegisterConfig()) == {}        # idempotent: already linked now


def test_evaluate_against_kbo_web_field() -> None:
    from nacebel_classifier.commoncrawl.evaluate import evaluate, report

    conn = _with_results([
        ("cc_eval_result", "acme.be", "matched", "A", "0123.456.749", ["name"], [NUMBER]),
        ("cc_eval_result", "other.be", "matched", "A", "0987.654.394", [], [SUPPLIER]),
    ])
    per = evaluate(conn)
    assert per["A"]["correct"] == 1 and sum(per["A"].values()) == 1   # other.be is not a reference domain
    assert "100.0%" in report(per)

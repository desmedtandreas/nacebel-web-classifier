from nacebel_classifier.config import LinkingConfig
from nacebel_classifier.linking.candidates import (
    Source,
    email_domain,
    generate,
    normalize_host,
)
from nacebel_classifier.linking.discovery import (
    classify,
    links_from_html,
    rank,
    urls_from_sitemap,
)
from nacebel_classifier.linking.facts import Address, EnterpriseFacts
from nacebel_classifier.linking.pipeline import Linker
from nacebel_classifier.linking.verify import Evidence, Verifier

FACTS = EnterpriseFacts(
    number="0123.456.789",
    names=["Bakkerij Dé Smet", "Bakkerij De Smet"],
    addresses=[Address("2000", ("Meir", "Meir"), "12")],
    phones=["03 123 45 67"],
    emails=["info@bakkerijdesmet.be", "jan@gmail.com"],
    websites=["https://www.Bakkerij-DeSmet.be/nl/home"],
)


# --- candidates -----------------------------------------------------------------
def test_normalize_host() -> None:
    assert normalize_host("https://www.Example.be/nl?x=1") == "example.be"
    assert normalize_host("example.be:8080") == "example.be"
    assert normalize_host("geen website") is None
    assert email_domain("Jan@Sub.Example.COM") == "sub.example.com"


def test_generate_orders_dedupes_and_excludes_shared() -> None:
    result = generate(FACTS, shared_domains={"gmail.com"}, cfg=LinkingConfig())
    hosts = [(c.host, c.source) for c in result]
    assert hosts[0] == ("bakkerij-desmet.be", Source.REGISTERED_WEB)
    assert ("bakkerijdesmet.be", Source.EMAIL_DOMAIN) in hosts
    assert not any(h == "gmail.com" for h, _ in hosts)
    # the name-built bakkerijdesmet.be is attributed to the stronger e-mail source only
    assert sum(1 for h, _ in hosts if h == "bakkerijdesmet.be") == 1
    assert ("bakkerijdesmet.eu", Source.NAME) in hosts
    assert [c.source for c in result] == sorted(c.source for c in result)


def test_generate_is_capped() -> None:
    many = EnterpriseFacts(number="0123.456.789", names=[f"Firma {i}" for i in range(10)])
    assert len(generate(many, set(), LinkingConfig())) == LinkingConfig().max_candidates


# --- verification ---------------------------------------------------------------
def test_waterfall_prefers_strongest_evidence() -> None:
    v = Verifier.for_enterprise(FACTS)
    assert v.verify("BTW BE 0123.456.789 - Meir 12, 2000 Antwerpen") is Evidence.ENTERPRISE_NUMBER
    assert v.verify("Ondernemingsnummer 0123 456 789") is Evidence.ENTERPRISE_NUMBER
    assert v.verify("BE0123456789") is Evidence.ENTERPRISE_NUMBER
    assert v.verify("Bezoek ons: Meir 12, 2000 Antwerpen") is Evidence.ADDRESS
    assert v.verify("Bel +32 (0)3 123 45 67") is Evidence.PHONE
    assert v.verify("Bel 03/123.45.67") is Evidence.PHONE


def test_no_partial_matches() -> None:
    v = Verifier.for_enterprise(FACTS)
    assert v.verify("IBAN BE12 9012 3456 7890 1234") is None       # digits inside a longer number
    assert v.verify("Meirlaan 5, 20001 Somewhere") is None           # street and zip only as substrings
    assert v.verify("Meir 12, 9000 Gent") is None                    # street without the zipcode


# --- discovery ------------------------------------------------------------------
HOMEPAGE = """
<nav><a href="/nl/algemene_voorwaarden">Voorwaarden</a>
<a href='/page/1234'>Mentions légales</a>
<a href="https://www.shop.be/privacy-policy">Privacy</a>
<a href="https://other.be/terms">Terms elsewhere</a>
<a href="/contact">Contact</a><a href="/contact/">Contacteer ons</a>
<a href="/over-ons">Wie zijn wij</a><a href="/photos">Foto's</a>
<a href="/brochure.pdf">Algemene voorwaarden (pdf)</a><a href="mailto:x@y.be">Mail</a></nav>
"""


def test_classify_on_path_and_anchor() -> None:
    assert classify("/nl/algemene_voorwaarden") == "terms"
    assert classify("/page/1234", "Mentions légales") == "terms"
    assert classify("/fr/vie-privee") == "privacy"
    assert classify("/photos", "Foto's") is None


def test_links_and_ranking() -> None:
    links = links_from_html("https://shop.be/", HOMEPAGE)
    paths = [p for p, _ in links]
    assert "/terms" not in paths and "/brochure.pdf" not in paths
    ranked = rank(links, LinkingConfig().page_type_priority, 4, exclude={"", "/contact"})
    assert [(p.path, p.page_type) for p in ranked] == [
        ("/nl/algemene_voorwaarden", "terms"),
        ("/page/1234", "terms"),
        ("/privacy-policy", "privacy"),
        ("/over-ons", "about"),
    ]
    # /contact was already tried in pass 1, but the variant /contact/ stays in play
    ranked_all = rank(links, LinkingConfig().page_type_priority, 10, exclude={"", "/contact"})
    assert ("/contact/", "contact") in [(p.path, p.page_type) for p in ranked_all]


def test_malformed_links_are_skipped() -> None:
    markup = '<a href="http://[bad/">Contact</a><a href="/privacy">Privacy</a>'
    assert links_from_html("https://shop.be/", markup) == [("/privacy", "Privacy")]
    urlset = "<urlset><url><loc>http://[bad/</loc></url><url><loc>https://shop.be/terms</loc></url></urlset>"
    assert urls_from_sitemap("https://shop.be/", urlset, 100) == (False, ["/terms"])
    assert Linker._same_host_path("http://[bad/sitemap.xml", "shop.be") is None


def test_sitemap_parsing() -> None:
    index = "<sitemapindex><sitemap><loc>https://shop.be/post-sitemap.xml</loc></sitemap></sitemapindex>"
    assert urls_from_sitemap("https://shop.be/", index, 100) == (True, ["https://shop.be/post-sitemap.xml"])
    urlset = "<urlset><url><loc>https://shop.be/disclaimer</loc></url><url><loc>https://x.be/a</loc></url></urlset>"
    assert urls_from_sitemap("https://shop.be/", urlset, 100) == (False, ["/disclaimer"])

"""Optional extension, not part of the UA thesis: link enterprises to websites found in CommonCrawl.

Steps (``nacebel cc-*``):

1. ``cc-domains``: the registered .be domains seen in recent CommonCrawl crawls;
2. ``cc-crawl``: each site crawled live (homepage + legal/contact pages), with the
   CommonCrawl archive as fallback for sites that fail or are nearly empty;
3. ``cc-match``: enterprise numbers on the pages, checked against the KBO and
   corroborated by name, address, phone, e-mail or the KBO contact fields (tiers A/B);
4. ``cc-link``: new links for legal persons written to ``link_confirmation`` as pass 3,
   after which ``nacebel extract`` and the summarisation run as usual.

Natural persons (sole traders) are recognised so that a site is not misattributed, but
their identity is never stored.
"""

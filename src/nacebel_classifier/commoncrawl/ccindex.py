"""Look up a domain's captures in a CommonCrawl crawl without the (often overloaded) index server.

The CDX index of a crawl is split into gzip blocks; ``cluster.idx`` holds the first SURT
key of every block and where the block is. It is downloaded once (~100 MB per crawl) into
``data/cache/cc``; a lookup is a binary search plus one HTTP range request for one block.
"""

from __future__ import annotations

import bisect
import json
import zlib
from pathlib import Path

INDEX = "https://data.commoncrawl.org/cc-index/collections/{crawl}/indexes/"
CACHE = Path("data/cache/cc")


def surt_prefix(domain: str) -> str:
    """'example.be' -> 'be,example' (keys start with 'be,example)' or 'be,example,www)')."""
    return ",".join(reversed(domain.lower().split(".")))


class ZipnumIndex:
    def __init__(self, crawl: str, cache: Path = CACHE):
        self.crawl, self.cache = crawl, cache
        self.keys: list[str] = []
        self.blocks: list[tuple[str, int, int]] = []

    def ensure_loaded(self) -> None:
        if self.keys:
            return
        import httpx

        self.cache.mkdir(parents=True, exist_ok=True)
        path = self.cache / f"{self.crawl}-cluster.idx"
        if not path.exists():
            tmp = path.with_suffix(".part")
            with httpx.stream("GET", INDEX.format(crawl=self.crawl) + "cluster.idx", timeout=120,
                              follow_redirects=True) as r:
                r.raise_for_status()
                with open(tmp, "wb") as f:
                    f.writelines(r.iter_bytes())
            tmp.replace(path)
        self.load_lines(path.read_text(encoding="utf-8").splitlines())

    def load_lines(self, lines: list[str]) -> None:
        for line in lines:
            key_ts, fname, off, ln = line.split("\t")[:4]
            self.keys.append(key_ts.split(" ")[0])
            self.blocks.append((fname, int(off), int(ln)))

    def blocks_for(self, prefix: str) -> list[tuple[str, int, int]]:
        """Blocks that may hold keys in [prefix, prefix~). Block i runs from keys[i] to
        keys[i+1], so the block before the first key >= prefix belongs to it too."""
        self.ensure_loaded()
        start = max(0, bisect.bisect_left(self.keys, prefix) - 1)
        end = bisect.bisect_left(self.keys, prefix + "~")
        return self.blocks[start:max(end, start + 1)]

    async def lookup(self, client, domain: str) -> list[dict]:
        prefix = surt_prefix(domain)
        records = []
        for fname, off, ln in self.blocks_for(prefix):
            r = await client.get(INDEX.format(crawl=self.crawl) + fname,
                                 headers={"Range": f"bytes={off}-{off + ln - 1}"}, timeout=60)
            r.raise_for_status()
            records += parse_block(zlib.decompress(r.content, 16 + zlib.MAX_WBITS).decode("utf-8", "replace"),
                                   prefix)
        return records


def parse_block(text: str, prefix: str) -> list[dict]:
    out = []
    for line in text.splitlines():
        key = line.split(" ", 1)[0]
        if not key.startswith(prefix) or key[len(prefix):len(prefix) + 1] not in (")", ","):
            continue
        try:
            out.append(json.loads(line.split(" ", 2)[2]))
        except (IndexError, ValueError):
            continue
    return out


_INDEXES: dict[str, ZipnumIndex] = {}


def get_index(crawl: str) -> ZipnumIndex:
    if crawl not in _INDEXES:
        _INDEXES[crawl] = ZipnumIndex(crawl)
    return _INDEXES[crawl]

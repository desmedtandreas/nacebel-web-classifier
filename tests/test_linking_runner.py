import asyncio
import sqlite3
from concurrent.futures import BrokenExecutor

import pytest

from nacebel_classifier.linking.candidates import Source
from nacebel_classifier.linking.pipeline import (
    Confirmation,
    HostRecord,
    LinkOutcome,
    Route,
)
from nacebel_classifier.linking.runner import SCHEMA, _pending, _run_chunk, _store
from nacebel_classifier.linking.verify import Evidence


class _NoRobots:
    def robots_seen(self):
        return []


def test_progress_and_pass_two_selection() -> None:
    conn = sqlite3.connect(":memory:")
    conn.executescript(SCHEMA)
    conn.execute("CREATE TABLE population (enterprise_number TEXT)")
    conn.executemany("INSERT INTO population VALUES (?)", [("A",), ("B",), ("C",)])
    assert _pending(conn, 1, None) == ["A", "B", "C"]

    outcomes = [
        LinkOutcome("A", Confirmation("a.be", Source.NAME, "http://a.be/", Evidence.ADDRESS, Route.FIXED_PATH),
                    [HostRecord("a.be", Source.NAME, "ok", "http")]),
        LinkOutcome("B", None, [HostRecord("b.be", Source.NAME, "ok", "https")],
                    evaluations=[("b.be", "https", "", "content")]),
        LinkOutcome("C", None, [HostRecord("c.be", Source.NAME, "nxdomain", None)]),
    ]
    _store(conn, 1, outcomes, _NoRobots())

    assert _pending(conn, 1, None) == []                 # resumable: nothing left for pass 1
    assert _pending(conn, 2, None) == ["B"]              # unconfirmed and a host returned content
    assert conn.execute("SELECT evidence, route FROM link_confirmation").fetchall() == [("address", "fixed_path")]


def test_failing_enterprise_is_skipped_but_broken_pool_stops_the_run() -> None:
    def work_raising(error: Exception):
        async def work(number: str) -> LinkOutcome:
            if number == "B":
                raise error
            return LinkOutcome(number)
        return work

    outcomes = asyncio.run(_run_chunk(["A", "B", "C"], work_raising(ValueError("odd page")), 2))
    assert [o.enterprise for o in outcomes] == ["A", "C"]     # B gets no progress row: still pending
    with pytest.raises(BrokenExecutor):
        asyncio.run(_run_chunk(["A", "B", "C"], work_raising(BrokenExecutor()), 2))

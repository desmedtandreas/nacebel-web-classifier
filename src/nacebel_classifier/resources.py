"""Machine resources: CPU workers and the open-file limit.

The network steps are I/O-bound and run on one asyncio event loop; spreading them over
cores would not make the network faster. What does need other cores is the CPU work done
on every page (verification regexes, link extraction, trafilatura). Done on the event
loop, a single large page stalls every open request and turns them into false timeouts,
so that work goes to a process pool.

By default half of the cores are used, which on an Apple-silicon MacBook leaves the
other half (and the efficiency cores) free and keeps the machine cool.
"""

from __future__ import annotations

import os
import resource
from concurrent.futures import ProcessPoolExecutor


def cpu_workers(requested: int | None = None) -> int:
    if requested:
        return max(1, requested)
    return max(1, (os.cpu_count() or 2) // 2)


def process_pool(requested: int | None = None) -> ProcessPoolExecutor:
    return ProcessPoolExecutor(max_workers=cpu_workers(requested))


def raise_open_file_limit(wanted: int = 8192) -> int:
    """Raise the soft limit on open files towards `wanted` and return the new limit.

    macOS starts shells with a soft limit of 256. Every open connection is a file, so
    at a few hundred concurrent requests the limit is hit and requests fail with
    "Too many open files", which would be recorded as connection errors.
    """
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    target = wanted if hard == resource.RLIM_INFINITY else min(wanted, hard)
    if soft < target:
        try:
            resource.setrlimit(resource.RLIMIT_NOFILE, (target, hard))
            soft = target
        except (ValueError, OSError):
            pass
    return soft


def safe_concurrency(requested: int, open_files: int, reserve: int = 128) -> int:
    """Concurrency that fits within the open-file limit (sockets plus some headroom)."""
    return max(1, min(requested, open_files - reserve))

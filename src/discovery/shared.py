"""One discovery engine for the whole process.

Every user session should use `get_shared_engine()` instead of building its own
clients, so that:
- rate limits hold globally (MusicBrainz 1 req/s, Bandcamp,
  Scaruffi, and the Discogs 55 calls/minute limiter in discogs.py), and
- the in-memory TTL caches are shared by every user.

The engine keeps no per-call state, so many asyncio tasks may call
`discover()` on it concurrently. Its HTTP clients belong to the event loop
that first uses them: use it from one running loop (the bot's), and call
`close_shared_engine()` on shutdown.
"""

from __future__ import annotations

import logging
import threading

from .bandcamp import BandcampClient
from .discogs import DiscogsClient
from .engine import DiscoveryEngine
from .listenbrainz import ListenBrainzClient
from .scaruffi import ScaruffiClient

logger = logging.getLogger(__name__)

_engine: DiscoveryEngine | None = None
_build_lock = threading.Lock()


def get_shared_engine() -> DiscoveryEngine:
    """Return the process-wide DiscoveryEngine, building it on first use."""
    global _engine
    if _engine is None:
        with _build_lock:
            if _engine is None:
                _engine = DiscoveryEngine(
                    bandcamp=BandcampClient(requests_per_second=2.0),
                    discogs=DiscogsClient(),
                    scaruffi=ScaruffiClient(),
                    listenbrainz=ListenBrainzClient(),
                )
                logger.info("Shared discovery engine created")
    return _engine


async def close_shared_engine() -> None:
    """Close the shared engine's HTTP clients. A later get_shared_engine()
    builds a fresh one."""
    global _engine
    with _build_lock:
        engine, _engine = _engine, None
    if engine is None:
        return
    for client in (engine.bandcamp, engine.scaruffi, engine.listenbrainz):
        close = getattr(client, "close", None)
        if close is None:
            continue
        try:
            await close()
        except Exception:
            logger.warning("Error closing %s", type(client).__name__, exc_info=True)

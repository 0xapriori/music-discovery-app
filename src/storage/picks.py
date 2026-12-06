"""Stores for served picks, the last slate and saved picks.

Two layers:

* Recommendation history (artist names already shown to a user). This is the
  file the Telegram bot has always used, data/recommendations/<user>.json
  ({"user_id", "last_updated", "recommendations": [{"artist_name", ...}]}).
  The functions `load_recommendation_history*` and
  `append_recommendation_history` are the one place that reads and writes it:
  the bot's save_recommendations_md tool, the bot's discover_artists filter
  and the HTTP API all go through them, so bot and API agree on what a user
  has already been shown.

* `PicksStore`: the small async interface the HTTP API uses (served history,
  last slate, saved picks). `FilePicksStore` implements it with JSON files;
  a PostgreSQL implementation can replace it without touching callers. The
  interface deals only in user ids and plain dicts.
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import os
import tempfile
from abc import ABC, abstractmethod
from collections.abc import Iterator
from datetime import date
from pathlib import Path
from typing import Any

try:  # POSIX only; the bot and API run on Linux / macOS
    import fcntl
except ImportError:  # pragma: no cover
    fcntl = None  # type: ignore[assignment]


def safe_user_id(user_id: str) -> str:
    return "".join(c if c.isalnum() or c in "-_" else "_" for c in str(user_id))


def atomic_write_json(path: Path, data: Any) -> None:
    """Write JSON atomically: temp file in the same directory, fsync, replace."""
    path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as fh:
            fh.write(json.dumps(data, indent=2, ensure_ascii=False))
            fh.flush()
            os.fsync(fh.fileno())
        os.replace(tmp_name, path)
    except BaseException:
        with contextlib.suppress(FileNotFoundError):
            os.unlink(tmp_name)
        raise


def _read_json(path: Path) -> Any:
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, ValueError, OSError):
        return None


@contextlib.contextmanager
def _file_lock(path: Path) -> Iterator[None]:
    """Exclusive lock across processes (bot and API are separate processes).

    Held only around a synchronous read-modify-write, never across an await.
    """
    if fcntl is None:  # pragma: no cover
        yield
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    lock_path = path.with_name(f".{path.stem}.lock")
    with open(lock_path, "a") as fh:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX)
        try:
            yield
        finally:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)


# ----------------------------------------------------------------------
# Recommendation history (shared by bot and API)
# ----------------------------------------------------------------------


def _history_dir(directory: Path | None) -> Path:
    if directory is not None:
        return Path(directory)
    from src import config  # read at call time so tests can monkeypatch it

    return config.RECOMMENDATIONS_DIR


def recommendation_history_path(user_id: str, directory: Path | None = None) -> Path:
    return _history_dir(directory) / f"{safe_user_id(user_id)}.json"


def load_recommendation_history(user_id: str, directory: Path | None = None) -> list[dict]:
    data = _read_json(recommendation_history_path(user_id, directory))
    if not isinstance(data, dict):
        return []
    recs = data.get("recommendations", [])
    return [r for r in recs if isinstance(r, dict)]


def load_recommendation_history_names(user_id: str, directory: Path | None = None) -> list[str]:
    return [r["artist_name"] for r in load_recommendation_history(user_id, directory) if r.get("artist_name")]


def append_recommendation_history(
    user_id: str,
    recommendations: list[dict],
    directory: Path | None = None,
    today: str | None = None,
) -> list[dict]:
    """Append recommendations (each stamped with recommended_date) to the history.

    Mutates each dict by adding `recommended_date`, as the bot's tool always did.
    Returns the full list after appending.
    """
    today = today or date.today().isoformat()
    path = recommendation_history_path(user_id, directory)
    with _file_lock(path):
        existing = load_recommendation_history(user_id, directory)
        for rec in recommendations:
            rec["recommended_date"] = today
        all_recs = existing + list(recommendations)
        atomic_write_json(
            path, {"user_id": user_id, "last_updated": today, "recommendations": all_recs}
        )
    return all_recs


# ----------------------------------------------------------------------
# PicksStore
# ----------------------------------------------------------------------


class PicksStore(ABC):
    """Per-user picks state for the API. Plain dicts in, plain dicts out.

    A pick dict always has an "id" and an "artist_name".
    A slate dict is {"created_at": ISO-8601 UTC string, "mix": str, "picks": [pick, ...]}.
    """

    @abstractmethod
    async def served_artist_names(self, user_id: str) -> list[str]:
        """Every artist name already shown to this user (bot and API)."""

    @abstractmethod
    async def record_served(self, user_id: str, picks: list[dict]) -> None:
        """Remember that these picks were shown, so they are not repeated."""

    @abstractmethod
    async def load_last_slate(self, user_id: str) -> dict | None: ...

    @abstractmethod
    async def save_last_slate(self, user_id: str, slate: dict) -> None: ...

    @abstractmethod
    async def list_saved(self, user_id: str) -> list[dict]:
        """Saved picks, oldest first. Each is a pick dict plus "saved_at"."""

    @abstractmethod
    async def add_saved(self, user_id: str, pick: dict) -> dict:
        """Save a pick (idempotent by id). Returns the stored entry."""

    @abstractmethod
    async def remove_saved(self, user_id: str, pick_id: str) -> bool:
        """Remove a saved pick. False if it was not saved."""

    @abstractmethod
    async def delete_user(self, user_id: str) -> None:
        """Delete everything stored for this user (history, slate, saved picks)."""


class FilePicksStore(PicksStore):
    """JSON files. Atomic writes; per-user asyncio lock within a process and a
    file lock across processes for the shared history file.

    Layout under `api_dir` (default <DATA_DIR>/api):
      slates/<user>.json   last slate
      saved/<user>.json    {"user_id", "saved": [pick + saved_at, ...]}
    Served history goes to the shared recommendation history (`history_dir`,
    default RECOMMENDATIONS_DIR).
    """

    _locks: dict[str, asyncio.Lock] = {}

    def __init__(self, api_dir: Path | None = None, history_dir: Path | None = None) -> None:
        if api_dir is None:
            from src import config

            api_dir = config.DATA_DIR / "api"
        self.api_dir = Path(api_dir)
        self.history_dir = Path(history_dir) if history_dir is not None else None
        (self.api_dir / "slates").mkdir(parents=True, exist_ok=True)
        (self.api_dir / "saved").mkdir(parents=True, exist_ok=True)

    def _lock(self, kind: str, user_id: str) -> asyncio.Lock:
        key = f"{self.api_dir}:{kind}:{user_id}"
        lock = FilePicksStore._locks.get(key)
        if lock is None:
            lock = FilePicksStore._locks[key] = asyncio.Lock()
        return lock

    def _path(self, kind: str, user_id: str) -> Path:
        return self.api_dir / kind / f"{safe_user_id(user_id)}.json"

    # served history -------------------------------------------------

    async def served_artist_names(self, user_id: str) -> list[str]:
        return load_recommendation_history_names(user_id, self.history_dir)

    async def record_served(self, user_id: str, picks: list[dict]) -> None:
        recs = [
            {
                "artist_name": p["artist_name"],
                "pick_id": p.get("id"),
                "headline": p.get("headline"),
                "start_with_album": p.get("start_with") or "",
                "source": "api",
            }
            for p in picks
            if p.get("artist_name")
        ]
        if recs:
            async with self._lock("history", user_id):
                append_recommendation_history(user_id, recs, self.history_dir)

    # last slate -----------------------------------------------------

    async def load_last_slate(self, user_id: str) -> dict | None:
        data = _read_json(self._path("slates", user_id))
        return data if isinstance(data, dict) and isinstance(data.get("picks"), list) else None

    async def save_last_slate(self, user_id: str, slate: dict) -> None:
        async with self._lock("slates", user_id):
            atomic_write_json(self._path("slates", user_id), slate)

    # saved picks ----------------------------------------------------

    def _read_saved(self, user_id: str) -> list[dict]:
        data = _read_json(self._path("saved", user_id))
        if not isinstance(data, dict):
            return []
        return [p for p in data.get("saved", []) if isinstance(p, dict) and p.get("id")]

    def _write_saved(self, user_id: str, saved: list[dict]) -> None:
        atomic_write_json(self._path("saved", user_id), {"user_id": user_id, "saved": saved})

    async def list_saved(self, user_id: str) -> list[dict]:
        return self._read_saved(user_id)

    async def add_saved(self, user_id: str, pick: dict) -> dict:
        async with self._lock("saved", user_id):
            saved = self._read_saved(user_id)
            for entry in saved:
                if entry["id"] == pick["id"]:
                    return entry
            saved.append(pick)
            self._write_saved(user_id, saved)
            return pick

    async def remove_saved(self, user_id: str, pick_id: str) -> bool:
        async with self._lock("saved", user_id):
            saved = self._read_saved(user_id)
            kept = [p for p in saved if p["id"] != pick_id]
            if len(kept) == len(saved):
                return False
            self._write_saved(user_id, kept)
            return True

    # account deletion -----------------------------------------------

    async def delete_user(self, user_id: str) -> None:
        """Remove the user's files one by one (never a recursive delete)."""
        history = recommendation_history_path(user_id, self.history_dir)
        targets = [
            self._path("slates", user_id),
            self._path("saved", user_id),
            history,
            history.with_suffix(".md"),  # the bot's markdown copy, if any
        ]
        async with self._lock("saved", user_id), self._lock("slates", user_id):
            with _file_lock(history):
                for path in targets:
                    with contextlib.suppress(FileNotFoundError):
                        os.remove(path)
            with contextlib.suppress(FileNotFoundError):
                os.remove(history.with_name(f".{history.stem}.lock"))

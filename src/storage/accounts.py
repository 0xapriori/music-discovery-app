"""Anonymous accounts: bearer token -> user id.

Only the SHA-256 hash of a token is stored. `AccountStore` is a small async
interface over plain values so a PostgreSQL implementation can replace
`FileAccountStore` without touching callers (same pattern as PicksStore).
"""

from __future__ import annotations

import hashlib
import secrets
import string
from abc import ABC, abstractmethod
from datetime import datetime, timezone
from pathlib import Path

from src.storage.picks import _file_lock, _read_json, atomic_write_json

_ID_ALPHABET = string.ascii_lowercase + string.digits


def hash_token(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def new_token() -> str:
    """32 random bytes, URL-safe base64 (43 characters)."""
    return secrets.token_urlsafe(32)


def new_user_id() -> str:
    return "u_" + "".join(secrets.choice(_ID_ALPHABET) for _ in range(12))


class AccountStore(ABC):
    @abstractmethod
    async def create(self, token_hash: str, user_id: str) -> None:
        """Store token_hash -> user_id. Raises ValueError if either already exists."""

    @abstractmethod
    async def user_for_token_hash(self, token_hash: str) -> str | None: ...

    @abstractmethod
    async def delete_user(self, user_id: str) -> int:
        """Remove every token of this user. Returns how many were removed."""

    async def register(self) -> tuple[str, str]:
        """Create an account. Returns (token, user_id); the token is not stored."""
        for _ in range(5):
            token, user_id = new_token(), new_user_id()
            try:
                await self.create(hash_token(token), user_id)
            except ValueError:
                continue
            return token, user_id
        raise RuntimeError("could not allocate a unique account id")


class FileAccountStore(AccountStore):
    """One JSON file: {"tokens": {sha256: {"user_id", "created_at"}}}.

    Atomic writes; a file lock serialises writers across processes and
    within one (nothing is awaited while it is held).
    """

    def __init__(self, path: Path | None = None) -> None:
        if path is None:
            from src import config

            path = config.DATA_DIR / "api" / "accounts.json"
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)

    def _tokens(self) -> dict[str, dict]:
        data = _read_json(self.path)
        tokens = data.get("tokens") if isinstance(data, dict) else None
        return tokens if isinstance(tokens, dict) else {}

    async def create(self, token_hash: str, user_id: str) -> None:
        with _file_lock(self.path):
            tokens = self._tokens()
            if token_hash in tokens or any(v.get("user_id") == user_id for v in tokens.values()):
                raise ValueError("token or user id already exists")
            tokens[token_hash] = {
                "user_id": user_id,
                "created_at": datetime.now(timezone.utc).isoformat(),
            }
            atomic_write_json(self.path, {"tokens": tokens})

    async def user_for_token_hash(self, token_hash: str) -> str | None:
        entry = self._tokens().get(token_hash)
        return entry.get("user_id") if isinstance(entry, dict) else None

    async def delete_user(self, user_id: str) -> int:
        with _file_lock(self.path):
            tokens = self._tokens()
            kept = {h: v for h, v in tokens.items() if v.get("user_id") != user_id}
            removed = len(tokens) - len(kept)
            if removed:
                atomic_write_json(self.path, {"tokens": kept})
            return removed

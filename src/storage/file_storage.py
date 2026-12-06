from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

from src.config import PROFILES_DIR
from src.models.taste_profile import TasteProfile

from .base import StorageBackend


class FileStorage(StorageBackend):
    """JSON file-based storage for taste profiles."""

    def __init__(self, directory: Path | None = None) -> None:
        self.directory = Path(directory) if directory is not None else PROFILES_DIR
        self.directory.mkdir(parents=True, exist_ok=True)

    def _path_for(self, user_id: str) -> Path:
        safe_id = "".join(c if c.isalnum() or c in "-_" else "_" for c in user_id)
        return self.directory / f"{safe_id}.json"

    async def save_profile(self, profile: TasteProfile) -> None:
        """Write atomically: temp file in the same directory, then replace."""
        path = self._path_for(profile.user_id)
        fd, tmp_name = tempfile.mkstemp(
            dir=self.directory, prefix=f".{path.stem}.", suffix=".tmp"
        )
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as fh:
                fh.write(profile.model_dump_json(indent=2))
                fh.flush()
                os.fsync(fh.fileno())
            os.replace(tmp_name, path)
        except BaseException:
            try:
                os.unlink(tmp_name)
            except FileNotFoundError:
                pass
            raise

    async def load_profile(self, user_id: str) -> TasteProfile | None:
        path = self._path_for(user_id)
        if not path.exists():
            return None
        data = json.loads(path.read_text(encoding="utf-8"))
        return TasteProfile.model_validate(data)

    async def list_profiles(self) -> list[str]:
        return [p.stem for p in self.directory.glob("*.json")]

    async def delete_profile(self, user_id: str) -> bool:
        async with self._lock_for(user_id):
            try:
                os.remove(self._path_for(user_id))
            except FileNotFoundError:
                return False
            return True

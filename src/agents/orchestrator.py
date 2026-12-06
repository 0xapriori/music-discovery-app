"""Orchestrator — manages the multi-turn discovery session."""

from __future__ import annotations

import json
import logging
import os
import random
from collections.abc import AsyncIterator
from typing import Any

from openai import AsyncOpenAI

from src.discovery.bandcamp import BandcampClient
from src.discovery.discogs import DiscogsClient
from src.discovery.engine import DiscoveryEngine
from src.discovery.scaruffi import ScaruffiClient
from src.tools.registry import TOOL_DEFINITIONS, TOOL_HANDLERS

from .conversation import ConversationEngine, StreamEvent
from .prompts import ORCHESTRATOR_PROMPT

logger = logging.getLogger(__name__)

# LLM provider config. Set LLM_PROVIDER env var to switch.
_PROVIDERS = {
    "anthropic": {
        "base_url": None,
        "model": "claude-haiku-5-5",
        "env_key": "ANTHROPIC_API_KEY",
        "sdk": "anthropic",
    },
    "deepseek": {
        "base_url": "https://api.deepseek.com",
        "model": "deepseek-chat",
        "env_key": "DEEPSEEK_API_KEY",
        "sdk": "openai",
    },
    "openai": {
        "base_url": None,
        "model": "gpt-4o-mini",
        "env_key": "OPENAI_API_KEY",
        "sdk": "openai",
    },
    "groq": {
        "base_url": "https://api.groq.com/openai/v1",
        "model": "llama-3.3-70b-versatile",
        "env_key": "GROQ_API_KEY",
        "sdk": "openai",
    },
}


class DiscoverySession:
    """Music discovery session using an LLM + Bandcamp/Discogs data.

    No user API key needed — uses server-side LLM key.
    """

    def __init__(self, user_id: str = "default") -> None:
        self.user_id = user_id
        self._llm_client: Any = None
        self._engine: Any = None
        self._bandcamp: BandcampClient | None = None
        self._discogs: DiscogsClient | None = None
        self._discovery: DiscoveryEngine | None = None
        self._provider_name: str = ""

    async def start(self) -> None:
        """Initialize all clients and the conversation engine."""
        self._provider_name = os.environ.get("LLM_PROVIDER", "deepseek").lower()
        provider = _PROVIDERS.get(self._provider_name)
        if not provider:
            raise RuntimeError(f"Unknown LLM_PROVIDER: {self._provider_name}. Use: {list(_PROVIDERS)}")

        api_key = os.environ.get(provider["env_key"])
        if not api_key:
            raise RuntimeError(f"{provider['env_key']} environment variable is required")

        model = os.environ.get("LLM_MODEL", provider["model"])

        # Discovery clients
        self._bandcamp = BandcampClient(requests_per_second=2.0)
        self._discogs = DiscogsClient()
        self._scaruffi = ScaruffiClient()
        self._discovery = DiscoveryEngine(self._bandcamp, self._discogs, self._scaruffi)

        # Build tool handlers
        handlers = dict(TOOL_HANDLERS)
        handlers["discover_artists"] = self._handle_discover_artists

        # Create the right engine based on provider SDK
        if provider.get("sdk") == "anthropic":
            from anthropic import AsyncAnthropic
            from .conversation_anthropic import AnthropicConversationEngine

            self._llm_client = AsyncAnthropic(api_key=api_key)
            self._engine = AnthropicConversationEngine(
                client=self._llm_client,
                model=model,
                system=ORCHESTRATOR_PROMPT,
                tool_definitions=TOOL_DEFINITIONS,
                tool_handlers=handlers,
            )
        else:
            kwargs: dict = {"api_key": api_key}
            if provider["base_url"]:
                kwargs["base_url"] = provider["base_url"]
            self._llm_client = AsyncOpenAI(**kwargs)
            self._engine = ConversationEngine(
                client=self._llm_client,
                model=model,
                system=ORCHESTRATOR_PROMPT,
                tool_definitions=TOOL_DEFINITIONS,
                tool_handlers=handlers,
            )

        logger.info("Session started: provider=%s model=%s", self._provider_name, model)

    async def _handle_discover_artists(self, args: dict) -> str:
        """Handler for the discover_artists tool.

        Automatically filters out previously recommended artists so the user
        always gets fresh results.
        """
        if self._discovery is None:
            return "Discovery engine not initialized"

        tags = args.get("tags", [])
        styles = args.get("styles", [])
        known = list(args.get("known_artist_names", []))
        # Artists this request is explicitly about ("more like billy woods")
        seeds = [s.strip() for s in args.get("seed_artists", []) if isinstance(s, str) and s.strip()][:3]

        # ALWAYS load known artists from the saved profile — don't trust the LLM to pass them all
        from src.storage.file_storage import FileStorage
        storage = FileStorage()
        profile = await storage.load_profile(self.user_id)
        if profile:
            for artist in profile.known_artists:
                if artist.name.lower() not in {k.lower() for k in known}:
                    known.append(artist.name)
            logger.info(
                "Loaded profile for user %s: %d known artists added to filter. Names: %s",
                self.user_id,
                len(profile.known_artists),
                ", ".join(a.name for a in profile.known_artists[:10]),
            )
        else:
            logger.warning("NO PROFILE FOUND for user %s — known artist filter is empty!", self.user_id)

        # Load previously recommended artists and add to filter
        prev_recs = self._load_past_recommendations()
        if prev_recs:
            known.extend(prev_recs)
            logger.info("Filtering %d previously recommended artists", len(prev_recs))

        # Let the user's own taste steer the search: seed it with a rotating
        # random sample of artists from their profile, so each round branches
        # out from a different part of their taste.
        # Only for open requests — if the user named artists ("more like
        # Grouper"), stay on those and do not dilute them.
        if not seeds and profile and profile.known_artists:
            pool = [a.name for a in profile.known_artists]
            random.shuffle(pool)
            seeds = pool[:4]

        # Seeds are artists the user already knows — never recommend them back
        known_keys = {k.lower() for k in known}
        known.extend(s for s in seeds if s.lower() not in known_keys)

        logger.info("Discovery seeds for user %s: %s", self.user_id, seeds)

        candidates = await self._discovery.discover(
            tags=tags, styles=styles, known_artist_names=known, seed_artists=seeds,
        )

        if not candidates:
            return "No candidates found. Try different tags, styles or seed artists."

        # The engine puts a balanced slate first: a fixed mix of established,
        # mid-size and deep-cut artists. Send only that slate to the model.
        results = [c.to_dict() for c in candidates[:8]]
        return json.dumps(results, indent=2)

    def _load_past_recommendations(self) -> list[str]:
        """Load artist names from all past recommendation files for this user."""
        from src.config import RECOMMENDATIONS_DIR

        safe_id = "".join(
            c if c.isalnum() or c in "-_" else "_" for c in self.user_id
        )
        json_path = RECOMMENDATIONS_DIR / f"{safe_id}.json"

        if not json_path.exists():
            return []

        try:
            import json as _json
            data = _json.loads(json_path.read_text())
            recs = data.get("recommendations", [])
            return [r.get("artist_name", "") for r in recs if r.get("artist_name")]
        except Exception:
            logger.debug("Could not load past recommendations for %s", self.user_id)
            return []

    async def send_message(self, user_input: str) -> AsyncIterator[StreamEvent]:
        """Send a user message and yield streaming events."""
        if self._engine is None:
            raise RuntimeError("Session not started. Call start() first.")
        async for event in self._engine.send(user_input):
            yield event

    async def reset(self) -> None:
        """Reset conversation for a fresh discovery round."""
        if self._llm_client is None:
            raise RuntimeError("Session not started.")

        handlers = dict(TOOL_HANDLERS)
        handlers["discover_artists"] = self._handle_discover_artists

        provider = _PROVIDERS[self._provider_name]
        model = os.environ.get("LLM_MODEL", provider["model"])

        if provider.get("sdk") == "anthropic":
            from .conversation_anthropic import AnthropicConversationEngine
            self._engine = AnthropicConversationEngine(
                client=self._llm_client,
                model=model,
                system=ORCHESTRATOR_PROMPT,
                tool_definitions=TOOL_DEFINITIONS,
                tool_handlers=handlers,
            )
        else:
            self._engine = ConversationEngine(
                client=self._llm_client,
                model=model,
                system=ORCHESTRATOR_PROMPT,
                tool_definitions=TOOL_DEFINITIONS,
                tool_handlers=handlers,
            )

    async def close(self) -> None:
        """Clean up resources."""
        if self._bandcamp is not None:
            await self._bandcamp.close()
            self._bandcamp = None
        if self._scaruffi is not None:
            await self._scaruffi.close()
            self._scaruffi = None
        if self._discovery is not None:
            await self._discovery.deezer.close()
            await self._discovery.listenbrainz.close()
        self._llm_client = None
        self._discogs = None
        self._discovery = None
        self._engine = None

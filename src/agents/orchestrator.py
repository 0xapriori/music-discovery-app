"""Orchestrator — manages the multi-turn discovery session."""

from __future__ import annotations

import json
import logging
import os
import random
from collections.abc import AsyncIterator
from typing import Any

from typing import TYPE_CHECKING

from openai import AsyncOpenAI

from src.services.discovery_service import (  # noqa: F401  (pick_profile_seeds re-exported)
    SLATE_SIZE,
    discover_slate,
    model_safe_candidate_dict,
    pick_profile_seeds,
)
from src.storage.file_storage import FileStorage
from src.storage.picks import load_recommendation_history_names
from src.tools.registry import TOOL_DEFINITIONS, TOOL_HANDLERS

from .conversation import ConversationEngine, StreamEvent
from .prompts import ORCHESTRATOR_PROMPT

if TYPE_CHECKING:
    from src.discovery.engine import DiscoveryEngine

logger = logging.getLogger(__name__)

# Candidates sent to the model per discovery call.
_SLATE_SIZE = SLATE_SIZE

# Sent by the bot through send_message() to produce the weekly picks.
WEEKLY_PICKS_MESSAGE = (
    "[SYSTEM] Weekly picks: call discover_artists for this user (open request, "
    "leave seed_artists empty) and present exactly 3 new recommendations in the "
    "normal recommendation format. Open with one friendly line saying these are "
    "this week's picks. Then save them with save_recommendations_md as usual."
)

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
        # Process-wide engine from src.discovery.shared; never closed here.
        self._discovery: DiscoveryEngine | None = None
        self._provider_name: str = ""
        self._storage = FileStorage()
        # Last slate sent to the model: artist_name.lower() -> card dict.
        # Read by the bot layer to render cards / feedback buttons.
        self.last_slate: dict[str, dict] = {}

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

        # One process-wide engine (shared rate limits and caches)
        from src.discovery.shared import get_shared_engine

        self._discovery = get_shared_engine()

        handlers = self._build_handlers()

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

    def _build_handlers(self) -> dict:
        """Static tool handlers plus the ones bound to this session."""
        handlers = dict(TOOL_HANDLERS)
        handlers["discover_artists"] = self._handle_discover_artists
        handlers["mark_artist_known"] = self._handle_mark_artist_known
        return handlers

    async def _handle_mark_artist_known(self, args: dict) -> str:
        """Handler for the mark_artist_known tool: persist to the profile."""
        names = args.get("artist_names", [])
        if isinstance(names, str):
            names = [names]
        names = [n.strip() for n in names if isinstance(n, str) and n.strip()]
        if not names:
            return "No artist names given."
        for name in names:
            await self._storage.add_known_artist(self.user_id, name)
        logger.info("User %s marked known: %s", self.user_id, names)
        return (
            f"Saved {', '.join(names)} as known; they won't be recommended again. "
            "Run discover_artists again to find a replacement."
        )

    async def _handle_discover_artists(self, args: dict) -> str:
        """Handler for the discover_artists tool.

        Automatically filters out previously recommended, known, liked and
        disliked artists so the user always gets fresh results.
        """
        if self._discovery is None:
            return "Discovery engine not initialized"

        result = await discover_slate(
            self._discovery,
            self._storage,
            self.user_id,
            tags=args.get("tags") or [],
            styles=args.get("styles") or [],
            known_artist_names=args.get("known_artist_names") or [],
            seed_artists=args.get("seed_artists") or [],
            mix=args.get("mix"),
            past_recommendations=self._load_past_recommendations(),
            slate_size=_SLATE_SIZE,
        )
        slate = result.candidates

        if not slate:
            self.last_slate = {}
            return "No candidates found. Try different tags, styles or seed artists."

        # The engine puts the slate first (mixed by tier per `mix`).
        # Send only that slate to the model.
        self.last_slate = {
            c.artist_name.lower(): model_safe_candidate_dict(
                c.to_card_dict() if hasattr(c, "to_card_dict") else c.to_dict()
            )
            for c in slate
        }
        # No critic ratings reach the model (owner decision 2026-12-06)
        results = [model_safe_candidate_dict(c.to_dict()) for c in slate]
        return json.dumps(results, indent=2)

    def _load_past_recommendations(self) -> list[str]:
        """Load artist names from all past recommendation files for this user.

        Reads the shared recommendation history (src.storage.picks), the same
        file the HTTP API records served picks into.
        """
        try:
            return load_recommendation_history_names(self.user_id)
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

        handlers = self._build_handlers()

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
        """Release this session. The shared discovery engine stays open; it is
        closed once at shutdown via src.discovery.shared.close_shared_engine()."""
        self._llm_client = None
        self._discovery = None
        self._engine = None
        self.last_slate = {}

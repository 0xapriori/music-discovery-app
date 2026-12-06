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

from src.models.taste_profile import MIX_PREFERENCES, TasteProfile
from src.storage.file_storage import FileStorage
from src.tools.registry import TOOL_DEFINITIONS, TOOL_HANDLERS

from .conversation import ConversationEngine, StreamEvent
from .prompts import ORCHESTRATOR_PROMPT

if TYPE_CHECKING:
    from src.discovery.engine import DiscoveryEngine

logger = logging.getLogger(__name__)

# Seeds sampled from the profile for an open request ("find me something new").
_PROFILE_SEED_COUNT = 4
# Candidates sent to the model per discovery call.
_SLATE_SIZE = 8

# Sent by the bot through send_message() to produce the weekly picks.
WEEKLY_PICKS_MESSAGE = (
    "[SYSTEM] Weekly picks: call discover_artists for this user (open request, "
    "leave seed_artists empty) and present exactly 3 new recommendations in the "
    "normal recommendation format. Open with one friendly line saying these are "
    "this week's picks. Then save them with save_recommendations_md as usual."
)


def pick_profile_seeds(
    profile: TasteProfile, count: int = _PROFILE_SEED_COUNT, rng: random.Random | None = None
) -> list[str]:
    """Sample seed artists from the profile for an open request.

    When the user has liked artists, about half the seeds come from them; the
    rest come from known_artists. If one pool runs short the other fills in.
    Disliked artists are never used as seeds. Case-insensitive de-duplication.
    """
    rng = rng or random
    disliked = {n.lower() for n in profile.disliked_artists}

    def unique(names: list[str]) -> list[str]:
        seen: set[str] = set()
        out: list[str] = []
        for n in names:
            n = n.strip()
            if n and n.lower() not in seen and n.lower() not in disliked:
                seen.add(n.lower())
                out.append(n)
        return out

    liked = unique(profile.liked_artists)
    liked_keys = {n.lower() for n in liked}
    known = [n for n in unique([a.name for a in profile.known_artists]) if n.lower() not in liked_keys]
    rng.shuffle(liked)
    rng.shuffle(known)

    n_liked = min(len(liked), (count + 1) // 2) if liked else 0
    seeds = liked[:n_liked] + known[: count - n_liked]
    if len(seeds) < count:
        seeds += liked[n_liked : n_liked + count - len(seeds)]
    return seeds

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

        tags = args.get("tags", [])
        styles = args.get("styles", [])
        known = [k for k in args.get("known_artist_names", []) if isinstance(k, str) and k.strip()]
        # Artists this request is explicitly about ("more like billy woods")
        seeds = [s.strip() for s in args.get("seed_artists", []) if isinstance(s, str) and s.strip()][:3]

        def add_to_filter(names) -> None:
            keys = {k.lower() for k in known}
            for name in names:
                if name and name.lower() not in keys:
                    known.append(name)
                    keys.add(name.lower())

        # ALWAYS load the saved profile — don't trust the LLM to pass them all
        profile = await self._storage.load_profile(self.user_id)
        if profile:
            add_to_filter(a.name for a in profile.known_artists)
            # Liked and disliked artists were already recommended once
            add_to_filter(profile.liked_artists)
            add_to_filter(profile.disliked_artists)
            logger.info(
                "Loaded profile for user %s: %d known, %d liked, %d disliked artists added to filter",
                self.user_id,
                len(profile.known_artists),
                len(profile.liked_artists),
                len(profile.disliked_artists),
            )
        else:
            logger.warning("NO PROFILE FOUND for user %s — known artist filter is empty!", self.user_id)

        # Load previously recommended artists and add to filter
        prev_recs = self._load_past_recommendations()
        if prev_recs:
            add_to_filter(prev_recs)
            logger.info("Filtering %d previously recommended artists", len(prev_recs))

        # Open request: seed from a rotating sample of the profile, weighted
        # toward liked artists. If the user named artists ("more like
        # Grouper"), stay on those and do not dilute them.
        if not seeds and profile:
            seeds = pick_profile_seeds(profile)

        # Seeds are artists the user already knows — never recommend them back
        add_to_filter(seeds)

        mix = args.get("mix")
        if isinstance(mix, str):
            # The model sometimes wraps the value in extra quotes ('"deep"')
            mix = mix.strip().strip("\"'").strip().lower()
        if mix not in MIX_PREFERENCES:
            mix = profile.mix_preference if profile and profile.mix_preference in MIX_PREFERENCES else "balanced"

        logger.info("Discovery for user %s: seeds=%s mix=%s", self.user_id, seeds, mix)

        candidates = await self._discovery.discover(
            tags=tags, styles=styles, known_artist_names=known, seed_artists=seeds, mix=mix,
        )

        if not candidates:
            self.last_slate = {}
            return "No candidates found. Try different tags, styles or seed artists."

        # The engine puts the slate first (mixed by tier per `mix`).
        # Send only that slate to the model.
        slate = candidates[:_SLATE_SIZE]
        self.last_slate = {
            c.artist_name.lower(): (c.to_card_dict() if hasattr(c, "to_card_dict") else c.to_dict())
            for c in slate
        }
        results = [c.to_dict() for c in slate]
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

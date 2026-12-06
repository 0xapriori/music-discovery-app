"""Writes headline / reason / start_with for a slate of picks with one model call.

The discovery engine chooses the artists; the model only writes copy and picks
a starting album from each pick's own `albums` list. The caller validates the
output (src/services/picks_service.py) and falls back to plain copy when the
call fails, so a writer may raise `PickWriterError` freely.
"""

from __future__ import annotations

import json
import logging
import os
from typing import Any, Protocol

import anthropic
from pydantic import BaseModel, ValidationError

from src.agents.prompts import PICK_COPY_PROMPT
from src.models.taste_profile import TasteProfile

logger = logging.getLogger(__name__)

DEFAULT_MODEL = "claude-haiku-5-5"


class PickWriterError(RuntimeError):
    pass


class PickWriter(Protocol):
    async def write(self, profile: TasteProfile | None, picks: list[dict]) -> list[dict]:
        """Return [{"id", "headline", "reason", "start_with"}, ...] for the picks.

        Output is unvalidated: the caller checks ids and start_with.
        """
        ...


class _CopyItem(BaseModel):
    id: str
    headline: str
    reason: str
    start_with: str


class _CopyOutput(BaseModel):
    picks: list[_CopyItem]


_OUTPUT_SCHEMA: dict[str, Any] = {
    "type": "object",
    "properties": {
        "picks": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string"},
                    "headline": {"type": "string"},
                    "reason": {"type": "string"},
                    "start_with": {"type": "string"},
                },
                "required": ["id", "headline", "reason", "start_with"],
                "additionalProperties": False,
            },
        }
    },
    "required": ["picks"],
    "additionalProperties": False,
}

# Fields from a pick (plus the engine's to_dict context) sent to the model.
_MODEL_FIELDS = (
    "id", "artist_name", "tier", "listeners", "similar_to", "albums",
    "tags", "discogs_styles", "discogs_labels",
)  # never "bio": the engine appends critic ratings to it


def pick_copy_model_name() -> str:
    """API_PICKS_MODEL, else LLM_MODEL when it names a Claude model, else Haiku 5.5.

    LLM_MODEL may name another provider's model (the bot's LLM_PROVIDER can
    be deepseek/openai/groq), so it is only used when it is a Claude model.
    """
    explicit = os.environ.get("API_PICKS_MODEL", "").strip()
    if explicit:
        return explicit
    llm = os.environ.get("LLM_MODEL", "").strip()
    if llm.startswith("claude-"):
        return llm
    return DEFAULT_MODEL


def build_model_input(profile: TasteProfile | None, picks: list[dict]) -> str:
    listener: dict[str, Any] = {}
    if profile is not None:
        listener["loves"] = profile.liked_artists[:25]
        listener["knows"] = [a.name for a in profile.known_artists[:25]]
        if profile.disliked_artists:
            listener["not_for_them"] = profile.disliked_artists[:15]
    payload = {
        "listener": listener,
        "picks": [{k: p[k] for k in _MODEL_FIELDS if p.get(k) not in (None, "", [])} for p in picks],
    }
    return (
        "Write the card copy for each of these picks. Return one entry per pick, "
        "with the same id.\n\n" + json.dumps(payload, ensure_ascii=False, indent=1)
    )


class AnthropicPickWriter:
    """One Messages API call with a JSON-schema output format.

    Claude Haiku 5.5 thinks adaptively by default (thinking counts toward
    max_tokens) and takes no sampling parameters, so none are sent; effort is
    set to low because this is short copywriting.
    """

    def __init__(
        self,
        client: anthropic.AsyncAnthropic | None = None,
        model: str | None = None,
        effort: str = "low",
        max_tokens: int = 8000,
        timeout: float = 45.0,
    ) -> None:
        self._client = client
        self.model = model or pick_copy_model_name()
        self.effort = effort
        self.max_tokens = max_tokens
        self.timeout = timeout

    def _get_client(self) -> anthropic.AsyncAnthropic:
        if self._client is None:
            if not os.environ.get("ANTHROPIC_API_KEY"):
                raise PickWriterError("ANTHROPIC_API_KEY is not set")
            self._client = anthropic.AsyncAnthropic(max_retries=1, timeout=self.timeout)
        return self._client

    async def write(self, profile: TasteProfile | None, picks: list[dict]) -> list[dict]:
        client = self._get_client()
        try:
            response = await client.messages.create(
                model=self.model,
                max_tokens=self.max_tokens,
                system=PICK_COPY_PROMPT,
                messages=[{"role": "user", "content": build_model_input(profile, picks)}],
                output_config={
                    "effort": self.effort,
                    "format": {"type": "json_schema", "schema": _OUTPUT_SCHEMA},
                },
            )
        except anthropic.RateLimitError as e:
            raise PickWriterError("model rate limited") from e
        except anthropic.APIStatusError as e:
            raise PickWriterError(f"model API error {e.status_code}") from e
        except anthropic.APIConnectionError as e:  # includes timeouts
            raise PickWriterError("model connection error or timeout") from e

        if response.stop_reason == "refusal":
            category = getattr(getattr(response, "stop_details", None), "category", None)
            raise PickWriterError(f"model refused (category={category})")
        if response.stop_reason == "max_tokens":
            raise PickWriterError("model output hit max_tokens")
        text = next((b.text for b in response.content if b.type == "text"), "")
        try:
            parsed = _CopyOutput.model_validate_json(text)
        except ValidationError as e:
            raise PickWriterError("model output did not match the schema") from e
        logger.info(
            "Pick copy written: model=%s picks=%d in=%s out=%s",
            self.model, len(parsed.picks), response.usage.input_tokens, response.usage.output_tokens,
        )
        return [item.model_dump() for item in parsed.picks]

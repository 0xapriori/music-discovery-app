"""Subagent definitions for the music discovery pipeline."""

from __future__ import annotations

from dataclasses import dataclass

from .prompts import (
    ARTIST_ANALYST_PROMPT,
    RECOMMENDATION_SYNTHESIZER_PROMPT,
    WEB_DISCOVERY_PROMPT,
)


@dataclass
class SubagentDef:
    """Definition for a specialist subagent."""

    name: str
    description: str
    system_prompt: str
    model: str
    uses_web_search: bool = True


SUBAGENTS: dict[str, SubagentDef] = {
    "web-discovery-agent": SubagentDef(
        name="web-discovery-agent",
        description="Web discovery researcher — searches the internet for candidate artists",
        system_prompt=WEB_DISCOVERY_PROMPT,
        model="claude-sonnet-4-20250514",
    ),
    "artist-analyst-agent": SubagentDef(
        name="artist-analyst-agent",
        description="Artist taste analyst — scores candidates against the taste profile",
        system_prompt=ARTIST_ANALYST_PROMPT,
        model="claude-sonnet-4-20250514",
    ),
    "recommendation-synthesizer": SubagentDef(
        name="recommendation-synthesizer",
        description="Recommendation writer — writes personalized recommendations",
        system_prompt=RECOMMENDATION_SYNTHESIZER_PROMPT,
        model="claude-opus-4-0-20250115",
    ),
}

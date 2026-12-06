"""Tool for saving music recommendations to markdown files."""

from __future__ import annotations

import json
import platform
import subprocess
from datetime import date
from pathlib import Path
from typing import Any

from src.config import RECOMMENDATIONS_DIR


def _open_file(path: Path) -> None:
    """Open a file in the user's default application."""
    system = platform.system()
    if system == "Darwin":
        subprocess.run(["open", str(path)], check=False)
    elif system == "Linux":
        subprocess.run(["xdg-open", str(path)], check=False)
    elif system == "Windows":
        import os

        os.startfile(str(path))  # noqa: S606


def _format_recommendation(idx: int, rec: dict[str, Any]) -> str:
    """Format a single recommendation as a markdown section."""
    artist = rec.get("artist_name", "Unknown Artist")
    headline = rec.get("headline", "")
    score = rec.get("score")
    why = rec.get("why_youll_love_it", "")
    album = rec.get("start_with_album", "")
    tracks = rec.get("start_with_tracks") or []

    lines = [f"### {idx}. {artist}"]

    parts = []
    if headline:
        parts.append(f'*"{headline}"*')
    if score is not None:
        parts.append(f"Score: {score}/10")
    if parts:
        lines.append(" — ".join(parts))

    if why:
        lines.append("")
        lines.append(why)

    if album or tracks:
        lines.append("")
        lines.append(f"**Start with:** {album}" if album else "**Start with:**")
        for track in tracks:
            lines.append(f"- {track}")

    bandcamp_url = rec.get("bandcamp_url")
    if bandcamp_url:
        lines.append("")
        lines.append(f"**Listen & Support:** [{artist} on Bandcamp]({bandcamp_url})")

    return "\n".join(lines)


def _save_recommendations_md_impl(
    user_id: str,
    recommendations: list[dict[str, Any]],
    session_summary: str | None = None,
    *,
    output_dir: Path | None = None,
    open_after_save: bool = True,
) -> dict[str, Any]:
    """Core logic for saving recommendations to markdown. Separated for testability."""
    directory = output_dir or RECOMMENDATIONS_DIR
    directory.mkdir(parents=True, exist_ok=True)
    filepath = directory / f"{user_id}.md"

    today = date.today().isoformat()

    sections: list[str] = []

    # Header — only added if creating a new file
    if not filepath.exists():
        sections.append(f"# Music Discoveries — {user_id}\n")

    # Separator between sessions in an existing file
    if filepath.exists():
        sections.append("\n---\n")

    sections.append(f"## Session: {today}\n")

    if session_summary:
        sections.append(f"> {session_summary}\n")

    for idx, rec in enumerate(recommendations, start=1):
        sections.append(_format_recommendation(idx, rec))

    content = "\n".join(sections) + "\n"

    with open(filepath, "a") as f:
        f.write(content)

    # Write JSON sidecar — APPEND to existing recommendations, don't overwrite
    json_path = directory / f"{user_id}.json"
    existing_recs: list[dict] = []
    if json_path.exists():
        try:
            existing_data = json.loads(json_path.read_text())
            existing_recs = existing_data.get("recommendations", [])
        except (json.JSONDecodeError, ValueError):
            pass

    # Add new recommendations with date stamp
    for rec in recommendations:
        rec["recommended_date"] = today

    all_recs = existing_recs + recommendations

    json_data = {
        "user_id": user_id,
        "last_updated": today,
        "recommendations": all_recs,
    }
    json_path.write_text(json.dumps(json_data, indent=2))

    if open_after_save:
        _open_file(filepath)

    return {
        "content": [
            {
                "type": "text",
                "text": (
                    f"Saved {len(recommendations)} recommendation(s) to {filepath}."
                ),
            }
        ]
    }


async def save_recommendations_md(args: dict[str, Any]) -> dict[str, Any]:
    return _save_recommendations_md_impl(
        user_id=args.get("user_id", "default"),
        recommendations=args.get("recommendations", []),
        session_summary=args.get("session_summary"),
        open_after_save=False,
    )

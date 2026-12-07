"""Version 1 of the HTTP API for the iOS app, mounted at /v1.

Every route except /v1/health requires `Authorization: Bearer <token>`; the
user id always comes from `server.auth.current_user_id` (via require_user), never from the path
or the body, so a caller can only read and write their own data.

Discovery, taste profiles and feedback storage are the existing ones
(src.services.discovery_service, src.storage). See docs/api-v1.md.
"""

from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Annotated, Literal

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from pydantic import BaseModel, ConfigDict, Field, StringConstraints

from src.models.taste_profile import TasteProfile
from src.services.chat_service import (
    ChatService,
    ChatTimeout,
    ChatUnavailable,
    PlaylistImportError,
    import_playlist_for_user,
)
from src.services.picks_service import (
    MAX_PICKS,
    DiscoveryTimeout,
    OnboardingRequired,
    PicksService,
    RefreshRateLimited,
    RefreshRateLimiter,
)
from src.storage.base import StorageBackend
from src.storage.picks import PicksStore

from .auth import client_ip, get_account_store, registration_enabled, require_user

logger = logging.getLogger(__name__)

# ----------------------------------------------------------------------
# Schemas
# ----------------------------------------------------------------------

Mix = Literal["balanced", "deep", "safe"]
Verdict = Literal["love", "known", "dislike"]
ArtistName = Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class _Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ErrorResponse(BaseModel):
    detail: str


class OnboardingRequest(_Strict):
    loved_artists: list[ArtistName] = Field(
        min_length=1, max_length=15, description="Artists the user loves (1-15)."
    )
    mix: Mix | None = Field(
        default=None,
        description="How deep picks go: balanced (default), deep (mostly small artists) or safe.",
    )


class ProfileCounts(BaseModel):
    liked: int
    known: int
    disliked: int
    saved: int


class ProfileSummary(BaseModel):
    onboarded: bool = Field(description="False until the user has named at least one artist.")
    liked_artists: list[str]
    known_artists: list[str]
    disliked_artists: list[str]
    mix_preference: Mix
    counts: ProfileCounts


class PicksRequest(_Strict):
    count: int = Field(default=MAX_PICKS, ge=1, le=MAX_PICKS, description="Number of picks (1-8).")
    mix: Mix | None = Field(default=None, description="Override the profile's mix for a newly built slate.")
    refresh: bool = Field(
        default=False,
        description="Build a new slate even if today's (under 20 hours old) exists. Rate limited.",
    )


class PickLinks(BaseModel):
    musicbrainz_url: str | None
    bandcamp: str = Field(description="Bandcamp search for the start_with album, or the artist.")
    apple_music: str = Field(description="Apple Music search for the start_with album, or the artist.")
    spotify: str | None = Field(
        default=None, description="Spotify search for the start_with album, or the artist."
    )


class Pick(BaseModel):
    id: str = Field(description="Stable id for the artist: MusicBrainz id when known, else a slug.")
    artist_name: str
    tier: str = Field(description="established | mid | deep_cut | unknown")
    listeners: int | None = Field(description="ListenBrainz listener count; null when unknown.")
    similar_to: list[str] = Field(description="The user's own artists that led to this pick.")
    albums: list[str] = Field(description='Studio albums as "Title (Year)".')
    start_with: str | None = Field(description="Entry from `albums` to start with, or null.")
    cover_url: str | None = Field(description="Cover of start_with when known, else the artist's default cover.")
    headline: str
    reason: str
    links: PickLinks


class PicksResponse(BaseModel):
    generated_at: datetime
    mix: Mix
    reused: bool = Field(description="True when this is the stored daily slate rather than a new one.")
    picks: list[Pick]


class FeedbackRequest(_Strict):
    artist_name: ArtistName
    verdict: Verdict


class FeedbackResponse(BaseModel):
    artist_name: str
    verdict: Verdict
    counts: ProfileCounts


class SavePickRequest(_Strict):
    pick_id: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=200)]


class SavedPick(Pick):
    saved_at: datetime


class SavedList(BaseModel):
    picks: list[SavedPick]


class Health(BaseModel):
    status: Literal["ok"]


class RegisterResponse(BaseModel):
    token: str = Field(description="Bearer token for every other call. Shown once; store it on the device.")
    user_id: str


class LovedArtistsRequest(_Strict):
    loved_artists: list[ArtistName] = Field(
        min_length=1, max_length=15, description="Artists to add to the user's loved artists (1-15)."
    )


class MixRequest(_Strict):
    mix: Mix


class PicksStatus(BaseModel):
    state: Literal["none", "building", "ready"] = Field(
        description="building: a slate is being made; ready: today's slate exists; none: neither."
    )
    generated_at: datetime | None = Field(default=None, description="Set when state is ready.")


class PlaylistImportRequest(_Strict):
    url: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=2000)]
    mix: Mix | None = Field(default=None, description="Optional mix preference to save along with the import.")
    build_picks: bool = Field(
        default=True,
        description="When true, kick off a background picks build after importing.",
    )


class ImportedPlaylistInfo(BaseModel):
    source: str
    playlist_name: str
    imported_count: int
    added_count: int
    artists_preview: list[str]


class PlaylistImportResponse(ImportedPlaylistInfo):
    profile: ProfileSummary


class ChatRequest(_Strict):
    message: Annotated[str, StringConstraints(strip_whitespace=True, min_length=1, max_length=4000)]


class ChatMessage(BaseModel):
    id: str
    role: Literal["user", "assistant"]
    text: str
    outro: str = ""
    picks: list[Pick] = Field(default_factory=list)
    created_at: datetime


class ChatHistoryResponse(BaseModel):
    messages: list[ChatMessage]


class ChatResponse(BaseModel):
    message: ChatMessage
    profile: ProfileSummary
    imported: ImportedPlaylistInfo | None = None


# ----------------------------------------------------------------------
# Dependencies
# ----------------------------------------------------------------------


@dataclass
class ApiV1Deps:
    storage: StorageBackend
    picks_store: PicksStore
    picks: PicksService
    chat: ChatService | None = None
    register_limiter: RefreshRateLimiter = field(
        default_factory=lambda: RefreshRateLimiter(limit=5, window_seconds=3600)
    )

    def chat_service(self) -> ChatService:
        if self.chat is None:
            self.chat = ChatService(
                self.storage,
                turn_timeout=float(os.environ.get("API_DISCOVERY_TIMEOUT_SECONDS", "120")),
            )
        return self.chat


_default_deps: ApiV1Deps | None = None


def get_deps() -> ApiV1Deps:
    """Default wiring (files + shared engine + Anthropic writer). Tests override this."""
    global _default_deps
    if _default_deps is None:
        from src.discovery.shared import get_shared_engine
        from src.services.links import itunes_album_lookup
        from src.services.pick_writer import AnthropicPickWriter
        from src.storage.file_storage import FileStorage
        from src.storage.picks import FilePicksStore

        storage = FileStorage()
        picks_store = FilePicksStore()
        timeout = float(os.environ.get("API_DISCOVERY_TIMEOUT_SECONDS", "120"))
        _default_deps = ApiV1Deps(
            storage=storage,
            picks_store=picks_store,
            picks=PicksService(
                storage,
                picks_store,
                engine_provider=get_shared_engine,
                writer=AnthropicPickWriter(),
                discovery_timeout=timeout,
                limiter=RefreshRateLimiter(
                    limit=int(os.environ.get("API_REFRESH_LIMIT_PER_HOUR", "10")), window_seconds=3600
                ),
                media_lookup=itunes_album_lookup,
            ),
            chat=ChatService(storage, turn_timeout=timeout, media_lookup=itunes_album_lookup),
        )
    return _default_deps


UserId = Annotated[str, Depends(require_user)]
Deps = Annotated[ApiV1Deps, Depends(get_deps)]

_AUTH_ERRORS = {
    401: {"model": ErrorResponse, "description": "Missing or invalid bearer token."},
    503: {"model": ErrorResponse, "description": "Authentication is not configured on the server."},
}

router = APIRouter(prefix="/v1", tags=["v1"])
authed = APIRouter(responses=_AUTH_ERRORS)


async def _summary(deps: ApiV1Deps, user_id: str, profile: TasteProfile | None) -> ProfileSummary:
    saved = await deps.picks_store.list_saved(user_id)
    p = profile or TasteProfile(user_id=user_id)
    known = [a.name for a in p.known_artists]
    mix = p.mix_preference if p.mix_preference in ("balanced", "deep", "safe") else "balanced"
    return ProfileSummary(
        onboarded=bool(p.liked_artists or p.known_artists),
        liked_artists=list(p.liked_artists),
        known_artists=known,
        disliked_artists=list(p.disliked_artists),
        mix_preference=mix,
        counts=ProfileCounts(
            liked=len(p.liked_artists), known=len(known), disliked=len(p.disliked_artists), saved=len(saved)
        ),
    )


# ----------------------------------------------------------------------
# Routes
# ----------------------------------------------------------------------


@router.get("/health", response_model=Health)
async def health() -> Health:
    return Health(status="ok")


@router.post(
    "/register",
    response_model=RegisterResponse,
    status_code=status.HTTP_201_CREATED,
    responses={
        403: {"model": ErrorResponse, "description": "Open registration is disabled."},
        429: {"model": ErrorResponse, "description": "Too many registrations from this address; see Retry-After."},
    },
)
async def register(request: Request, deps: Deps) -> RegisterResponse:
    """Create an anonymous account. No auth. Enabled only when API_OPEN_REGISTRATION=1."""
    if not registration_enabled():
        raise HTTPException(status.HTTP_403_FORBIDDEN, "Registration is closed.")
    try:
        deps.register_limiter.hit(client_ip(request))
    except RefreshRateLimited as e:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many sign-ups from this network. Try again later.",
            headers={"Retry-After": str(e.retry_after)},
        )
    token, user_id = await get_account_store().register()
    logger.info("Registered anonymous account %s", user_id)
    return RegisterResponse(token=token, user_id=user_id)


async def _add_loved(deps: ApiV1Deps, user_id: str, names: list[str]) -> TasteProfile | None:
    profile = None
    for name in names:
        profile = await deps.storage.record_feedback(user_id, name, "love")
    return profile


@authed.post("/onboarding", response_model=ProfileSummary)
async def onboarding(body: OnboardingRequest, user_id: UserId, deps: Deps) -> ProfileSummary:
    """Create or update the caller's profile: loved artists are added to liked_artists.

    Also starts building today's slate in the background (unless one is fresh
    or already building); poll GET /v1/picks/status, then POST /v1/picks.
    """
    profile = await _add_loved(deps, user_id, body.loved_artists)
    if body.mix is not None:
        profile = await deps.storage.set_mix_preference(user_id, body.mix)
    await deps.picks.start_background_build(user_id)
    return await _summary(deps, user_id, profile)


@authed.post("/profile/artists", response_model=ProfileSummary)
async def add_profile_artists(body: LovedArtistsRequest, user_id: UserId, deps: Deps) -> ProfileSummary:
    """Add loved artists (merged, case-insensitive). Does not start a build."""
    profile = await _add_loved(deps, user_id, body.loved_artists)
    if deps.chat is not None:
        for name in body.loved_artists:
            deps.chat.note_feedback(user_id, name, "love")
    return await _summary(deps, user_id, profile)


@authed.delete("/profile/artists", response_model=ProfileSummary)
async def remove_profile_artist(
    user_id: UserId,
    deps: Deps,
    name: Annotated[str, Query(min_length=1, max_length=200, description="Artist name to remove from profile.")],
) -> ProfileSummary:
    """Remove an artist from liked, known, and disliked lists (case-insensitive)."""
    clean = name.strip()
    if not clean:
        raise HTTPException(status.HTTP_422_UNPROCESSABLE_ENTITY, "Artist name must not be empty.")
    profile = await deps.storage.remove_artist(user_id, clean)
    if deps.chat is not None:
        deps.chat.note_feedback(user_id, clean, "removed")
    return await _summary(deps, user_id, profile)


@authed.put("/profile/mix", response_model=ProfileSummary)
async def set_profile_mix(body: MixRequest, user_id: UserId, deps: Deps) -> ProfileSummary:
    """Set how deep picks go. Applies to the next slate built."""
    profile = await deps.storage.set_mix_preference(user_id, body.mix)
    return await _summary(deps, user_id, profile)


@authed.get("/profile", response_model=ProfileSummary)
async def get_profile(user_id: UserId, deps: Deps) -> ProfileSummary:
    return await _summary(deps, user_id, await deps.storage.load_profile(user_id))


@authed.post(
    "/picks",
    response_model=PicksResponse,
    responses={
        409: {"model": ErrorResponse, "description": "No profile yet: call /v1/onboarding first."},
        429: {"model": ErrorResponse, "description": "Too many refreshes; see Retry-After."},
        504: {"model": ErrorResponse, "description": "Discovery took too long."},
    },
)
async def picks(user_id: UserId, deps: Deps, body: PicksRequest | None = None) -> PicksResponse:
    """Today's picks. Reuses the stored slate while it is under 20 hours old unless refresh is true."""
    body = body or PicksRequest()
    try:
        slate = await deps.picks.get_picks(user_id, count=body.count, mix=body.mix, refresh=body.refresh)
    except OnboardingRequired:
        raise HTTPException(status.HTTP_409_CONFLICT, "No artists in your profile yet. Call POST /v1/onboarding first.")
    except RefreshRateLimited as e:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "Too many refreshes. Try again later.",
            headers={"Retry-After": str(e.retry_after)},
        )
    except DiscoveryTimeout:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "Finding picks took too long. Please try again in a minute.",
        )
    return PicksResponse(
        generated_at=slate["created_at"], mix=slate["mix"], reused=slate["reused"], picks=slate["picks"]
    )


@authed.get("/picks/status", response_model=PicksStatus, response_model_exclude_none=True)
async def picks_status(user_id: UserId, deps: Deps) -> PicksStatus:
    """Cheap poll: is today's slate building, ready, or neither."""
    return PicksStatus(**await deps.picks.status(user_id))


@authed.post("/feedback", response_model=FeedbackResponse)
async def feedback(body: FeedbackRequest, user_id: UserId, deps: Deps) -> FeedbackResponse:
    profile = await deps.storage.record_feedback(user_id, body.artist_name, body.verdict)
    if deps.chat is not None:
        deps.chat.note_feedback(user_id, body.artist_name, body.verdict)
    summary = await _summary(deps, user_id, profile)
    return FeedbackResponse(artist_name=body.artist_name, verdict=body.verdict, counts=summary.counts)


@authed.get("/saved", response_model=SavedList)
async def list_saved(user_id: UserId, deps: Deps) -> SavedList:
    return SavedList(picks=await deps.picks_store.list_saved(user_id))


@authed.post(
    "/playlist",
    response_model=PlaylistImportResponse,
    responses={400: {"model": ErrorResponse, "description": "Unsupported, private, or empty playlist link."}},
)
async def import_playlist(
    body: PlaylistImportRequest, user_id: UserId, deps: Deps
) -> PlaylistImportResponse:
    """Import artists from a Spotify, Apple Music, or Bandcamp URL into the caller's profile."""
    chat = deps.chat_service()
    try:
        summary = await import_playlist_for_user(
            deps.storage, user_id, body.url, importer=chat._playlist_importer
        )
    except PlaylistImportError as e:
        raise HTTPException(status.HTTP_400_BAD_REQUEST, str(e))
    profile = summary.profile
    if body.mix is not None:
        profile = await deps.storage.set_mix_preference(user_id, body.mix)
    if body.build_picks:
        await deps.picks.start_background_build(user_id)
    return PlaylistImportResponse(
        source=summary.source,
        playlist_name=summary.playlist_name,
        imported_count=summary.imported_count,
        added_count=summary.added_count,
        artists_preview=summary.artists_preview,
        profile=await _summary(deps, user_id, profile),
    )


@authed.get("/chat/history", response_model=ChatHistoryResponse)
async def get_chat_history(user_id: UserId, deps: Deps) -> ChatHistoryResponse:
    """Return the caller's saved chat messages (with any recommendation cards)."""
    messages = await deps.chat_service().get_history(user_id)
    return ChatHistoryResponse(messages=messages)


@authed.post(
    "/chat",
    response_model=ChatResponse,
    responses={
        503: {"model": ErrorResponse, "description": "Chat is not configured on the server."},
        504: {"model": ErrorResponse, "description": "Chat response took too long."},
    },
)
async def post_chat(body: ChatRequest, user_id: UserId, deps: Deps) -> ChatResponse:
    """Send a chat message, artist name, or playlist link to Wax."""
    try:
        result = await deps.chat_service().send(user_id, body.message)
    except ChatUnavailable as e:
        raise HTTPException(status.HTTP_503_SERVICE_UNAVAILABLE, str(e))
    except ChatTimeout:
        raise HTTPException(
            status.HTTP_504_GATEWAY_TIMEOUT,
            "Wax took too long to answer. Please try again in a moment.",
        )
    profile = await deps.storage.load_profile(user_id)
    return ChatResponse(
        message=result["message"],
        profile=await _summary(deps, user_id, profile),
        imported=result.get("imported"),
    )


@authed.post("/chat/reset", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def reset_chat(user_id: UserId, deps: Deps) -> Response:
    """Clear the current chat thread while keeping the user's taste profile."""
    await deps.chat_service().reset(user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@authed.post(
    "/saved",
    response_model=SavedPick,
    status_code=status.HTTP_201_CREATED,
    responses={404: {"model": ErrorResponse, "description": "pick_id is not in your latest picks."}},
)
async def add_saved(body: SavePickRequest, user_id: UserId, deps: Deps) -> SavedPick:
    """Save a pick from the caller's latest slate or chat history (idempotent). The full pick is stored."""
    for entry in await deps.picks_store.list_saved(user_id):
        if entry["id"] == body.pick_id:
            return SavedPick(**entry)
    slate = await deps.picks_store.load_last_slate(user_id)
    pick = next((p for p in (slate or {}).get("picks", []) if p.get("id") == body.pick_id), None)
    if pick is None and deps.chat is not None:
        pick = await deps.chat.find_pick(user_id, body.pick_id)
    if pick is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That pick is not in your latest picks.")
    entry = await deps.picks_store.add_saved(
        user_id, {**pick, "saved_at": datetime.now(timezone.utc).isoformat()}
    )
    return SavedPick(**entry)


@authed.delete(
    "/saved/{pick_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    response_class=Response,
    responses={404: {"model": ErrorResponse, "description": "Not in your saved picks."}},
)
async def delete_saved(pick_id: str, user_id: UserId, deps: Deps) -> Response:
    if not await deps.picks_store.remove_saved(user_id, pick_id):
        raise HTTPException(status.HTTP_404_NOT_FOUND, "That pick is not in your saved picks.")
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@authed.delete("/account", status_code=status.HTTP_204_NO_CONTENT, response_class=Response)
async def delete_account(user_id: UserId, deps: Deps) -> Response:
    """Delete the caller's profile, history, slate, saved picks, chat and token(s)."""
    await deps.picks.cancel_build(user_id)
    if deps.chat is not None:
        await deps.chat.delete_user(user_id)
    await deps.storage.delete_profile(user_id)
    await deps.picks_store.delete_user(user_id)
    await get_account_store().delete_user(user_id)
    logger.info("Deleted account %s", user_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


router.include_router(authed)

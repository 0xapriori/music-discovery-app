"""Authentication for the /v1 API.

The only thing routes depend on is `current_user_id(request) -> str`. Today it
accepts two kinds of bearer token: registered anonymous-account tokens
(POST /v1/register) and development tokens from env. Sign in with Apple will
replace the backing; only `current_user_id` changes.
"""

from __future__ import annotations

import hmac
import os

from fastapi import HTTPException, Request, Security, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer

from src.storage.accounts import AccountStore, FileAccountStore, hash_token

DEV_TOKENS_ENV = "API_DEV_TOKENS"
OPEN_REGISTRATION_ENV = "API_OPEN_REGISTRATION"

_account_store: AccountStore | None = None


def get_account_store() -> AccountStore:
    """Process-wide account store (files for now). Tests replace `_account_store`."""
    global _account_store
    if _account_store is None:
        _account_store = FileAccountStore()
    return _account_store


def registration_enabled() -> bool:
    return os.environ.get(OPEN_REGISTRATION_ENV, "").strip() == "1"


def _dev_token_table() -> dict[str, str]:
    """Parse API_DEV_TOKENS="token1:user1,token2:user2". Read on every call."""
    raw = os.environ.get(DEV_TOKENS_ENV, "")
    table: dict[str, str] = {}
    for pair in raw.split(","):
        token, sep, user_id = pair.strip().partition(":")
        if sep and token.strip() and user_id.strip():
            table[token.strip()] = user_id.strip()
    return table


def _bearer_token(request: Request) -> str | None:
    header = request.headers.get("authorization", "")
    scheme, _, token = header.partition(" ")
    if scheme.lower() != "bearer" or not token.strip():
        return None
    return token.strip()


async def current_user_id(request: Request) -> str:
    """Return the caller's user id from `Authorization: Bearer <token>`.

    This is the single auth seam for every authenticated /v1 route: routes take
    the user id only from here, never from the path or body. When Sign in with
    Apple replaces the current schemes, only this function changes (verify the
    session token issued after Apple sign-in and return its user id).

    Current schemes:
    - registered tokens: SHA-256 of the token looked up in the account store
    - development tokens: env API_DEV_TOKENS, comma-separated token:user_id
      pairs, compared in constant time
    Answers:
    - registration disabled (API_OPEN_REGISTRATION != 1) AND API_DEV_TOKENS
      unset/empty -> 503 (auth not configured; never fall open)
    - missing, malformed or unknown token -> 401
    """
    table = _dev_token_table()
    if not table and not registration_enabled():
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Authentication is not configured on this server.",
        )
    token = _bearer_token(request)
    if token is not None:
        match: str | None = None
        for known, user_id in table.items():  # check every entry: no early exit
            if hmac.compare_digest(known.encode(), token.encode()):
                match = user_id
        if match is not None:
            return match
        user_id = await get_account_store().user_for_token_hash(hash_token(token))
        if user_id:
            return user_id
    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Missing or invalid bearer token.",
        headers={"WWW-Authenticate": "Bearer"},
    )


# Declares the bearer scheme in the OpenAPI description (for generated clients).
# auto_error=False: current_user_id decides between 401 and 503.
_bearer_scheme = HTTPBearer(auto_error=False, description="Bearer token from POST /v1/register (or a dev token).")


async def require_user(
    request: Request,
    _credentials: HTTPAuthorizationCredentials | None = Security(_bearer_scheme),
) -> str:
    """FastAPI dependency for /v1 routes: delegates to current_user_id."""
    return await current_user_id(request)


def client_ip(request: Request) -> str:
    """First address in X-Forwarded-For (Railway's proxy sets it), else the peer.

    X-Forwarded-For is client-controlled when the app is reached without a
    proxy in front; only trust it behind one.
    """
    forwarded = request.headers.get("x-forwarded-for", "")
    first = forwarded.split(",")[0].strip()
    if first:
        return first
    return request.client.host if request.client else "unknown"

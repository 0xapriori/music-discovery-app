# HTTP API v1

Mounted at `/v1` by `server/main.py`, which also serves the built web client from `web/dist`. Code: `server/api_v1.py` (routes and schemas), `server/auth.py` (auth), `src/services/` (discovery, picks, copy writer, links), `src/storage/picks.py` and `src/storage/accounts.py` (stores). The machine-readable description is `GET /openapi.json`.

## Endpoints

All bodies are JSON. Unknown body fields are rejected with 422. Errors are `{"detail": "..."}`.

| Method and path | Auth | Body | Success |
|---|---|---|---|
| `GET /v1/health` | no | | 200 `{"status": "ok"}` |
| `POST /v1/register` | no | none | 201 `{"token": str, "user_id": str}` |
| `POST /v1/onboarding` | yes | `{"loved_artists": [str] (1-15), "mix"?: Mix}` | 200 ProfileSummary; also starts building today's slate in the background |
| `GET /v1/profile` | yes | | 200 ProfileSummary |
| `POST /v1/profile/artists` | yes | `{"loved_artists": [str] (1-15)}` | 200 ProfileSummary (no build started) |
| `PUT /v1/profile/mix` | yes | `{"mix": Mix}` | 200 ProfileSummary |
| `POST /v1/picks` | yes | `{"count"?: 1-8 (default 8), "mix"?: Mix, "refresh"?: bool}` (body optional) | 200 PicksResponse |
| `GET /v1/picks/status` | yes | | 200 `{"state": "none" \| "building" \| "ready", "generated_at"?: datetime}` (`generated_at` only when ready) |
| `POST /v1/feedback` | yes | `{"artist_name": str, "verdict": "love" \| "known" \| "dislike"}` | 200 `{"artist_name", "verdict", "counts": Counts}` |
| `GET /v1/saved` | yes | | 200 `{"picks": [SavedPick]}` oldest first |
| `POST /v1/saved` | yes | `{"pick_id": str}` | 201 SavedPick (idempotent) |
| `DELETE /v1/saved/{pick_id}` | yes | | 204 |
| `DELETE /v1/account` | yes | | 204; deletes profile, history, slate, saved picks and the token |

Types:
- `Mix` = `"balanced" | "deep" | "safe"`
- `Counts` = `{"liked": int, "known": int, "disliked": int, "saved": int}`
- `ProfileSummary` = `{"onboarded": bool, "liked_artists": [str], "known_artists": [str], "disliked_artists": [str], "mix_preference": Mix, "counts": Counts}`
- `Pick` = `{"id": str, "artist_name": str, "tier": "established" | "mid" | "deep_cut" | "unknown", "listeners": int | null, "similar_to": [str], "albums": [str], "start_with": str | null, "cover_url": str | null, "headline": str, "reason": str, "links": {"musicbrainz_url": str | null, "bandcamp": str, "apple_music": str}}`
  - `id`: MusicBrainz id when known, else a slug of the name. `albums` entries look like `"Title (Year)"`; `start_with` is one of them or null; `cover_url` is the cover of `start_with` when known, else the artist's default cover. `bandcamp` / `apple_music` are search links for the start_with album, or for the artist.
- `PicksResponse` = `{"generated_at": datetime, "mix": Mix, "reused": bool, "picks": [Pick]}`. `reused` is true when the slate already existed when the request arrived (including one built in the background after onboarding).
- `SavedPick` = `Pick` + `{"saved_at": datetime}`

Error statuses:
- every authenticated route: 401 (missing/unknown token, with `WWW-Authenticate: Bearer`), 503 (auth not configured)
- register: 403 (registration closed), 429 (more than 5 per hour from one address; `Retry-After`)
- picks: 409 (profile has no artists: onboard first), 429 (more than 10 `refresh: true` per hour; `Retry-After`), 504 (discovery took longer than `API_DISCOVERY_TIMEOUT_SECONDS`, default 120)
- saved: 404 (POST: pick not in your latest slate; DELETE: not saved)
- 422: body validation

Suggested client flow: `register` -> store the token -> `onboarding` -> poll `picks/status` every 2-3 s until `ready` (or `none` = the build failed) -> `POST /v1/picks`. Calling `POST /v1/picks` while `building` simply waits for the same build.

## Picks rules

- The discovery engine chooses, ranks and tier-mixes the artists (the same call the Telegram bot makes, `src/services/discovery_service.py`). One model call writes `headline` and `reason` and picks `start_with` for the whole slate. A `start_with` not in that pick's `albums` becomes null. If the model call fails, picks come back with plain copy built from `similar_to` and a null `start_with`.
- No critic ratings: the model never receives the engine's bio text (which carries Scaruffi / Fantano ratings), and any sentence of model copy mentioning a critic or a score is dropped (a headline is replaced).
- One build per user at a time; slates always have 8 picks and `count` returns the first `count`. A build started by onboarding uses the profile's mix.
- Daily picks: without `refresh`, the stored slate is returned while under 20 hours old. Every new slate is recorded as served in the same per-user history file the bot uses (`<DATA_DIR>/recommendations/<user>.json`), so neither bot nor API repeats an artist.

## Authentication

Every route except `/v1/health` and `/v1/register` needs `Authorization: Bearer <token>`. The user id comes only from the token, never from the path or body. All routes go through `server.auth.current_user_id(request)`; Sign in with Apple will replace its backing, and only that function changes.

Accepted tokens:
- registered tokens from `POST /v1/register` (32 random bytes, URL-safe). Only the SHA-256 hash is stored (`<DATA_DIR>/api/accounts.json`), mapped to a user id `u_<12 chars>`. A lost token cannot be recovered.
- development tokens: env `API_DEV_TOKENS` = comma-separated `token:user_id` pairs, compared in constant time.

Registration is enabled only with `API_OPEN_REGISTRATION=1` (else 403), and is limited to 5 per hour per client address (first `X-Forwarded-For` entry when present, else the peer address; in memory). Every authenticated route returns 503 when registration is disabled and `API_DEV_TOKENS` is unset.

## Running locally

```
cd /Users/apriori/music-discovery-app
API_OPEN_REGISTRATION=1 MUSIC_DISCOVERY_DATA_DIR=/tmp/mda-data \
  python3 -m uvicorn server.main:app --port 8765
```

Environment:
- `API_OPEN_REGISTRATION=1` and/or `API_DEV_TOKENS`: at least one is required for authenticated routes.
- `ANTHROPIC_API_KEY`: for the copy writer. Without it, picks still work with plain fallback copy.
- `API_PICKS_MODEL`: copy-writer model. Default: `LLM_MODEL` if it names a Claude model, else `claude-haiku-5-5`.
- `MUSIC_DISCOVERY_DATA_DIR`: moves all data (profiles, history, API stores, accounts, caches) away from `<repo>/data`.
- `API_DISCOVERY_TIMEOUT_SECONDS` (120), `API_REFRESH_LIMIT_PER_HOUR` (10).
- `API_CORS_ORIGINS`: comma-separated origins allowed cross-origin (e.g. a Vite dev server). Unset: same origin only (no CORS headers).
- `DISCOGS_TOKEN`, `LISTENBRAINZ_TOKEN`: read by the discovery engine, as in the bot.

Responses carry `X-Content-Type-Options: nosniff` and `Referrer-Policy: no-referrer`. App logs (`src.*`, `server.*`, including per-slate `Slate timing ... discovery=..s model=..s`) print to stderr at INFO.

## Container

`Dockerfile` builds `web/` in a Node 20 stage and copies `web/dist` into the Python image. `CMD ["python", "start.py"]`:
- `RUN_API` unset: `start.py` execs `python telegram_bot.py` (same as the old image).
- `RUN_API=1`: runs the bot and `uvicorn server.main:app --host 0.0.0.0 --port $PORT` (default 8080); SIGTERM is forwarded to both; if either exits, the other is stopped and the container exits non-zero.

## Storage

Profiles and feedback: `StorageBackend` (`src/storage/base.py`, files in `file_storage.py`). Served history, last slate, saved picks: `PicksStore` (`src/storage/picks.py`). Accounts: `AccountStore` (`src/storage/accounts.py`). The file implementations write atomically with per-user locks; the shared history file and the accounts file also take a file lock (the bot process writes the history too).

## Proposed PostgreSQL layout (proposal only, not implemented)

```sql
create table users (
  id             text primary key,             -- u_xxxxxxxxxxxx, or the dev user id
  apple_sub      text unique,                  -- Sign in with Apple subject, later
  mix_preference text not null default 'balanced' check (mix_preference in ('balanced','deep','safe')),
  weekly_picks   boolean not null default false,
  summary        text not null default '',
  created_at     timestamptz not null default now()
);

create table api_tokens (
  token_sha256 char(64) primary key,           -- never the token itself
  user_id      text not null references users(id) on delete cascade,
  created_at   timestamptz not null default now(),
  last_used_at timestamptz
);

-- Current state of each artist in a user's profile.
create table profile_artists (
  user_id     text not null references users(id) on delete cascade,
  artist_key  text not null,                   -- lower(trim(name)), or MBID when known
  artist_name text not null,
  status      text not null check (status in ('liked','known','disliked')),
  mbid        uuid,
  updated_at  timestamptz not null default now(),
  primary key (user_id, artist_key)
);

-- Append-only log of every verdict and onboarding entry (the taste record).
create table feedback_events (
  id          bigint generated always as identity primary key,
  user_id     text not null references users(id) on delete cascade,
  artist_name text not null,
  artist_key  text not null,
  verdict     text not null check (verdict in ('love','known','dislike','onboarding_love')),
  pick_id     text,
  source      text not null default 'api',     -- 'api' | 'telegram'
  created_at  timestamptz not null default now()
);
create index on feedback_events (user_id, created_at desc);

create table slates (
  id          bigint generated always as identity primary key,
  user_id     text not null references users(id) on delete cascade,
  mix         text not null,
  created_at  timestamptz not null default now()
);
create index on slates (user_id, created_at desc);

-- Every pick ever shown: exclusion list + metrics.
create table served_picks (
  slate_id    bigint not null references slates(id) on delete cascade,
  user_id     text not null references users(id) on delete cascade,
  position    smallint not null,
  pick_id     text not null,
  artist_key  text not null,
  artist_name text not null,
  pick        jsonb not null,
  source      text not null default 'api',
  served_at   timestamptz not null default now(),
  primary key (slate_id, position)
);
create index on served_picks (user_id, artist_key);

create table saved_picks (
  user_id   text not null references users(id) on delete cascade,
  pick_id   text not null,
  pick      jsonb not null,
  saved_at  timestamptz not null default now(),
  primary key (user_id, pick_id)
);
```

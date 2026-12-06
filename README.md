# Music Discovery App

A music discovery engine that finds artists you'll love based on your taste, powered by real data from Bandcamp and Discogs — not algorithmic slop.

Live on Telegram: [@the_glowing_bot](https://t.me/the_glowing_bot)

## How It Works

1. **Conversation or playlist import** — Tell the bot what you're into, or paste an Apple Music or Bandcamp collection link
2. **Data-driven search** — Searches Bandcamp (tag-based discovery, purchase signals) and Discogs (genre/style search, label roster traversal), validated against Scaruffi's 8,000+ artist rating index
3. **Personalized recommendations** — LLM evaluates candidates against your taste profile and writes recommendations with direct Bandcamp + Apple Music links
4. **Compounding profile** — Your taste profile persists and grows. Previously recommended artists are automatically filtered out so you always get fresh results

## Architecture

```
Telegram Bot / Web UI
  └── DiscoverySession
        ├── LLM (DeepSeek via OpenAI-compatible API)
        │   └── Conversation + tool use + recommendation writing
        └── Discovery Engine
              ├── Bandcamp scraper (tag search, artist pages)
              ├── Discogs API (style search, label roster traversal)
              └── Scaruffi index (8,147 artists, album rating validation)
```

**LLM provider is swappable** via env vars — supports DeepSeek, OpenAI, Groq (Llama). The conversation engine uses the OpenAI-compatible API format.

## Stack

- **Backend:** Python, FastAPI, OpenAI SDK (for DeepSeek), httpx, selectolax
- **Discovery:** Bandcamp scraper, Discogs API (`python3-discogs-client`), Scaruffi scraper
- **Frontend:** Telegram Bot (`python-telegram-bot`), React web app (secondary)
- **Hosting:** Railway ($5/mo), persistent volume for user profiles
- **LLM:** DeepSeek Chat (~$0.008/session)

## Running Locally

```bash
# Install
pip install -e .
pip install python-telegram-bot openai

# Set env vars
export TELEGRAM_BOT_TOKEN="..."
export DEEPSEEK_API_KEY="..."

# Run Telegram bot
python telegram_bot.py

# Or run web app
python run.py  # backend on :8000
cd web && npm run dev  # frontend on :5173
```

### LLM Provider Options

```bash
# DeepSeek (default, cheapest)
export LLM_PROVIDER=deepseek
export DEEPSEEK_API_KEY=...

# OpenAI
export LLM_PROVIDER=openai
export OPENAI_API_KEY=...

# Groq (Llama 3.3 70B)
export LLM_PROVIDER=groq
export GROQ_API_KEY=...
```

## Project Structure

```
telegram_bot.py         Telegram bot interface
run.py                  Web app dev launcher

src/agents/             LLM conversation engine + orchestration
  conversation.py       OpenAI-compatible chat completions with tool use loop
  orchestrator.py       DiscoverySession — ties LLM + discovery engine together
  prompts.py            System prompt
  definitions.py        Subagent definitions (legacy, not currently used)

src/discovery/          Data-driven discovery engine
  bandcamp.py           Bandcamp scraper (tags, search, artist pages)
  discogs.py            Discogs API wrapper (style search, label rosters)
  scaruffi.py           Scaruffi artist index + album ratings
  engine.py             Unified discovery pipeline
  models.py             Data models
  playlist_import.py    Apple Music + Bandcamp collection import

src/tools/              LLM tool definitions and handlers
  registry.py           Tool schemas + handler mapping
  taste_profile.py      Profile CRUD tools
  deduplication.py      Fuzzy artist deduplication
  recommendations.py    Markdown recommendation saving

src/models/             Pydantic data models
src/storage/            File-based profile persistence

server/                 FastAPI web app (secondary interface)
web/                    React frontend (secondary interface)
```

## Features

- **Telegram bot** with conversational taste profiling
- **Playlist import** — paste Apple Music or Bandcamp collection URLs
- **Bandcamp-first** — every recommendation includes a Bandcamp link
- **Apple Music links** on every recommendation
- **No repeat recommendations** — previously recommended artists auto-filtered
- **Persistent taste profiles** — compound over time across sessions
- **Scaruffi validation** — candidates cross-referenced against 8,147 critically acclaimed artists
- **Feedback system** — `/feedback` command forwards to a Telegram group
- **Chill personality** — warm, knowledgeable, not corporate

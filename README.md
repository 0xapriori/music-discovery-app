# Music Discovery App

Web app for AI-powered music discovery. A React chat UI backed by a FastAPI server wrapping the [music-discovery-agent](https://github.com/0xapriori/music-discovery-agent) multi-agent orchestration system.

## Architecture

```
Browser (React SPA)
  ├── WebSocket /ws/chat ──→ FastAPI server
  │   (bidirectional streaming)     │
  │                                 └── DiscoverySession (Claude Agent SDK)
  └── REST GET /api/* ─────→ FastAPI server
      (profiles, recommendations)   └── FileStorage
```

- **Frontend:** React 18 + TypeScript + Vite + Tailwind CSS
- **Backend:** FastAPI gateway with WebSocket chat streaming and REST endpoints
- **Agent:** Claude Agent SDK multi-agent orchestration (taste profiling → web discovery → scoring → recommendations)

## Getting Started

### Prerequisites

- Python 3.10+
- Node.js 18+
- [Claude Agent SDK](https://docs.anthropic.com/en/docs/agents/claude-agent-sdk) installed and authenticated

### Install

```bash
# Python dependencies
pip install -e ".[web]"

# Frontend dependencies
cd web && npm install
```

### Run

```bash
# Backend (terminal 1)
uvicorn server.main:app --reload --host 0.0.0.0 --port 8000

# Frontend (terminal 2)
cd web && npm run dev
```

Open http://localhost:5173 — the Vite dev server proxies `/api` and `/ws` to the backend on port 8000.

## Project Structure

```
server/             FastAPI gateway
  main.py           App setup, CORS, WebSocket endpoint
  protocol.py       Pydantic models for WebSocket message types
  routes.py         REST endpoints (health, profiles, recommendations)
  websocket.py      WebSocket handler wrapping DiscoverySession

web/src/            React frontend
  components/
    chat/           ChatView, MessageBubble, InputBar, ThinkingIndicator, RecommendationCard
    results/        ResultsView, ResultCard
    profile/        ProfileView, DimensionBar
    landing/        LandingView
    commands/       CommandPalette
    layout/         AppShell, Header
  hooks/            useWebSocket, useChat
  types/            TypeScript type definitions

src/                Agent core (from music-discovery-agent)
```

## Features

- Streaming chat with markdown rendering
- Discovery phase progress indicator
- Inline recommendation cards with Spotify/YouTube/Bandcamp search links
- Taste profile viewer with dimension bars
- Command palette (`/new`, `/save`, `/profile`, `/add`, `/help`)
- Dark mode (follows system preference)
- Mobile-friendly with safe area insets

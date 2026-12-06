# Stage 1: build the web client (web/ -> web/dist)
FROM node:20-slim AS web
WORKDIR /web
COPY web/package.json web/package-lock.json ./
RUN npm ci
COPY web/ ./
RUN npm run build

# Stage 2: the Python app (Telegram bot; plus the HTTP API when RUN_API=1)
FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir . "python-telegram-bot[job-queue]==22.7" "fastapi==0.135.1" "uvicorn==0.41.0" "starlette==0.52.1"

COPY src/ src/
COPY server/ server/
COPY telegram_bot.py start.py ./
COPY --from=web /web/dist web/dist

# RUN_API unset: start.py execs `python telegram_bot.py` (same as the old CMD).
# RUN_API=1: bot + uvicorn server.main:app on $PORT (default 8080).
CMD ["python", "start.py"]

FROM python:3.12-slim

WORKDIR /app

COPY pyproject.toml ./
RUN pip install --no-cache-dir . "python-telegram-bot[job-queue]==22.7"

COPY src/ src/
COPY server/ server/
COPY telegram_bot.py ./

CMD ["python", "telegram_bot.py"]

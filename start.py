"""Container entrypoint: the Telegram bot, plus the HTTP API when RUN_API=1.

- RUN_API unset (or anything but "1"): this process is replaced by
  `python telegram_bot.py` (os.exec), exactly what the old
  CMD ["python", "telegram_bot.py"] ran.
- RUN_API=1: runs the bot and `uvicorn server.main:app --host 0.0.0.0
  --port $PORT` (default 8080) as two child processes. SIGTERM / SIGINT are
  forwarded to both. If either child exits on its own, the other is stopped
  and this process exits non-zero so the platform restarts the container.
"""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time

BOT_CMD: list[str] = [sys.executable, "telegram_bot.py"]
API_MODULE = "server.main:app"
STOP_GRACE_SECONDS = 20.0
POLL_SECONDS = 0.5


def api_command() -> list[str]:
    port = os.environ.get("PORT", "").strip() or "8080"
    return [sys.executable, "-m", "uvicorn", API_MODULE, "--host", "0.0.0.0", "--port", port]


def _log(msg: str) -> None:
    print(f"[start] {msg}", file=sys.stderr, flush=True)


def _stop_all(procs: dict[str, subprocess.Popen], sig: int = signal.SIGTERM) -> None:
    for p in procs.values():
        if p.poll() is None:
            try:
                p.send_signal(sig)
            except ProcessLookupError:
                pass
    deadline = time.monotonic() + STOP_GRACE_SECONDS
    for name, p in procs.items():
        remaining = max(0.0, deadline - time.monotonic())
        try:
            p.wait(timeout=remaining)
        except subprocess.TimeoutExpired:
            _log(f"{name} did not stop in {STOP_GRACE_SECONDS:.0f}s; killing it")
            p.kill()
            p.wait()


def supervise(commands: dict[str, list[str]]) -> int:
    procs: dict[str, subprocess.Popen] = {}
    stop_signal: list[int] = []

    def on_signal(signum, _frame) -> None:
        if not stop_signal:
            stop_signal.append(signum)
            _log(f"received signal {signum}; forwarding to children")
            for p in procs.values():
                if p.poll() is None:
                    try:
                        p.send_signal(signum)
                    except ProcessLookupError:
                        pass

    signal.signal(signal.SIGTERM, on_signal)
    signal.signal(signal.SIGINT, on_signal)

    for name, cmd in commands.items():
        procs[name] = subprocess.Popen(cmd)
        _log(f"started {name} (pid {procs[name].pid})")

    while True:
        if stop_signal:
            _stop_all(procs, stop_signal[0])
            _log("stopped")
            return 0
        for name, p in procs.items():
            rc = p.poll()
            if rc is not None:
                _log(f"{name} exited with code {rc}; stopping the rest")
                _stop_all({n: q for n, q in procs.items() if q is not p})
                return rc if rc not in (0, None) else 1
        time.sleep(POLL_SECONDS)


def main() -> int:
    if os.environ.get("RUN_API", "").strip() != "1":
        os.execv(BOT_CMD[0], BOT_CMD)  # never returns
    return supervise({"bot": BOT_CMD, "api": api_command()})


if __name__ == "__main__":
    sys.exit(main())

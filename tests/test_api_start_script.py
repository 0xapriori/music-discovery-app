"""start.py (container entrypoint) with stand-in commands. No Docker, no bot, no server."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import time
from pathlib import Path

REPO = Path(__file__).resolve().parent.parent
PY = sys.executable


def _launcher(bot: str, api: str) -> list[str]:
    """Run start.main() with BOT_CMD / api_command replaced by tiny Python programs."""
    code = (
        "import sys, start\n"
        f"start.BOT_CMD = [sys.executable, '-c', {bot!r}]\n"
        f"start.api_command = lambda: [sys.executable, '-c', {api!r}]\n"
        "start.STOP_GRACE_SECONDS = 3\n"
        "start.POLL_SECONDS = 0.05\n"
        "sys.exit(start.main())\n"
    )
    return [PY, "-c", code]


def _env(**kw):
    env = {k: v for k, v in os.environ.items() if k != "RUN_API"}
    env.update(kw)
    return env


SLEEPER = (
    "import signal, sys, time, os\n"
    "name = {name!r}\n"
    "def bye(s, f):\n"
    "    print(name + ' got SIGTERM', flush=True); sys.exit(0)\n"
    "signal.signal(signal.SIGTERM, bye)\n"
    "print(name + ' up', flush=True)\n"
    "time.sleep(30)\n"
)


def test_bot_only_mode_execs_bot_in_same_process():
    bot = "import os; print('BOT', os.getpid())"
    p = subprocess.run(_launcher(bot, "raise SystemExit('api must not start')"), cwd=REPO,
                       env=_env(), capture_output=True, text=True, timeout=20)
    assert p.returncode == 0
    assert p.stdout.startswith("BOT ")
    assert "api" not in p.stderr


def test_bot_only_mode_pid_is_preserved():
    bot = "import os; print(os.getpid())"
    proc = subprocess.Popen(_launcher(bot, ""), cwd=REPO, env=_env(RUN_API="0"),
                            stdout=subprocess.PIPE, text=True)
    out, _ = proc.communicate(timeout=20)
    assert int(out.strip()) == proc.pid  # exec, not a child: identical to CMD python telegram_bot.py


def test_both_mode_exits_nonzero_when_a_child_dies():
    api_dies = "import time; time.sleep(0.5); raise SystemExit(3)"
    t0 = time.monotonic()
    p = subprocess.run(_launcher(SLEEPER.format(name="bot"), api_dies), cwd=REPO,
                       env=_env(RUN_API="1"), capture_output=True, text=True, timeout=30)
    assert p.returncode == 3
    assert "bot up" in p.stdout and "bot got SIGTERM" in p.stdout  # the survivor was stopped
    assert "api exited with code 3" in p.stderr
    assert time.monotonic() - t0 < 10


def test_both_mode_clean_child_exit_is_still_nonzero():
    p = subprocess.run(_launcher("pass", SLEEPER.format(name="api")), cwd=REPO,
                       env=_env(RUN_API="1"), capture_output=True, text=True, timeout=30)
    assert p.returncode == 1
    assert "api got SIGTERM" in p.stdout


def test_both_mode_forwards_sigterm_to_both():
    proc = subprocess.Popen(_launcher(SLEEPER.format(name="bot"), SLEEPER.format(name="api")), cwd=REPO,
                            env=_env(RUN_API="1"), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    # wait until both children are up
    lines = []
    deadline = time.monotonic() + 15
    while len([l for l in lines if l.endswith(" up")]) < 2 and time.monotonic() < deadline:
        lines.append(proc.stdout.readline().strip())
    proc.send_signal(signal.SIGTERM)
    out, err = proc.communicate(timeout=20)
    out = "\n".join(lines) + "\n" + out
    assert proc.returncode == 0
    assert "bot got SIGTERM" in out and "api got SIGTERM" in out
    assert "forwarding" in err


def test_api_command_uses_port_env(monkeypatch):
    sys.path.insert(0, str(REPO))
    import start

    monkeypatch.delenv("PORT", raising=False)
    assert start.api_command()[-4:] == ["--host", "0.0.0.0", "--port", "8080"]
    monkeypatch.setenv("PORT", "9999")
    assert start.api_command()[2:5] == ["uvicorn", "server.main:app", "--host"]
    assert start.api_command()[-1] == "9999"

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent
# MUSIC_DISCOVERY_DATA_DIR moves all runtime data (profiles, recommendation
# history, API stores, caches) somewhere else, e.g. for a local test run.
# Unset (the production default): <project>/data, as before.
DATA_DIR = Path(os.environ["MUSIC_DISCOVERY_DATA_DIR"]).expanduser() if os.environ.get(
    "MUSIC_DISCOVERY_DATA_DIR"
) else PROJECT_ROOT / "data"
PROFILES_DIR = DATA_DIR / "profiles"
RECOMMENDATIONS_DIR = DATA_DIR / "recommendations"
CACHE_DIR = DATA_DIR / "cache"

# Ensure dirs exist
PROFILES_DIR.mkdir(parents=True, exist_ok=True)
RECOMMENDATIONS_DIR.mkdir(parents=True, exist_ok=True)
CACHE_DIR.mkdir(parents=True, exist_ok=True)

# API — key is passed per-session (BYOK). No global key needed.

# Budget
MAX_BUDGET_USD = float(os.getenv("MAX_BUDGET_USD", "2.0"))

from __future__ import annotations

import os
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()

# Paths
PROJECT_ROOT = Path(__file__).resolve().parent.parent
DATA_DIR = PROJECT_ROOT / "data"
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

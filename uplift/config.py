"""Central constants. Secrets are loaded from .env by python-dotenv, never hard-coded."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

RAW_DIR = ROOT / "data" / "raw"
CACHE_DIR = ROOT / "data" / "cache"
LOG_DIR = ROOT / "logs"
PROMPTS_DIR = ROOT / "prompts"

# ---- Data -------------------------------------------------------------------
SEED = 42
N_CUSTOMERS = 5_000
N_DAYS = 14

# ---- Statistics (decisions) -------------------------------------------------
ALPHA = 0.02          # two-sided; WINNER needs 98% significance
POWER = 0.80
DEAD_END_CP = 0.10    # conditional power floor
MIN_DAYS_BEFORE_DEAD_END = 4
BASELINE_DAYS = (1, 7)
RECENT_DAYS = 3
JOURNEY_MIN_UPLIFT = 0.20  # default MDE when sizing a journey test on a new segment

FEEDBACK_LABELS = ["delivery_delay", "price", "product_quality", "app_evening_shopping", "other"]

# ---- Models -----------------------------------------------------------------
# Exact Nebius IDs are confirmed with GET /models in step 4.
DEEPSEEK_MODEL = os.getenv("UPLIFT_DEEPSEEK_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash")
KIMI_MODEL = os.getenv("UPLIFT_KIMI_MODEL", "moonshotai/Kimi-K3.1-Pro")
HAIKU_MODEL = "claude-haiku-5-5"        # eval baseline only
JUDGE_MODEL = os.getenv("UPLIFT_JUDGE_MODEL", "")  # set after listing OpenAI models

# Prices in USD per 1M tokens: (input, output, verified)
# UNVERIFIED placeholders until the real builder-pack prices are provided.
PRICES = {
    DEEPSEEK_MODEL: (0.10, 0.40, False),  # UNVERIFIED placeholder
    KIMI_MODEL: (1.00, 3.00, False),      # UNVERIFIED placeholder
    HAIKU_MODEL: (1.00, 5.00, False),     # UNVERIFIED until checked against Anthropic pricing
}


def env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing environment variable {name} (expected in .env)")
    return value

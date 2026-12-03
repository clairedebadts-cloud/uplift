"""Central constants. Secrets are loaded from .env by python-dotenv, never hard-coded."""
import os
from pathlib import Path

from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env")

RAW_DIR = ROOT / "data" / "raw"
CACHE_DIR = ROOT / "data" / "cache"
WORK_DIR = ROOT / "data" / "work"     # temporary working copy, deleted after each run
CLEAN_DIR = ROOT / "data" / "clean"   # clean, minimised output
LOG_DIR = ROOT / "logs"
PROMPTS_DIR = ROOT / "prompts"

# ---- Tenancy ----------------------------------------------------------------
# The read-only Demo workspace (fixed id, created in migration 20261203100000_multitenant.sql).
# The local publish.py run writes the synthetic data here.
DEMO_WORKSPACE_ID = "00000000-0000-4000-8000-00000000de00"

# ---- Klaviyo (read-only) --------------------------------------------------------
# Every endpoint, parameter and field below was checked on developers.klaviyo.com/en/reference
# for this revision on 2026-12-03. Change the revision only after re-checking all of them.
KLAVIYO_REVISION = "2026-10-15"
KLAVIYO_BASE = "https://a.klaviyo.com/api"
# Sparse fieldsets: the ONLY fields Uplift ever requests (tests fail on anything else).
# Profiles: custom properties (account_type segment) and location.country (market). Email, name,
# city and the rest of location are not requested: the analysis never uses them. Events: time and
# properties; the profile id comes from the event's relationships. Metrics: name and integration.
KLAVIYO_FIELDS = {
    "profile": ("properties", "location.country"),
    "event": ("datetime", "event_properties"),
    "metric": ("name", "integration"),
}
# Keys kept from the payloads above; everything else is dropped in memory while parsing.
KLAVIYO_PROFILE_PROPERTIES = ("account_type", "business_account_id")
KLAVIYO_EVENT_PROPERTIES = ("$message", "$variation", "$value", "Campaign Name")
KLAVIYO_METRICS = {"received": "Received Email", "opened": "Opened Email",
                   "clicked": "Clicked Email", "ordered": "Placed Order"}
KLAVIYO_PAGE_SIZE = {"profile": 100, "event": 1000}     # documented maxima
KLAVIYO_TIMEOUT_S = 30
# Per-workspace defaults (workspaces.timezone, workspaces.attribution_days)
DEFAULT_TIMEZONE = "Europe/Berlin"
DEFAULT_ATTRIBUTION_DAYS = 3   # an order counts for an email received up to 3 calendar days before
MAX_ATTRIBUTION_DAYS = 30
KLAVIYO_MAX_TRIES = 6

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
JOURNEY_MIN_UPLIFT = 0.30  # planned relative uplift when sizing a journey test on a new segment

# Planned A/B tests (pre-registered baseline and minimum detectable relative uplift)
TESTS = {
    "test_1": {"name": "New email template", "variant_col": "test_1_variant", "channel": "email",
               "description": "Email customers get the current template (A) or the new template (B). "
                              "Metric: conversion (purchase) per email sent. Opens are tracked but never decide.",
               "baseline_rate": 0.04, "min_uplift": 0.25},
    "test_2": {"name": "Push send time", "variant_col": "test_2_variant", "channel": "push",
               "description": "Push customers get the push at the usual time (A) or at a new send time (B). "
                              "Metric: conversion (purchase) per push sent. Opens are tracked but never decide.",
               "baseline_rate": 0.05, "min_uplift": 0.20},
}

# Guardrails (scope): Uplift does test feasibility, test verdicts and segment alerts, nothing else.
SCOPE = ["test_feasibility", "test_verdict", "segment_alert"]
ALLOWED_METRICS = ["conversion", "revenue_per_user", "repeat_purchase"]
MAX_OPEN_ALERTS = 3

FEEDBACK_LABELS = ["delivery_delay", "price", "product_quality", "app_evening_shopping", "other"]

# ---- Models -----------------------------------------------------------------
# Exact IDs confirmed with GET /models on 2026-12-02.
DEEPSEEK_MODEL = os.getenv("UPLIFT_DEEPSEEK_MODEL", "deepseek-ai/DeepSeek-V4.1-Flash-1017")
KIMI_MODEL = os.getenv("UPLIFT_KIMI_MODEL", "moonshotai/Kimi-K3.1-Pro")
NANO_MODEL = "nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B"   # cost candidate for classification
# Product classifier: Nemotron Nano matched V4.1 Flash on heldout_v1 (1.00 all languages) at
# about 3.4x lower cost (price unverified). V4.1 Flash is the fallback when Nano's output fails validation.
CLASSIFIER_MODEL = NANO_MODEL
CLASSIFIER_FALLBACK = DEEPSEEK_MODEL
HAIKU_MODEL = "claude-haiku-5-5"        # eval baseline only
JUDGE_MODEL = os.getenv("UPLIFT_JUDGE_MODEL", "gpt-5.4-mini")  # newest explicitly small GPT in the OpenAI model list, 2026-12-02

# Prices in USD per 1M tokens: (input, output, verified)
# Nebius prices verified on the Nebius model pages on 2026-12-02 (provided by the team).
# The V4.1 Flash price applies to the served ID deepseek-ai/DeepSeek-V4.1-Flash-1017.
# Kimi cached input (0.20) is not tracked separately: all input is costed at the full 2.00 (conservative).
PRICES = {
    NANO_MODEL: (0.06, 0.24, False),      # input 0.06 confirmed on Nebius's Nemotron page; output 0.24 from
                                          # third-party listings of Nebius pricing, so overall not verified
    DEEPSEEK_MODEL: (0.30, 1.20, True),
    KIMI_MODEL: (2.00, 10.00, True),
    JUDGE_MODEL: (0.0, 0.0, False),       # UNVERIFIED: judge price not provided; cost reported as unknown
    HAIKU_MODEL: (0.10, 0.50, False),     # UNVERIFIED: from the Claude API model table in Claude Code's
                                          # built-in reference (cached 2026-11-03), prompts <= 100K tokens;
                                          # not checked on Anthropic's live pricing page
}


def env(name: str) -> str:
    value = os.getenv(name)
    if not value:
        raise RuntimeError(f"Missing environment variable {name} (expected in .env)")
    return value

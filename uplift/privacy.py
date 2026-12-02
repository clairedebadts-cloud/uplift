"""Privacy layer (rules only, no AI) and the privacy gate in front of every model call.

clean(raw) -> (clean_df, report)
  - drops card_id at ingestion
  - replaces email and full_name with salted HMAC-SHA256 tokens (PSEUDO_SALT)
  - replaces customer_id with a salted token as well (pseudonymised data is still personal data)
  - reduces street_address to city (street_address dropped, city kept)
  - scrubs emails, phone numbers and card numbers from feedback_text
  - returns a report of counts removed per field

minimise(clean_df) -> only the columns the analysis needs (data minimisation)

privacy_gate(payload, purpose) -> raises PrivacyBlocked if any email, phone number, card number,
  customer token or customer ID is found anywhere in the payload. Blocks are logged with the
  pattern type only, never the content.
"""
from __future__ import annotations

import hashlib
import hmac
import json
import re
import time
from typing import Any

import pandas as pd

from uplift import config

EMAIL_RE = re.compile(r"[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}")
# International (+CC ...) or national (leading 0) numbers with at least 7 digits in total.
PHONE_RE = re.compile(
    r"(?<![\w.,])(?:\+\d{1,3}[\s/-]?(?:\(?\d{1,4}\)?[\s/-]?){1,5}\d{2,}"
    r"|0\d{2,4}[\s/-]?\d{3,}(?:[\s/-]?\d{2,})*)(?![\w.,]\d)"
)
CARD_RE = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")
TOKEN_RE = re.compile(r"\btok_[0-9a-f]{8,}\b")
CUSTOMER_ID_RE = re.compile(r"\bCUST-\d{4,}\b")

GATE_PATTERNS = {
    "email": EMAIL_RE,
    "card": CARD_RE,
    "phone": PHONE_RE,
    "customer_token": TOKEN_RE,
    "customer_id": CUSTOMER_ID_RE,
}

ANALYSIS_COLUMNS = [
    "customer_token", "city", "country", "signup_date", "day", "channel", "opens", "clicks",
    "purchases", "revenue", "purchase_hour", "test_1_variant", "test_2_variant", "feedback_text",
    "feedback_label",  # ground truth: used by the eval only, never sent to a model
]


class PrivacyBlocked(Exception):
    """Raised when a model input contains personal data. The call must not be made."""


# ---- pseudonymisation and scrubbing ------------------------------------------

def _salt() -> bytes:
    return config.env("PSEUDO_SALT").encode()


def pseudonymise(value: str, salt: bytes | None = None) -> str:
    salt = salt if salt is not None else _salt()
    digest = hmac.new(salt, str(value).encode(), hashlib.sha256).hexdigest()
    return f"tok_{digest[:16]}"


def scrub_text(text: str) -> tuple[str, dict[str, int]]:
    """Replace emails, card numbers and phone numbers with placeholders. Order matters:
    emails first (they contain digits), then cards (long digit runs), then phones."""
    counts = {}
    for name, pattern, placeholder in [("email", EMAIL_RE, "[EMAIL]"),
                                       ("card", CARD_RE, "[CARD]"),
                                       ("phone", PHONE_RE, "[PHONE]")]:
        text, n = pattern.subn(placeholder, text)
        counts[name] = n
    return text, counts


def clean(raw: pd.DataFrame, salt: bytes | None = None) -> tuple[pd.DataFrame, dict[str, int]]:
    salt = salt if salt is not None else _salt()
    df = raw.copy()
    report: dict[str, int] = {}

    # 1. drop card_id at ingestion
    report["card_id"] = int(df["card_id"].notna().sum())
    df = df.drop(columns=["card_id"])

    # 2. pseudonymise direct identifiers
    cache: dict[str, str] = {}

    def tok(v: Any) -> Any:
        if pd.isna(v):
            return v
        if v not in cache:
            cache[v] = pseudonymise(v, salt)
        return cache[v]

    for field, new in [("customer_id", "customer_token"), ("email", "email_token"),
                       ("full_name", "name_token")]:
        report[field] = int(df[field].notna().sum())
        df[new] = df[field].map(tok)
        df = df.drop(columns=[field])

    # 3. reduce address to city
    report["street_address"] = int(df["street_address"].notna().sum())
    df = df.drop(columns=["street_address"])

    # 4. scrub free text
    totals = {"email": 0, "phone": 0, "card": 0}

    def scrub(v: Any) -> Any:
        if not isinstance(v, str):
            return v
        out, counts = scrub_text(v)
        for k, n in counts.items():
            totals[k] += n
        return out

    df["feedback_text"] = df["feedback_text"].map(scrub)
    report["feedback_text.email"] = totals["email"]
    report["feedback_text.phone"] = totals["phone"]
    report["feedback_text.card"] = totals["card"]
    return df, report


def minimise(clean_df: pd.DataFrame) -> pd.DataFrame:
    """Keep only what the analysis needs. email_token and name_token are not needed."""
    return clean_df[ANALYSIS_COLUMNS].copy()


# ---- privacy gate ---------------------------------------------------------------

def _strings(payload: Any):
    if isinstance(payload, str):
        yield payload
    elif isinstance(payload, dict):
        for k, v in payload.items():
            yield str(k)
            yield from _strings(v)
    elif isinstance(payload, (list, tuple)):
        for v in payload:
            yield from _strings(v)
    elif payload is not None:
        yield json.dumps(payload, default=str)


def find_pii(payload: Any) -> dict[str, int]:
    found: dict[str, int] = {}
    for s in _strings(payload):
        for name, pattern in GATE_PATTERNS.items():
            n = len(pattern.findall(s))
            if n:
                found[name] = found.get(name, 0) + n
    return found


def _log_block(purpose: str, found: dict[str, int]) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "event": "privacy_block",
             "purpose": purpose, "found": found}  # types and counts only, never content
    with open(config.LOG_DIR / "privacy_gate.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


def privacy_gate(payload: Any, purpose: str) -> None:
    """Check a model input. Raises PrivacyBlocked (and logs the block) if personal data is found."""
    found = find_pii(payload)
    if found:
        _log_block(purpose, found)
        raise PrivacyBlocked(f"model call blocked ({purpose}): found {sorted(found)}")

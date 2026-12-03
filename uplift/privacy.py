"""Privacy layer (rules only, no AI) and the privacy gate in front of every model call.

clean(raw) -> (clean_df, report)
  - replaces card_id with a keyed HMAC-SHA256 card token (PSEUDO_SALT); the raw number never leaves
    the local pipeline. Same card -> same token, so shared cards and payment-method changes stay
    detectable. Unkeyed hashes are not allowed: card numbers can be brute-forced.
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

EMAIL_RE = re.compile(
    r"[\w.%+-]+@[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}"                          # unicode-aware
    r"|[\w.%+-]+\s?[\(\[]at[\)\]]\s?[\w-]+(?:\.[\w-]+)*\.[^\W\d_]{2,}",       # anna(at)example.com
    re.I)
# Phone candidates start with +, (0) or 0 and use space / slash / dash / brackets as separators.
# A dot is NOT a separator, so decimals such as 0.0123456 are never read as phone numbers.
_PHONE_CANDIDATE = re.compile(r"(?<![\w.,+])(?:\+|\(0\)\s?|0)[\d\s/()-]{5,}\d")
CARD_RE = re.compile(r"(?<![\d.])(?:\d[ -]?){12,18}\d(?![\d.]\d)")
IBAN_RE = re.compile(r"\b[A-Z]{2}\d{2}(?:\s?[A-Z0-9]{4}){3,7}(?:\s?[A-Z0-9]{1,3})?\b")
TOKEN_RE = re.compile(r"(?<![a-z])tok_[0-9a-f]{8,}", re.I)
CARD_TOKEN_RE = re.compile(r"ctok_[0-9a-f]{8,}", re.I)
BUSINESS_TOKEN_RE = re.compile(r"btok_[0-9a-f]{8,}", re.I)
BUSINESS_ID_RE = re.compile(r"\bBIZ[-_ ]?\d{3,}\b", re.I)
CUSTOMER_ID_RE = re.compile(r"\bCUST[-_ ]?\d{4,}\b", re.I)
# Klaviyo profile ids are 26-character ULIDs (Crockford base32, upper case).
KLAVIYO_PROFILE_ID_RE = re.compile(r"\b[0-9A-HJKMNP-TV-Z]{26}\b")


class _PhonePattern:
    """Regex-like object: candidate match plus 7 to 15 digits in total."""

    @staticmethod
    def _ok(m: re.Match) -> bool:
        return 7 <= sum(c.isdigit() for c in m.group(0)) <= 15

    def findall(self, text: str) -> list[str]:
        return [m.group(0) for m in _PHONE_CANDIDATE.finditer(text) if self._ok(m)]

    def subn(self, repl: str, text: str) -> tuple[str, int]:
        n = 0

        def sub(m: re.Match) -> str:
            nonlocal n
            if self._ok(m):
                n += 1
                return repl
            return m.group(0)
        return _PHONE_CANDIDATE.sub(sub, text), n


PHONE_RE = _PhonePattern()

GATE_PATTERNS = {
    "email": EMAIL_RE,
    "iban": IBAN_RE,
    "card": CARD_RE,
    "phone": PHONE_RE,
    "customer_token": TOKEN_RE,
    "card_token": CARD_TOKEN_RE,
    "business_token": BUSINESS_TOKEN_RE,
    "business_id": BUSINESS_ID_RE,
    "customer_id": CUSTOMER_ID_RE,
    "klaviyo_profile_id": KLAVIYO_PROFILE_ID_RE,
}

ANALYSIS_COLUMNS = [
    "customer_token", "card_token", "account_type", "business_token", "city", "country", "signup_date", "day", "channel", "opens", "clicks",
    "purchases", "revenue", "purchase_hour", "test_1_variant", "test_2_variant", "feedback_text",
    "feedback_label",  # ground truth: used by the eval only, never sent to a model
]


class PrivacyBlocked(Exception):
    """Raised when a model input contains personal data. The call must not be made."""


# ---- pseudonymisation and scrubbing ------------------------------------------

def _salt() -> bytes:
    return config.env("PSEUDO_SALT").encode()


def pseudonymise(value: str, salt: bytes | None = None, prefix: str = "tok_") -> str:
    """Keyed HMAC-SHA256 token. Never a plain hash: without the secret key the token cannot be
    reversed by hashing every possible input (card numbers and emails are guessable)."""
    salt = salt if salt is not None else _salt()
    digest = hmac.new(salt, str(value).encode(), hashlib.sha256).hexdigest()
    return f"{prefix}{digest[:16]}"


def card_token(card_number: str, salt: bytes | None = None) -> str:
    """Same card -> same token, whatever the formatting (spaces, dashes)."""
    digits = re.sub(r"\D", "", str(card_number))
    return pseudonymise(digits, salt, prefix="ctok_")


def mask_card(card_number: str) -> str:
    """Display form for the synthetic preview only: 4970 \u2022\u2022\u2022\u2022 \u2022\u2022\u2022\u2022 0012."""
    digits = re.sub(r"\D", "", str(card_number))
    return f"{digits[:4]} \u2022\u2022\u2022\u2022 \u2022\u2022\u2022\u2022 {digits[-4:]}"


# What happened to each field (privacy_report.action)
ACTIONS = {
    "card_id": "tokenised", "business_account_id": "tokenised", "customer_id": "tokenised", "email": "tokenised", "full_name": "tokenised",
    "street_address": "reduced to city", "feedback_text.email": "scrubbed",
    "feedback_text.phone": "scrubbed", "feedback_text.card": "scrubbed", "feedback_text.iban": "scrubbed",
}


def scrub_text(text: str) -> tuple[str, dict[str, int]]:
    """Replace emails, card numbers and phone numbers with placeholders. Order matters:
    emails first (they contain digits), then cards (long digit runs), then phones."""
    counts = {}
    for name, pattern, placeholder in [("email", EMAIL_RE, "[EMAIL]"),
                                       ("iban", IBAN_RE, "[IBAN]"),
                                       ("card", CARD_RE, "[CARD]"),
                                       ("phone", PHONE_RE, "[PHONE]")]:
        text, n = pattern.subn(placeholder, text)
        counts[name] = n
    return text, counts


def clean(raw: pd.DataFrame, salt: bytes | None = None) -> tuple[pd.DataFrame, dict[str, int]]:
    salt = salt if salt is not None else _salt()
    df = raw.copy()
    report: dict[str, int] = {}

    # 1. card_id -> keyed card token at ingestion; the raw number is dropped
    report["card_id"] = int(df["card_id"].notna().sum())
    card_cache: dict[str, str] = {}

    def ctok(v: Any) -> Any:
        if pd.isna(v):
            return v
        if v not in card_cache:
            card_cache[v] = card_token(v, salt)
        return card_cache[v]

    df["card_token"] = df["card_id"].map(ctok)
    df = df.drop(columns=["card_id"])

    # 1b. business_account_id -> keyed token with the same HMAC; account_type stays readable
    if "business_account_id" in df.columns:
        report["business_account_id"] = int(df["business_account_id"].notna().sum())
        biz_cache: dict[str, str] = {}

        def btok(v: Any) -> Any:
            if v is None or (isinstance(v, float) and pd.isna(v)):
                return None
            if v not in biz_cache:
                biz_cache[v] = pseudonymise(v, salt, prefix="btok_")
            return biz_cache[v]

        df["business_token"] = df["business_account_id"].map(btok)
        df = df.drop(columns=["business_account_id"])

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
    totals = {"email": 0, "phone": 0, "card": 0, "iban": 0}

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
    report["feedback_text.iban"] = totals["iban"]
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

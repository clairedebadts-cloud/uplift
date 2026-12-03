"""ONE-OFF: seed YOUR OWN Klaviyo TEST account with Uplift's synthetic customers and events.

    .venv/bin/python scripts/seed_klaviyo.py --i-confirm-test-account [--customers 300] [--dry-run]

This is the only Uplift code that writes to Klaviyo. It is never part of the product and is
never run by Claude Code. It:
- uses KLAVIYO_API_KEY_SEED from your local .env (python-dotenv); the key needs events:write,
  profiles:write and accounts:read. Use a separate key from the read-only key you connect to Uplift.
- refuses to run without --i-confirm-test-account
- checks GET /api/accounts first and refuses unless the account is flagged test_account,
  unless you also pass --allow-unflagged-account
- imports each synthetic profile first with POST /api/profile-import (email, location.country,
  properties; documented to accept location.country; revision 2026-10-15)
- creates events with POST /api/events (revision 2026-10-15, checked on
  developers.klaviyo.com/en/reference/create_event): one request per event, backfill=true so no
  flow is triggered, ~20 requests per second (documented limit 350/s burst, 3500/min steady)
- uses only synthetic people from uplift.generate_data (example.com/.org/.net emails); every
  profile and every event is tagged uplift_synthetic=true
- maps the synthetic days onto the last 14 days (day 14 = today, UTC) so a sync finds them
- prints counts and HTTP status codes only, never keys or personal data

Events: Received Email (email rows, with $message and $variation for the email A/B test),
Opened Email, Clicked Email, Placed Order (value + $value), Submitted Feedback ({"text": ...}).
Whether Klaviyo keeps $message and $variation on API-created events is not documented; run
scripts/probe_klaviyo.py afterwards to see what the read-only key gets back.
"""
from __future__ import annotations

import argparse
import sys
import time
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path

import httpx

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uplift import config  # noqa: E402  (loads .env)
from uplift.generate_data import generate  # noqa: E402

SEED_MESSAGE_ID = "uplift-synthetic-test-1"
CAMPAIGN_NAME = "Uplift synthetic: new email template"
RATE_PER_SECOND = 20


def _customers(n_customers: int):
    df = generate()
    keep = sorted(df["customer_id"].unique())[:n_customers]
    return df[df["customer_id"].isin(keep)]


def build_profiles(n_customers: int) -> list[dict]:
    """One profile-import body per synthetic customer: email, country, tagged properties."""
    first = _customers(n_customers).drop_duplicates("customer_id")
    return [{"data": {"type": "profile", "attributes": {
        "email": r.email,
        "location": {"country": r.country},
        "properties": {"uplift_synthetic": True, "account_type": r.account_type,
                       **({"business_account_id": r.business_account_id}
                          if isinstance(r.business_account_id, str) else {})}}}}
        for r in first.itertuples(index=False)]


def build_events(n_customers: int, today: datetime) -> list[dict]:
    df = _customers(n_customers)
    day1 = today.replace(hour=0, minute=0, second=0, microsecond=0) - timedelta(days=config.N_DAYS - 1)
    events = []

    def at(day: int, hour: int, minute: int = 0) -> str:
        return (day1 + timedelta(days=int(day) - 1, hours=int(hour), minutes=minute)).isoformat()

    for r in df.itertuples(index=False):
        profile = {"email": r.email,
                   "properties": {"uplift_synthetic": True, "account_type": r.account_type,
                                  **({"business_account_id": r.business_account_id}
                                     if isinstance(r.business_account_id, str) else {})}}
        base = {"uplift_synthetic": True}
        if r.channel == "email":
            props = {**base, "$message": SEED_MESSAGE_ID, "Campaign Name": CAMPAIGN_NAME}
            if isinstance(r.test_1_variant, str):
                props["$variation"] = f"variation-{r.test_1_variant}"
            events.append(("Received Email", profile, props, at(r.day, 9), None))
            for k in range(int(r.opens)):
                events.append(("Opened Email", profile, {**base, "$message": SEED_MESSAGE_ID}, at(r.day, 10, k), None))
            for k in range(int(r.clicks)):
                events.append(("Clicked Email", profile, {**base, "$message": SEED_MESSAGE_ID}, at(r.day, 11, k), None))
        if int(r.purchases) > 0:
            value = round(float(r.revenue) / int(r.purchases), 2)
            hour = int(r.purchase_hour) if r.purchase_hour == r.purchase_hour else 12
            for k in range(int(r.purchases)):
                events.append(("Placed Order", profile, {**base, "$value": value}, at(r.day, hour, k), value))
        if isinstance(r.feedback_text, str):
            events.append(("Submitted Feedback", profile, {**base, "text": r.feedback_text}, at(r.day, 8), None))
    return [{"data": {"type": "event", "attributes": {
        "properties": props, "time": t, "backfill": True,
        **({"value": v} if v is not None else {}),
        "metric": {"data": {"type": "metric", "attributes": {"name": metric}}},
        "profile": {"data": {"type": "profile", "attributes": profile}}}}}
        for metric, profile, props, t, v in events]


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--i-confirm-test-account", action="store_true",
                    help="required: you confirm KLAVIYO_API_KEY_SEED belongs to your own Klaviyo test account")
    ap.add_argument("--allow-unflagged-account", action="store_true",
                    help="seed even if Klaviyo does not flag the account as test_account")
    ap.add_argument("--customers", type=int, default=300)
    ap.add_argument("--dry-run", action="store_true", help="build the events and print counts; send nothing")
    args = ap.parse_args()
    if not args.i_confirm_test_account:
        raise SystemExit("Refusing to run: pass --i-confirm-test-account (your own Klaviyo test account only).")

    profiles = build_profiles(args.customers)
    payloads = build_events(args.customers, datetime.now(timezone.utc))
    by_metric = Counter(p["data"]["attributes"]["metric"]["data"]["attributes"]["name"] for p in payloads)
    print(f"{len(profiles)} synthetic profiles, {len(payloads)} synthetic events: {dict(by_metric)}")
    if args.dry_run:
        return

    key = config.env("KLAVIYO_API_KEY_SEED")
    headers = {"Authorization": f"Klaviyo-API-Key {key}", "revision": config.KLAVIYO_REVISION,
               "accept": "application/vnd.api+json", "content-type": "application/vnd.api+json"}
    with httpx.Client(base_url=config.KLAVIYO_BASE, headers=headers, timeout=30) as http:
        acc = http.get("/accounts", params={"fields[account]": "test_account"})
        if acc.status_code != 200:
            raise SystemExit(f"Account check failed (HTTP {acc.status_code}); key needs accounts:read.")
        flagged = bool(((acc.json().get("data") or [{}])[0].get("attributes") or {}).get("test_account"))
        if not flagged and not args.allow_unflagged_account:
            raise SystemExit("Klaviyo does not flag this account as a test account. If it really is your "
                             "own test account, re-run with --allow-unflagged-account.")
        pstat: Counter = Counter()
        for body in profiles:
            for attempt in range(6):
                r = http.post("/profile-import", json=body)
                if r.status_code == 429:
                    time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)) + 0.5)
                    continue
                break
            pstat[r.status_code] += 1
            time.sleep(1 / RATE_PER_SECOND)
        print(f"profiles done, status codes: {dict(pstat)} (201 created, 200 updated)")
        statuses: Counter = Counter()
        for i, body in enumerate(payloads, start=1):
            for attempt in range(6):
                r = http.post("/events", json=body)
                if r.status_code == 429:
                    time.sleep(float(r.headers.get("Retry-After", 2 ** attempt)) + 0.5)
                    continue
                break
            statuses[r.status_code] += 1
            time.sleep(1 / RATE_PER_SECOND)
            if i % 500 == 0:
                print(f"{i}/{len(payloads)} sent, status codes so far: {dict(statuses)}")
    print(f"done, status codes: {dict(statuses)} (202 = accepted for processing)")


if __name__ == "__main__":
    main()

"""READ-ONLY probe: what does Klaviyo actually return for the fields Uplift relies on?

    .venv/bin/python scripts/probe_klaviyo.py

Uses KLAVIYO_API_KEY_READONLY from your local .env (the same read-only key you connect to
Uplift). It goes through Uplift's own client, so only allowlisted fields are requested and only
GET requests are made. It prints metric names, property KEY names and counts, never values,
emails or ids, so the output is safe to paste back into the chat.

It answers the open questions from the plan:
- are $message and $variation present on Received Email events?
- how many variations per message (an A/B test needs exactly 2)?
- does the metric_id filter work for these metrics?
- which custom profile property keys exist (is account_type there)?
- how many profiles have location.country (the market)?
"""
from __future__ import annotations

import sys
from collections import Counter, defaultdict
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from uplift import config  # noqa: E402
from uplift.sources import klaviyo as kl  # noqa: E402


def main() -> None:
    client = kl.KlaviyoClient(config.env("KLAVIYO_API_KEY_READONLY"))
    try:
        metrics = list(client.paginate("/metrics", {"fields[metric]": "name,integration"}))
        print("Metrics (name | integration):")
        for m in metrics:
            a = m.get("attributes") or {}
            print(f"  {a.get('name')} | {(a.get('integration') or {}).get('name')}")

        ids, notes = kl.resolve_metrics(client, {**config.KLAVIYO_METRICS, "feedback": "Submitted Feedback"})
        for n in notes:
            print("note:", n)
        start, end = kl.window(datetime.now(timezone.utc))
        for key, mids in ids.items():
            keys, n = Counter(), 0
            try:
                events = []
                for mid in mids:
                    events += list(client.paginate("/events", {
                        "fields[event]": "datetime,event_properties", "page[size]": 1000,
                        "filter": f'and(equals(metric_id,"{mid}"),greater-or-equal(datetime,{kl._ts(start)}))'}))
                filt = "metric_id filter OK"
            except kl.PullFailed as exc:
                events, filt = [], f"metric_id filter failed ({exc})"
            for e in events:
                n += 1
                keys.update(((e.get("attributes") or {}).get("event_properties") or {}).keys())
            print(f"\n{config.KLAVIYO_METRICS.get(key, key)}: {n} events in the window, {filt}")
            print("  property keys (count):", dict(keys.most_common(25)))
            if key == "received" and events:
                per_msg = defaultdict(set)
                for e in events:
                    p = (e.get("attributes") or {}).get("event_properties") or {}
                    if "$message" in p:
                        per_msg[str(p["$message"])].add(str(p.get("$variation")))
                print(f"  messages: {len(per_msg)}; variations per message: "
                      f"{sorted(len(v) for v in per_msg.values())[:20]}")

        prof_keys, n, with_country = Counter(), 0, 0
        for p in client.paginate("/profiles", {"fields[profile]": "properties,location.country",
                                               "page[size]": 100}):
            n += 1
            attrs = p.get("attributes") or {}
            prof_keys.update((attrs.get("properties") or {}).keys())
            with_country += bool((attrs.get("location") or {}).get("country"))
            if n >= 500:
                break
        print(f"\nProfiles sampled: {n}; with location.country: {with_country}; "
              f"custom property keys (count): {dict(prof_keys.most_common(25))}")
        print(f"\nRequests made: {client.requests}; fields requested: {sorted(client.fields_pulled)}")
    finally:
        client.close()


if __name__ == "__main__":
    main()

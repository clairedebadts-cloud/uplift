"""Klaviyo source adapter: READ-ONLY pull of one workspace's account into the canonical export.

Checked against developers.klaviyo.com/en/reference, revision config.KLAVIYO_REVISION (2026-10-15):
- Auth header `Authorization: Klaviyo-API-Key <key>`, header `revision`, base https://a.klaviyo.com/api
- GET /metrics   fields[metric]=name,integration                (metrics:read)
- GET /events    fields[event]=datetime,event_properties, filter equals(metric_id,..) and datetime
                 greater-or-equal / less-than, page[size] max 1000, sort datetime   (events:read)
                 The profile id comes from relationships.profile.data.id (no include=profile).
- GET /profiles  fields[profile]=properties,location.country, filter any(id,[...]), page[size]
                 max 100 (profiles:read)
- Cursor pagination: follow links.next. Uplift reads only page[cursor] from it and rebuilds the
  query itself, so a next link can never widen the fieldset.
- 429: honour Retry-After (seconds), exponential backoff with jitter. 5xx/timeouts: backoff.

Only GET requests are made. Any failure raises PullFailed and the run publishes nothing.

Data minimisation at the source: only the fieldsets in config.KLAVIYO_FIELDS are requested, and
only the keys in config.KLAVIYO_PROFILE_PROPERTIES / KLAVIYO_EVENT_PROPERTIES (plus the configured
feedback text key) are kept; everything else is dropped in memory while parsing each page.
Email, name, city and the rest of location are not requested: the analysis never uses them.
Country is kept for per-market analysis.

Not verified on a live account yet (see README): that `$variation` / `$message` are present on
Received Email events. If they are missing or inconsistent, no A/B test is built for that message
and the reason is returned in `notes`. Nothing is invented.
"""
from __future__ import annotations

import random
import time
from collections import defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from urllib.parse import parse_qs, urlparse
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

import httpx
import pandas as pd

from uplift import config
from uplift.pipeline import RAW_COLUMNS

TEST_SLOTS = ["test_1_variant", "test_2_variant"]   # the canonical export has two test slots
PRIMARY_FIELDSET = {"/profiles": "profile", "/events": "event", "/metrics": "metric"}


class PullFailed(RuntimeError):
    """The pull did not complete. The message holds a category and HTTP status only, never data."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


class FieldNotAllowed(PullFailed):
    """A request would have asked Klaviyo for a field outside the allowlist."""


def check_request(path: str, params: dict) -> None:
    """Every request must carry its primary sparse fieldset and only allowlisted fields."""
    if path not in PRIMARY_FIELDSET:
        raise FieldNotAllowed(f"endpoint not allowed: {path}")
    primary = f"fields[{PRIMARY_FIELDSET[path]}]"
    if primary not in params:
        raise FieldNotAllowed(f"missing sparse fieldset {primary}")
    for k, v in params.items():
        if k.startswith("fields["):
            resource = k[len("fields["):-1]
            asked = set(str(v).split(","))
            allowed = set(config.KLAVIYO_FIELDS.get(resource, ()))
            if not asked <= allowed:
                raise FieldNotAllowed(f"field not allowed for {resource}")
        elif k.startswith(("include", "additional-fields")):
            raise FieldNotAllowed(f"parameter not allowed: {k}")


class KlaviyoClient:
    def __init__(self, api_key: str, transport: httpx.BaseTransport | None = None,
                 sleep=time.sleep, rand=random.random):
        self._http = httpx.Client(
            base_url=config.KLAVIYO_BASE, transport=transport, timeout=config.KLAVIYO_TIMEOUT_S,
            headers={"Authorization": f"Klaviyo-API-Key {api_key}",
                     "revision": config.KLAVIYO_REVISION,
                     "accept": "application/vnd.api+json"})
        self._sleep, self._rand = sleep, rand
        self.fields_pulled: set[str] = set()
        self.requests = 0

    def close(self) -> None:
        self._http.close()

    def _wait(self, attempt: int, retry_after: str | None) -> float:
        base = min(60.0, 2.0 ** attempt)
        if retry_after is not None:
            try:
                base = max(float(retry_after), 0.0)
            except ValueError:
                pass
        return base + self._rand()  # jitter: immediate retries always get another 429

    def get(self, path: str, params: dict) -> dict:
        check_request(path, params)
        for attempt in range(config.KLAVIYO_MAX_TRIES):
            try:
                r = self._http.get(path, params=params)
            except httpx.TransportError:   # includes timeouts
                if attempt == config.KLAVIYO_MAX_TRIES - 1:
                    raise PullFailed(f"network error on {path}") from None
                self._sleep(self._wait(attempt, None))
                continue
            self.requests += 1
            if r.status_code == 200:
                for k, v in params.items():
                    if k.startswith("fields["):
                        self.fields_pulled.update(f"{k[7:-1]}.{f}" for f in str(v).split(","))
                return r.json()
            if r.status_code == 429 or r.status_code >= 500:
                if attempt == config.KLAVIYO_MAX_TRIES - 1:
                    break
                self._sleep(self._wait(attempt, r.headers.get("Retry-After") if r.status_code == 429 else None))
                continue
            raise PullFailed(f"klaviyo returned {r.status_code} on {path}", status=r.status_code)
        raise PullFailed(f"klaviyo kept failing on {path} after {config.KLAVIYO_MAX_TRIES} tries")

    def paginate(self, path: str, params: dict):
        cursor = None
        while True:
            p = dict(params)
            if cursor:
                p["page[cursor]"] = cursor
            body = self.get(path, p)
            yield from body.get("data") or []
            nxt = (body.get("links") or {}).get("next")
            if not nxt:
                return
            cursor = (parse_qs(urlparse(nxt).query).get("page[cursor]") or [None])[0]
            if not cursor:
                return


# ---- pulls ---------------------------------------------------------------------------

def _fields(resource: str) -> str:
    return ",".join(config.KLAVIYO_FIELDS[resource])


def _ts(dt: datetime) -> str:
    return dt.astimezone(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def resolve_metrics(client: KlaviyoClient, wanted: dict[str, str], integration: str | None = None
                    ) -> tuple[dict[str, list[str]], list[str]]:
    """Metric name -> ids for this account. Names are read from the account (get_metrics)."""
    by_name: dict[str, list[tuple[str, str | None]]] = defaultdict(list)
    for m in client.paginate("/metrics", {"fields[metric]": _fields("metric")}):
        attrs = m.get("attributes") or {}
        integ = (attrs.get("integration") or {}).get("name")
        by_name[attrs.get("name")].append((m.get("id"), integ))
    ids, notes = {}, []
    for key, name in wanted.items():
        found = by_name.get(name, [])
        if integration:
            found = [f for f in found if f[1] == integration]
        if not found:
            notes.append(f"metric '{name}' not found in this Klaviyo account")
        elif len(found) > 1:
            notes.append(f"metric '{name}' exists for {len(found)} integrations; all are used")
        ids[key] = [f[0] for f in found]
    return ids, notes


def _keep_props(props: dict | None, extra: tuple[str, ...] = ()) -> dict:
    keep = set(config.KLAVIYO_EVENT_PROPERTIES) | set(extra)
    return {k: v for k, v in (props or {}).items() if k in keep}


def _rel_id(e: dict, rel: str) -> str | None:
    return (((e.get("relationships") or {}).get(rel) or {}).get("data") or {}).get("id")


def pull_events(client: KlaviyoClient, metric_ids: list[str], start: datetime, end: datetime,
                extra_props: tuple[str, ...] = ()) -> list[dict]:
    """Events of the given metrics inside [start, end). Klaviyo documents that the metric_id filter
    does not support custom metrics; if it answers 400 for a metric, the window is read with a
    datetime filter only and the metric is matched on relationships.metric (same fieldset)."""
    out = []
    span = f"greater-or-equal(datetime,{_ts(start)}),less-than(datetime,{_ts(end)})"
    base = {"fields[event]": _fields("event"), "page[size]": config.KLAVIYO_PAGE_SIZE["event"],
            "sort": "datetime"}
    for mid in metric_ids:
        try:
            items = list(client.paginate("/events", {**base, "filter": f'and(equals(metric_id,"{mid}"),{span})'}))
        except PullFailed as exc:
            if exc.status != 400:
                raise
            items = [e for e in client.paginate("/events", {**base, "filter": f"and({span})"})
                     if _rel_id(e, "metric") == mid]
        for e in items:
            attrs = e.get("attributes") or {}
            prof = _rel_id(e, "profile")
            if not prof or not attrs.get("datetime"):
                continue
            out.append({"profile_id": prof,
                        "dt": datetime.fromisoformat(str(attrs["datetime"]).replace("Z", "+00:00")),
                        "props": _keep_props(attrs.get("event_properties"), extra_props)})
    return out


def has_new_events(client: KlaviyoClient, metric_ids: list[str], since: datetime) -> bool:
    """Cheap check used for incremental sync: is there any event after the last sync?"""
    for mid in metric_ids:
        body = client.get("/events", {"fields[event]": _fields("event"),
                                      "filter": f'and(equals(metric_id,"{mid}"),greater-than(datetime,{_ts(since)}))',
                                      "page[size]": 1})
        if body.get("data"):
            return True
    return False


def pull_profiles(client: KlaviyoClient, ids: list[str]) -> dict[str, dict]:
    """Only the profiles that appear in the window's events, by id, 100 per request."""
    out: dict[str, dict] = {}
    ids = sorted(set(ids))
    for i in range(0, len(ids), config.KLAVIYO_PAGE_SIZE["profile"]):
        chunk = ids[i:i + config.KLAVIYO_PAGE_SIZE["profile"]]
        quoted = ",".join(f'"{x}"' for x in chunk)
        params = {"fields[profile]": _fields("profile"), "filter": f"any(id,[{quoted}])",
                  "page[size]": config.KLAVIYO_PAGE_SIZE["profile"]}
        for p in client.paginate("/profiles", params):
            attrs = p.get("attributes") or {}
            props = attrs.get("properties") or {}
            kept = {k: props.get(k) for k in config.KLAVIYO_PROFILE_PROPERTIES}
            country = (attrs.get("location") or {}).get("country")
            kept["country"] = country.strip()[:56] if isinstance(country, str) and country.strip() else None
            out[p.get("id")] = kept
    return out


# ---- A/B tests from email events ------------------------------------------------------

def detect_tests(received: list[dict], min_per_arm: int = 1) -> tuple[list[dict], list[str]]:
    """A campaign message is an A/B test only if every Received Email event for it has a
    $variation, there are exactly two variation values, and each profile got exactly one."""
    by_msg: dict[str, list[dict]] = defaultdict(list)
    notes, missing_msg = [], 0
    for e in received:
        msg = e["props"].get("$message")
        if msg is None:
            missing_msg += 1
            continue
        by_msg[str(msg)].append(e)
    if missing_msg:
        notes.append(f"{missing_msg} Received Email events have no $message; they cannot be assigned to a test")
    tests = []
    for msg, evs in by_msg.items():
        variations = [e["props"].get("$variation") for e in evs]
        if all(v is None for v in variations):
            continue  # an ordinary campaign, not an A/B test
        if any(v is None for v in variations):
            notes.append(f"message {msg}: some recipients have no $variation; no test built")
            continue
        values = sorted({str(v) for v in variations})
        if len(values) != 2:
            notes.append(f"message {msg}: {len(values)} variations (need exactly 2); no test built")
            continue
        per_profile: dict[str, set[str]] = defaultdict(set)
        for e in evs:
            per_profile[e["profile_id"]].add(str(e["props"]["$variation"]))
        if any(len(v) > 1 for v in per_profile.values()):
            notes.append(f"message {msg}: a recipient appears in both variations; no test built")
            continue
        arm = {values[0]: "A", values[1]: "B"}
        counts = {"A": 0, "B": 0}
        for v in per_profile.values():
            counts[arm[next(iter(v))]] += 1
        if min(counts.values()) < min_per_arm:
            notes.append(f"message {msg}: too few recipients per variation; no test built")
            continue
        name = next((e["props"].get("Campaign Name") for e in evs if e["props"].get("Campaign Name")), None)
        tests.append({"message_id": msg, "name": str(name or "Unnamed campaign"),
                      "arm": arm, "first_seen": min(e["dt"] for e in evs)})
    tests.sort(key=lambda t: t["first_seen"], reverse=True)
    if len(tests) > len(TEST_SLOTS):
        notes.append(f"{len(tests)} A/B tests found; the {len(TEST_SLOTS)} most recent are analysed")
        tests = tests[:len(TEST_SLOTS)]
    return tests, notes


# ---- canonical export --------------------------------------------------------------------

def local_tz(name: str | None) -> ZoneInfo:
    try:
        return ZoneInfo(name or config.DEFAULT_TIMEZONE)
    except (ZoneInfoNotFoundError, ValueError):
        raise PullFailed("unknown workspace time zone") from None


def attribution_days(value) -> int:
    try:
        n = int(config.DEFAULT_ATTRIBUTION_DAYS if value is None else value)
    except (TypeError, ValueError):
        raise PullFailed("attribution window must be a whole number of days") from None
    if not 0 <= n <= config.MAX_ATTRIBUTION_DAYS:
        raise PullFailed(f"attribution window must be 0 to {config.MAX_ATTRIBUTION_DAYS} days")
    return n


def to_canonical(events: dict[str, list[dict]], profiles: dict[str, dict], tests: list[dict],
                 window_start: datetime, n_days: int, feedback_key: str | None,
                 tz: ZoneInfo | None = None, window_days: int = config.DEFAULT_ATTRIBUTION_DAYS
                 ) -> pd.DataFrame:
    """One row per profile, local day and channel: an "email" row for a day with an email
    received, a "web" row for a day with an unattributed purchase (both can exist on one day).

    Days are calendar days in the workspace time zone; day 1 is the local date of window_start.
    Attribution: a Placed Order counts as a conversion of the most recent email the profile
    received at or before the order, if the order's local date is at most `window_days` calendar
    days after the email's local date (0 = same day; default 3: days 0 to 3 count, day 4 does not).
    An attributed order is credited to the email row (the day the email was received), with the
    local hour of the order as purchase_hour. An order with no email in its window gets its own
    row on its own day with channel "web"."""
    tz = tz or ZoneInfo(config.DEFAULT_TIMEZONE)
    first = window_start.astimezone(tz).date()
    local_date = lambda dt: dt.astimezone(tz).date()
    day_of = lambda dt: (local_date(dt) - first).days + 1
    rows: dict[tuple[str, int, str], dict] = {}

    def row(pid: str, d: int, channel: str) -> dict:
        if (pid, d, channel) not in rows:
            prof = profiles.get(pid, {})
            acct = str(prof.get("account_type") or "").strip().lower()
            rows[(pid, d, channel)] = {
                "customer_id": pid, "email": None, "full_name": None, "street_address": None,
                "city": None, "country": prof.get("country"),
                "card_id": None,   # Klaviyo has no card data
                "account_type": acct if acct in ("private", "business") else None,
                "business_account_id": prof.get("business_account_id") or None,
                "signup_date": None, "day": d, "channel": channel, "opens": 0, "clicks": 0,
                "purchases": 0, "revenue": 0.0, "purchase_hour": None,
                "test_1_variant": None, "test_2_variant": None,
                "feedback_text": None, "feedback_label": None}
        return rows[(pid, d, channel)]

    slot_of = {t["message_id"]: (TEST_SLOTS[i], t["arm"]) for i, t in enumerate(tests)}
    emails: dict[str, list[tuple[datetime, int]]] = defaultdict(list)   # profile -> (time, day)
    for e in events.get("received", []):
        d = day_of(e["dt"])
        if not 1 <= d <= n_days:
            continue
        r = row(e["profile_id"], d, "email")
        emails[e["profile_id"]].append((e["dt"], d))
        slot = slot_of.get(str(e["props"].get("$message")))
        if slot and e["props"].get("$variation") is not None:
            r[slot[0]] = slot[1][str(e["props"]["$variation"])]
    for key, col in (("opened", "opens"), ("clicked", "clicks")):
        for e in events.get(key, []):
            d = day_of(e["dt"])
            if 1 <= d <= n_days and (e["profile_id"], d, "email") in rows:
                rows[(e["profile_id"], d, "email")][col] += 1
    for e in sorted(events.get("ordered", []), key=lambda e: e["dt"]):
        candidates = [(edt, d) for edt, d in emails.get(e["profile_id"], [])
                      if edt <= e["dt"] and (local_date(e["dt"]) - local_date(edt)).days <= window_days]
        if candidates:
            r = row(e["profile_id"], max(candidates)[1], "email")   # most recent email wins
        else:
            d = day_of(e["dt"])
            if not 1 <= d <= n_days:
                continue
            r = row(e["profile_id"], d, "web")
        r["purchases"] += 1
        try:
            r["revenue"] += float(e["props"].get("$value") or 0)
        except (TypeError, ValueError):
            pass
        if r["purchase_hour"] is None:
            r["purchase_hour"] = e["dt"].astimezone(tz).hour
    if feedback_key:
        for e in events.get("feedback", []):
            d = day_of(e["dt"])
            text = e["props"].get(feedback_key)
            if 1 <= d <= n_days and isinstance(text, str) and text.strip():
                key = (e["profile_id"], d, "email") if (e["profile_id"], d, "email") in rows else None
                r = rows[key] if key else row(e["profile_id"], d, "web")
                r["feedback_text"] = text[:2000]
    df = pd.DataFrame(list(rows.values()), columns=RAW_COLUMNS)
    return df.sort_values(["day", "customer_id", "channel"]).reset_index(drop=True)


# ---- one pull ----------------------------------------------------------------------------

@dataclass
class PullResult:
    df: pd.DataFrame | None                 # None when skipped (nothing new)
    tests: dict = field(default_factory=dict)   # same shape as config.TESTS
    notes: list[str] = field(default_factory=list)
    counts: dict = field(default_factory=dict)
    fields_pulled: list[str] = field(default_factory=list)
    window_end: datetime | None = None


def window(now: datetime, n_days: int = config.N_DAYS, tz: ZoneInfo | None = None) -> tuple[datetime, datetime]:
    """n_days calendar days in the workspace time zone: day n_days is today (up to now), day 1
    starts at local midnight n_days - 1 days ago. Returned as UTC datetimes."""
    tz = tz or ZoneInfo(config.DEFAULT_TIMEZONE)
    local_now = now.astimezone(tz)
    first_day = local_now.date() - timedelta(days=n_days - 1)
    start = datetime(first_day.year, first_day.month, first_day.day, tzinfo=tz)
    return start.astimezone(timezone.utc), now.astimezone(timezone.utc)


def pull(api_key: str, settings: dict, last_sync_at: datetime | None, now: datetime | None = None,
         transport: httpx.BaseTransport | None = None, sleep=time.sleep) -> PullResult:
    """Pull the analysis window. settings carries the source settings plus the workspace's
    `timezone` and `attribution_days`. Incremental: if the window has not moved (same local day as
    last_sync_at) and no event happened since last_sync_at, nothing more is pulled. Raw data is
    never kept between runs, so when there is something new the whole window is pulled again
    (and never anything older than it)."""
    now = now or datetime.now(timezone.utc)
    tz = local_tz(settings.get("timezone"))
    win_days = attribution_days(settings.get("attribution_days"))
    start, end = window(now, tz=tz)
    feedback_metric = settings.get("feedback_metric") or None
    feedback_key = settings.get("feedback_text_property") or "text"
    client = KlaviyoClient(api_key, transport=transport, sleep=sleep)
    try:
        wanted = dict(config.KLAVIYO_METRICS)
        if feedback_metric:
            wanted["feedback"] = feedback_metric
        ids, notes = resolve_metrics(client, wanted, settings.get("metric_integration"))
        if not ids.get("received") or not ids.get("ordered"):
            raise PullFailed("required metrics (Received Email, Placed Order) not found")
        all_ids = [i for v in ids.values() for i in v]
        same_window = last_sync_at is not None and last_sync_at.astimezone(tz).date() == end.astimezone(tz).date()
        if same_window and not has_new_events(client, all_ids, last_sync_at):
            return PullResult(None, notes=notes + ["no new events since the last sync"],
                              fields_pulled=sorted(client.fields_pulled), window_end=end)
        events = {k: pull_events(client, v, start, end, (feedback_key,) if k == "feedback" else ())
                  for k, v in ids.items()}
        profiles = pull_profiles(client, [e["profile_id"] for evs in events.values() for e in evs])
        found, tnotes = detect_tests(events.get("received", []))
        base = float(settings.get("baseline_rate") or 0.04)
        uplift = float(settings.get("min_uplift") or 0.25)
        tests = {f"kl_{t['message_id']}": {
            "name": t["name"][:100], "variant_col": TEST_SLOTS[i], "channel": "email",
            "description": f"Klaviyo campaign A/B test. Metric: conversion (a Placed Order within {win_days} "
                           f"days after the email, {tz.key} time) per email received. Opens are tracked "
                           "but never decide.",
            "baseline_rate": base, "min_uplift": uplift} for i, t in enumerate(found)}
        df = to_canonical(events, profiles, found, start, config.N_DAYS,
                          feedback_key if feedback_metric else None, tz, win_days)
        counts = {"rows": int(len(df)), "profiles": int(df["customer_id"].nunique()) if len(df) else 0,
                  **{f"events_{k}": len(v) for k, v in events.items()}, "requests": client.requests}
        return PullResult(df, tests, notes + tnotes, counts, sorted(client.fields_pulled), end)
    finally:
        client.close()

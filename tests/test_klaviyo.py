"""Klaviyo adapter tests against a fake Klaviyo (httpx.MockTransport). All data is synthetic;
no request ever leaves the process."""
from __future__ import annotations

import json
import re
from datetime import datetime, timezone
from urllib.parse import parse_qs, urlparse

import httpx
import pandas as pd
import pytest

from uplift import config
from uplift.pipeline import RAW_COLUMNS
from uplift.privacy import find_pii
from uplift.sources import klaviyo as kl

NOW = datetime(2026, 12, 3, 12, 0, tzinfo=timezone.utc)   # window: 2026-11-20 .. now, day 14 = Dec 3
KEY = "pk_synthetic_0000_test"

# Independent copy of the allowlist: changing config.KLAVIYO_FIELDS without updating this test fails.
EXPECTED_FIELDS = {"profile": {"properties", "location.country"}, "event": {"datetime", "event_properties"},
                   "metric": {"name", "integration"}}

P1, P2, P3, P4, P5 = (f"01JSYNTH00000000000000000{c}" for c in "12345")
MSG = "01JMSGAB000000000000000001"


def ev(eid, metric, profile, dt, props):
    return {"type": "event", "id": eid,
            "attributes": {"datetime": dt, "timestamp": 0, "uuid": eid,
                           "event_properties": props},
            "relationships": {"profile": {"data": {"type": "profile", "id": profile}},
                              "metric": {"data": {"type": "metric", "id": metric}}}}


def default_events():
    secret = {"$email_address": "anna@example.com", "Subject": "Hello"}  # must be dropped
    return {
        "M_REC": [ev("e1", "M_REC", P1, "2026-12-01T09:00:00+00:00", {"$message": MSG, "$variation": "V1", "Campaign Name": "Winter", **secret}),
                  ev("e2", "M_REC", P2, "2026-12-01T09:00:00+00:00", {"$message": MSG, "$variation": "V2", "Campaign Name": "Winter"}),
                  ev("e3", "M_REC", P3, "2026-12-01T09:01:00+00:00", {"$message": MSG, "$variation": "V1"}),
                  ev("e4", "M_REC", P4, "2026-12-01T09:01:00+00:00", {"$message": MSG, "$variation": "V2"}),
                  ev("e5", "M_REC", P1, "2026-11-25T09:00:00+00:00", {"$message": "01JMSGPLAIN000000000000001"})],
        "M_OPEN": [ev("e6", "M_OPEN", P1, "2026-12-01T10:00:00+00:00", {"$message": MSG}),
                   ev("e7", "M_OPEN", P1, "2026-12-01T11:00:00+00:00", {"$message": MSG})],
        "M_CLICK": [ev("e8", "M_CLICK", P2, "2026-12-01T10:30:00+00:00", {"URL": "https://x.example"})],
        "M_ORDER": [ev("e9", "M_ORDER", P2, "2026-12-01T21:15:00+00:00", {"$value": 49.5, "Items": ["secret"]}),
                    ev("e10", "M_ORDER", P3, "2026-11-22T20:05:00+00:00", {"$value": "12.00"})],
        "M_FB": [ev("e11", "M_FB", P4, "2026-12-02T08:00:00+00:00", {"text": "Delivery was late, call me on +49 170 1234567"})],
    }


PROFILES = {
    P1: {"account_type": "private", "phone_number_custom": "+49 170 0000000", "Favourite": "x"},
    P2: {"account_type": "Business", "business_account_id": "BIZ-0042"},
    P3: {"account_type": "private"},
    P4: {},
}
COUNTRY = {P1: "Germany", P2: "France", P3: "Germany"}   # P4: no location
METRICS = [("M_REC", "Received Email"), ("M_OPEN", "Opened Email"), ("M_CLICK", "Clicked Email"),
           ("M_ORDER", "Placed Order"), ("M_FB", "Submitted Feedback"), ("M_OTHER", "Viewed Product")]


class FakeKlaviyo:
    """Serves synthetic data, paginates 2 items per page, records every request."""

    def __init__(self, events=None, fail_first=None, metric_filter_400=False, page=2):
        self.events = events if events is not None else default_events()
        self.requests: list[httpx.Request] = []
        self.fail_first = list(fail_first or [])   # responses served before anything else
        self.metric_filter_400 = metric_filter_400
        self.page = page

    def params(self, req):
        return {k: v[0] for k, v in parse_qs(urlparse(str(req.url)).query).items()}

    def _page(self, req, items, path):
        p = self.params(req)
        start = int(p.get("page[cursor]", "0"))
        size = min(self.page, int(p.get("page[size]", self.page)))
        body = {"data": items[start:start + size], "links": {"self": str(req.url)}}
        if start + size < len(items):
            # a next link that tries to widen the fieldset: the client must ignore everything but the cursor
            body["links"]["next"] = (f"https://a.klaviyo.com/api{path}?fields%5Bprofile%5D=email,phone_number"
                                     f"&page%5Bcursor%5D={start + size}")
        return httpx.Response(200, json=body)

    def __call__(self, req: httpx.Request) -> httpx.Response:
        self.requests.append(req)
        if self.fail_first:
            return self.fail_first.pop(0)
        path = urlparse(str(req.url)).path.removeprefix("/api")
        p = self.params(req)
        if path == "/metrics":
            items = [{"type": "metric", "id": i, "attributes": {"name": n, "integration": {"name": "API"}}}
                     for i, n in METRICS]
            return self._page(req, items, path)
        if path == "/events":
            f = p.get("filter", "")
            m = re.search(r'equals\(metric_id,"([^"]+)"\)', f)
            if m and self.metric_filter_400:
                return httpx.Response(400, json={"errors": [{"detail": "custom metric"}]})
            ge = re.search(r"greater-or-equal\(datetime,([^)]+)\)", f)
            gt = re.search(r"greater-than\(datetime,([^)]+)\)", f)
            lt = re.search(r"less-than\(datetime,([^)]+)\)", f)
            pool = self.events.get(m.group(1), []) if m else [e for v in self.events.values() for e in v]
            def ok(e):
                dt = datetime.fromisoformat(e["attributes"]["datetime"])
                if ge and dt < datetime.fromisoformat(ge.group(1).replace("Z", "+00:00")): return False
                if gt and dt <= datetime.fromisoformat(gt.group(1).replace("Z", "+00:00")): return False
                if lt and dt >= datetime.fromisoformat(lt.group(1).replace("Z", "+00:00")): return False
                return True
            return self._page(req, [e for e in pool if ok(e)], path)
        if path == "/profiles":
            ids = re.findall(r'"([^"]+)"', p.get("filter", ""))
            items = [{"type": "profile", "id": i,
                      "attributes": {"properties": PROFILES.get(i, {}), "email": "leak@example.com",
                                     **({"location": {"country": COUNTRY[i], "city": "Leakcity",
                                                      "address1": "Leakstrasse 1"}} if i in COUNTRY else {})}}
                     for i in ids]
            return self._page(req, items, path)
        return httpx.Response(404)


SETTINGS = {"feedback_metric": "Submitted Feedback", "baseline_rate": 0.04, "min_uplift": 0.25}


def run(fake, last_sync_at=None, sleeps=None, settings=SETTINGS):
    sleeps = sleeps if sleeps is not None else []
    return kl.pull(KEY, settings, last_sync_at, now=NOW, transport=httpx.MockTransport(fake),
                   sleep=sleeps.append)


# ---- mapping -------------------------------------------------------------------------

def test_maps_to_canonical_columns():
    fake = FakeKlaviyo()
    res = run(fake)
    df = res.df
    assert df.columns.tolist() == RAW_COLUMNS
    for col in ["email", "full_name", "street_address", "city", "card_id", "signup_date"]:
        assert df[col].isna().all(), col            # never requested from Klaviyo
    d12 = df[df["day"] == 12].set_index("customer_id")
    assert d12.loc[P1, "channel"] == "email" and d12.loc[P1, "opens"] == 2
    assert d12.loc[P2, "clicks"] == 1 and d12.loc[P2, "purchases"] == 1
    assert d12.loc[P2, "revenue"] == 49.5 and d12.loc[P2, "purchase_hour"] == 22   # 21:15 UTC = 22:15 Berlin
    assert d12.loc[P1, "country"] == "Germany" and d12.loc[P2, "country"] == "France"
    assert d12.loc[P4, "country"] is None or d12.loc[P4, "country"] != d12.loc[P4, "country"]
    assert d12.loc[P2, "account_type"] == "business" and d12.loc[P2, "business_account_id"] == "BIZ-0042"
    assert d12.loc[P4, "account_type"] is None or d12.loc[P4, "account_type"] != d12.loc[P4, "account_type"]
    # order without an email touch that day -> web channel, day 3 (Nov 22)
    web = df[(df["customer_id"] == P3) & (df["day"] == 3)].iloc[0]
    assert web["channel"] == "web" and web["purchases"] == 1 and web["revenue"] == 12.0
    # feedback from the custom event, day 13
    fb = df[(df["customer_id"] == P4) & (df["day"] == 13)].iloc[0]
    assert fb["feedback_text"].startswith("Delivery was late")
    assert res.counts["events_received"] == 5 and res.counts["profiles"] == 4


def test_ab_variant_from_variation_and_test_definition():
    res = run(FakeKlaviyo())
    assert list(res.tests) == [f"kl_{MSG}"]
    t = res.tests[f"kl_{MSG}"]
    assert t["variant_col"] == "test_1_variant" and t["channel"] == "email" and t["name"] == "Winter"
    d12 = res.df[res.df["day"] == 12].set_index("customer_id")["test_1_variant"]
    assert d12[P1] == "A" and d12[P3] == "A" and d12[P2] == "B" and d12[P4] == "B"
    assert res.df.loc[res.df["day"] == 6, "test_1_variant"].isna().all()  # plain campaign, no test


def test_non_allowlisted_attributes_are_dropped_in_memory():
    df = run(FakeKlaviyo()).df
    text = df.to_csv()
    for leaked in ["anna@example.com", "leak@example.com", "+49 170 0000000", "Favourite", "secret", "Hello",
                   "x.example", "Leakcity", "Leakstrasse"]:
        assert leaked not in text


def test_profile_ids_are_blocked_by_privacy_gate():
    assert find_pii({"note": "profile 01JDKZ4XQ7M3N8P2R5T6V9W0YB"}) == {"klaviyo_profile_id": 1}
    assert "klaviyo_profile_id" in find_pii({"note": f"profile {P1}"})


# ---- requests: allowlist, method, headers ---------------------------------------------------

def test_every_request_uses_only_allowlisted_fields():
    fake = FakeKlaviyo()
    run(fake)
    assert fake.requests
    primary = {"/profiles": "profile", "/events": "event", "/metrics": "metric"}
    for req in fake.requests:
        path = urlparse(str(req.url)).path.removeprefix("/api")
        q = parse_qs(urlparse(str(req.url)).query)
        assert f"fields[{primary[path]}]" in q, f"missing sparse fieldset on {path}"
        for k, v in q.items():
            assert not k.startswith(("include", "additional-fields")), k
            if k.startswith("fields["):
                resource = k[7:-1]
                assert set(v[0].split(",")) <= EXPECTED_FIELDS[resource], f"non-allowlisted field {k}={v}"


def test_config_allowlist_matches_expected():
    assert {k: set(v) for k, v in config.KLAVIYO_FIELDS.items()} == EXPECTED_FIELDS


@pytest.mark.parametrize("params", [
    {"fields[profile]": "properties,email"},
    {"fields[profile]": "properties,location.city"},
    {"fields[profile]": "location"},
    {"fields[event]": "datetime"},                          # wrong endpoint fieldset missing
    {"fields[profile]": "properties", "include": "lists"},
    {"fields[profile]": "properties", "additional-fields[profile]": "predictive_analytics"},
])
def test_request_with_non_allowlisted_field_is_refused(params):
    with pytest.raises(kl.FieldNotAllowed):
        kl.check_request("/profiles", params)


def test_only_get_with_pinned_revision_and_auth_header():
    fake = FakeKlaviyo()
    run(fake)
    for req in fake.requests:
        assert req.method == "GET"
        assert req.headers["revision"] == "2026-10-15" == config.KLAVIYO_REVISION
        assert req.headers["authorization"] == f"Klaviyo-API-Key {KEY}"
        assert str(req.url).startswith("https://a.klaviyo.com/api/")


def test_fields_pulled_is_recorded():
    res = run(FakeKlaviyo())
    assert set(res.fields_pulled) == {"profile.properties", "profile.location.country", "event.datetime",
                                      "event.event_properties", "metric.name", "metric.integration"}


# ---- pagination, retries, failures --------------------------------------------------------

def test_cursor_pagination_follows_next_and_ignores_widened_fields():
    fake = FakeKlaviyo(page=2)
    res = run(fake)
    received_pages = [r for r in fake.requests if "M_REC" in str(r.url)]
    assert len(received_pages) == 3                          # 5 events, 2 per page
    assert parse_qs(urlparse(str(received_pages[1].url)).query)["page[cursor]"] == ["2"]
    assert res.counts["events_received"] == 5
    assert not any("email" in parse_qs(urlparse(str(r.url)).query).get("fields[profile]", [""])[0]
                   for r in fake.requests)


def test_429_honours_retry_after_with_jitter():
    sleeps = []
    fake = FakeKlaviyo(fail_first=[httpx.Response(429, headers={"Retry-After": "3"}),
                                   httpx.Response(429, headers={"Retry-After": "1"})])
    res = run(fake, sleeps=sleeps)
    assert res.df is not None
    assert len(sleeps) == 2 and 3 <= sleeps[0] < 4 and 1 <= sleeps[1] < 2


def test_5xx_and_timeouts_back_off_then_succeed():
    sleeps = []
    calls = {"n": 0}
    fake = FakeKlaviyo()

    def flaky(req):
        calls["n"] += 1
        if calls["n"] == 1:
            raise httpx.ReadTimeout("slow", request=req)
        if calls["n"] == 2:
            return httpx.Response(503)
        return fake(req)
    res = kl.pull(KEY, SETTINGS, None, now=NOW, transport=httpx.MockTransport(flaky), sleep=sleeps.append)
    assert res.df is not None and len(sleeps) == 2


def test_persistent_429_fails_the_pull():
    fake = FakeKlaviyo(fail_first=[httpx.Response(429, headers={"Retry-After": "0"})] * 20)
    with pytest.raises(kl.PullFailed):
        run(fake)


def test_auth_error_fails_without_leaking_key():
    fake = FakeKlaviyo(fail_first=[httpx.Response(401, json={"errors": [{"detail": "bad key"}]})])
    with pytest.raises(kl.PullFailed) as exc:
        run(fake)
    assert KEY not in str(exc.value) and "401" in str(exc.value)


def test_missing_required_metric_fails():
    global METRICS
    saved = METRICS
    METRICS = [m for m in saved if m[1] != "Placed Order"]
    try:
        with pytest.raises(kl.PullFailed):
            run(FakeKlaviyo())
    finally:
        METRICS = saved


def test_metric_filter_400_falls_back_to_datetime_filter():
    res = run(FakeKlaviyo(metric_filter_400=True))
    assert res.counts["events_received"] == 5 and res.counts["events_ordered"] == 2


# ---- incremental sync ------------------------------------------------------------------------

def test_events_never_requested_before_window_start():
    fake = FakeKlaviyo()
    run(fake, last_sync_at=datetime(2026, 11, 1, tzinfo=timezone.utc))
    start, _ = kl.window(NOW)
    for r in fake.requests:
        f = parse_qs(urlparse(str(r.url)).query).get("filter", [""])[0]
        for m in re.finditer(r"greater-(?:or-equal|than)\(datetime,([^)]+)\)", f):
            assert datetime.fromisoformat(m.group(1).replace("Z", "+00:00")) >= start


def test_same_day_without_new_events_pulls_nothing_more():
    fake = FakeKlaviyo()
    res = run(fake, last_sync_at=datetime(2026, 12, 3, 11, 0, tzinfo=timezone.utc))
    assert res.df is None and "no new events since the last sync" in res.notes
    paths = {urlparse(str(r.url)).path for r in fake.requests}
    assert "/api/profiles" not in paths
    probes = [r for r in fake.requests if "events" in str(r.url)]
    assert all(parse_qs(urlparse(str(r.url)).query)["page[size]"] == ["1"] for r in probes)


def test_same_day_with_new_events_pulls_the_window():
    events = default_events()
    events["M_ORDER"].append(ev("e99", "M_ORDER", P5, "2026-12-03T11:30:00+00:00", {"$value": 5}))
    res = run(FakeKlaviyo(events=events), last_sync_at=datetime(2026, 12, 3, 11, 0, tzinfo=timezone.utc))
    assert res.df is not None
    assert res.df[(res.df["customer_id"] == P5) & (res.df["day"] == 14)]["purchases"].iloc[0] == 1


# ---- variants that are not reliable --------------------------------------------------------

def _received(*variations, profiles=None, msg="m1"):
    profiles = profiles or [f"p{i}" for i in range(len(variations))]
    return [{"profile_id": p, "dt": NOW, "props": {"$message": msg, **({"$variation": v} if v else {})}}
            for p, v in zip(profiles, variations)]


@pytest.mark.parametrize("events,why", [
    (_received("V1", None), "some recipients have no $variation"),
    (_received("V1", "V2", "V3"), "3 variations"),
    (_received("V1", "V2", "V1", profiles=["p1", "p2", "p2"]), "both variations"),
])
def test_unreliable_variation_builds_no_test_and_says_why(events, why):
    tests, notes = kl.detect_tests(events)
    assert tests == [] and any(why in n for n in notes)


def test_missing_message_id_is_reported():
    events = [{"profile_id": "p1", "dt": NOW, "props": {"$variation": "V1"}}]
    tests, notes = kl.detect_tests(events)
    assert tests == [] and "no $message" in notes[0]


def test_campaign_without_variation_is_not_a_test():
    tests, notes = kl.detect_tests(_received(None, None))
    assert tests == [] and notes == []


# ---- attribution window (workspace time zone) ------------------------------------------------

from zoneinfo import ZoneInfo  # noqa: E402

BERLIN = ZoneInfo("Europe/Berlin")
W_START = datetime(2026, 11, 20, tzinfo=BERLIN)          # day 1 = 2026-11-20 local
EMAIL_AT = datetime(2026, 12, 1, 9, 0, tzinfo=BERLIN)    # day 12


def _attr_df(order_at, window_days=3, tz=BERLIN, email_at=EMAIL_AT):
    events = {
        "received": [{"profile_id": "p1", "dt": email_at, "props": {"$message": "m", "$variation": "V1"}},
                     {"profile_id": "p2", "dt": email_at, "props": {"$message": "m", "$variation": "V2"}}],
        "ordered": [{"profile_id": "p1", "dt": order_at, "props": {"$value": 10}}],
    }
    tests, _ = kl.detect_tests(events["received"])
    return kl.to_canonical(events, {}, tests, W_START, 14, None, tz, window_days)


def _email_row(df):
    return df[(df["customer_id"] == "p1") & (df["channel"] == "email")].iloc[0]


def test_order_on_day_0_counts_for_the_email():
    df = _attr_df(datetime(2026, 12, 1, 20, 30, tzinfo=BERLIN))
    r = _email_row(df)
    assert r["day"] == 12 and r["purchases"] == 1 and r["test_1_variant"] == "A"
    assert r["purchase_hour"] == 20 and r["revenue"] == 10
    assert len(df[df["customer_id"] == "p1"]) == 1          # no separate order row


def test_order_on_day_2_counts_for_the_email():
    df = _attr_df(datetime(2026, 12, 3, 8, 0, tzinfo=BERLIN))
    r = _email_row(df)
    assert r["day"] == 12 and r["purchases"] == 1
    assert len(df[df["customer_id"] == "p1"]) == 1


def test_order_on_day_4_is_outside_the_default_window():
    df = _attr_df(datetime(2026, 12, 5, 8, 0, tzinfo=BERLIN))
    assert _email_row(df)["purchases"] == 0
    own = df[(df["customer_id"] == "p1") & (df["day"] == 16)]
    assert own.empty                                         # day 16 is outside the 14-day window
    df = _attr_df(datetime(2026, 12, 5, 8, 0, tzinfo=BERLIN), email_at=datetime(2026, 11, 25, 9, 0, tzinfo=BERLIN))
    r = df[(df["customer_id"] == "p1") & (df["day"] == 6)].iloc[0]
    assert r["channel"] == "email" and r["purchases"] == 0   # email on day 6, order on day 16: not credited


def test_day_4_order_inside_the_analysis_window_gets_its_own_web_row():
    df = _attr_df(datetime(2026, 11, 29, 8, 0, tzinfo=BERLIN), email_at=datetime(2026, 11, 25, 9, 0, tzinfo=BERLIN))
    assert df[(df["customer_id"] == "p1") & (df["day"] == 6)].iloc[0]["purchases"] == 0
    web = df[(df["customer_id"] == "p1") & (df["day"] == 10)].iloc[0]
    assert web["channel"] == "web" and web["purchases"] == 1


def test_window_is_configurable():
    order = datetime(2026, 12, 5, 8, 0, tzinfo=BERLIN)       # day 4 after the email
    assert _email_row(_attr_df(order, window_days=4))["purchases"] == 1
    assert _email_row(_attr_df(datetime(2026, 12, 2, 8, 0, tzinfo=BERLIN), window_days=0))["purchases"] == 0
    assert _email_row(_attr_df(datetime(2026, 12, 1, 23, 0, tzinfo=BERLIN), window_days=0))["purchases"] == 1


def test_order_before_the_email_is_not_credited():
    df = _attr_df(datetime(2026, 12, 1, 8, 0, tzinfo=BERLIN))   # 1 hour before the email
    assert _email_row(df)["purchases"] == 0
    web = df[(df["customer_id"] == "p1") & (df["channel"] == "web")].iloc[0]
    assert web["day"] == 12 and web["purchases"] == 1 and pd.isna(web["test_1_variant"])


def test_days_follow_the_workspace_time_zone():
    # 23:30 UTC on Dec 4 is 00:30 on Dec 5 in Berlin: day 4 after the email there, day 3 in UTC
    order = datetime(2026, 12, 4, 23, 30, tzinfo=timezone.utc)
    assert _email_row(_attr_df(order, tz=BERLIN))["purchases"] == 0
    assert _email_row(_attr_df(order, tz=ZoneInfo("UTC")))["purchases"] == 1
    # an email at 23:30 UTC on Nov 30 is received on Dec 1 (day 12) in Berlin
    df = _attr_df(datetime(2026, 12, 1, 12, 0, tzinfo=BERLIN), email_at=datetime(2026, 11, 30, 23, 30, tzinfo=timezone.utc))
    assert _email_row(df)["day"] == 12


def test_most_recent_email_gets_the_order():
    events = {"received": [{"profile_id": "p1", "dt": datetime(2026, 11, 30, 9, tzinfo=BERLIN), "props": {}},
                           {"profile_id": "p1", "dt": datetime(2026, 12, 1, 9, tzinfo=BERLIN), "props": {}}],
              "ordered": [{"profile_id": "p1", "dt": datetime(2026, 12, 2, 9, tzinfo=BERLIN), "props": {}}]}
    df = kl.to_canonical(events, {}, [], W_START, 14, None, BERLIN, 3).set_index("day")
    assert df.loc[11, "purchases"] == 0 and df.loc[12, "purchases"] == 1


def test_pull_uses_workspace_settings_and_validates_them():
    res = run(FakeKlaviyo(), settings={**SETTINGS, "timezone": "Europe/Berlin", "attribution_days": 3})
    assert "within 3 days" in next(iter(res.tests.values()))["description"]
    with pytest.raises(kl.PullFailed):
        run(FakeKlaviyo(), settings={**SETTINGS, "timezone": "Mars/Olympus"})
    with pytest.raises(kl.PullFailed):
        run(FakeKlaviyo(), settings={**SETTINGS, "attribution_days": 99})


def test_window_starts_at_local_midnight():
    start, end = kl.window(NOW, 14, BERLIN)
    assert start == datetime(2026, 11, 20, tzinfo=BERLIN) and end == NOW

"""End-to-end check that the seed-42 data produces the planted signals through the real pipeline."""
import pytest

from uplift import config, stats
from uplift.generate_data import generate
from uplift.privacy import clean, minimise


@pytest.fixture(scope="module")
def df():
    return minimise(clean(generate(), salt=b"test-salt")[0])


def _final(df, test_id):
    t = config.TESTS[test_id]
    daily = stats.daily_test_counts(df, t["variant_col"], t["channel"])
    per_day = (daily["users_a"].mean() + daily["users_b"].mean()) / 2
    f = stats.feasibility(t["baseline_rate"], t["min_uplift"], per_day)
    return f, stats.run_test(daily, f["required_n_per_variant"])


def test_test1_winner_day_7_to_9(df):
    f, out = _final(df, "test_1")
    assert f["feasible"]
    assert out[-1].verdict == stats.WINNER and out[-1].winner == "B"
    assert 7 <= out[-1].day <= 9


def test_test2_dead_end_despite_more_opens(df):
    f, out = _final(df, "test_2")
    assert out[-1].verdict == stats.DEAD
    push = df[(df["channel"] == "push") & df["test_2_variant"].notna()]
    opens = push.groupby("test_2_variant")["opens"].mean()
    assert opens["B"] > opens["A"] * 1.15   # opens look better, conversion does not move


def test_evening_app_alert_concerns_private_accounts(df):
    alerts = stats.first_alerts(stats.detect_by_segment(df))
    assert list(alerts["behaviour"]) == ["app_evening_purchase"]
    assert list(alerts["account_type"]) == ["private"]
    assert 11 <= int(alerts["day"].iloc[0]) <= 13


def test_breakdown_does_not_decide(df):
    t = config.TESTS["test_1"]
    rows = stats.test_breakdown(df, t["variant_col"], t["channel"], 7, 8625)
    assert {r["account_type"] for r in rows} == {"private", "business"}
    assert not any(r["decides"] for r in rows)

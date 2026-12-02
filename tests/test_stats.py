import math

import pandas as pd
import pytest
from scipy.stats import norm

from uplift import stats
from uplift.stats import DEAD, KEEP, WINNER

# ---- sample size ----------------------------------------------------------------

def test_sample_size_textbook_values():
    # Classic references (alpha 0.05 two-sided, power 0.8, pooled formula)
    assert stats.sample_size_per_variant(0.10, 0.20, alpha=0.05) == 3841   # 10% -> 12%
    assert stats.sample_size_per_variant(0.50, 0.20, alpha=0.05) == 388    # 50% -> 60%


def test_sample_size_default_alpha_002_matches_hand_formula():
    p1, p2 = 0.04, 0.05
    pbar = 0.045
    za, zb = norm.ppf(0.99), norm.ppf(0.8)           # 2.3263, 0.8416
    hand = (za * math.sqrt(2 * pbar * (1 - pbar)) + zb * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2 / 0.01 ** 2
    assert stats.sample_size_per_variant(0.04, 0.25) == math.ceil(hand) == 8625
    # stricter alpha needs more users
    assert stats.sample_size_per_variant(0.04, 0.25) > stats.sample_size_per_variant(0.04, 0.25, alpha=0.05)


@pytest.mark.parametrize("baseline,uplift", [(0.0, 0.2), (0.9, 0.2), (0.1, 0.0)])
def test_sample_size_rejects_invalid(baseline, uplift):
    with pytest.raises(ValueError):
        stats.sample_size_per_variant(baseline, uplift)


def test_days_needed():
    assert stats.days_needed(8625, 866) == 10
    assert stats.days_needed(1000, 1000) == 1
    assert stats.days_needed(1001, 1000) == 2
    with pytest.raises(ValueError):
        stats.days_needed(100, 0)


def test_feasibility():
    f = stats.feasibility(0.04, 0.25, 866, window_days=14)
    assert f["required_n_per_variant"] == 8625 and f["days_needed"] == 10 and f["feasible"]
    assert not stats.feasibility(0.04, 0.10, 866, window_days=14)["feasible"]


# ---- z-test and conditional power -----------------------------------------------

def test_two_proportion_test_known_value():
    # 10.0% vs 13.0% on 1,000 each: pooled 0.115, se 0.014267, z 2.1027, p 0.0355
    z, p = stats.two_proportion_test(100, 1000, 130, 1000)
    assert z == pytest.approx(2.1027, abs=1e-4)
    assert p == pytest.approx(0.0355, abs=1e-4)
    z2, p2 = stats.two_proportion_test(130, 1000, 100, 1000)
    assert z2 == pytest.approx(-z) and p2 == pytest.approx(p)


def test_two_proportion_test_degenerate():
    assert stats.two_proportion_test(0, 0, 0, 10) == (0.0, 1.0)
    assert stats.two_proportion_test(0, 100, 0, 100) == (0.0, 1.0)


def test_conditional_power_known_values():
    # z=0 at half way: 1 - Phi(2.3263 / 0.7071) = 1 - Phi(3.290) = 0.0005
    assert stats.conditional_power(0.0, 0.5) == pytest.approx(0.0005, abs=1e-4)
    # z=2 at a quarter: Phi(-(2.3263 - 4) / 0.8660) = Phi(1.9326) = 0.9734
    assert stats.conditional_power(2.0, 0.25) == pytest.approx(0.9734, abs=1e-4)
    # symmetric in direction
    assert stats.conditional_power(-2.0, 0.25) == stats.conditional_power(2.0, 0.25)
    # at or past the planned sample
    assert stats.conditional_power(2.5, 1.0) == 1.0
    assert stats.conditional_power(1.0, 1.2) == 0.0


# ---- daily verdict --------------------------------------------------------------

def test_verdict_winner_needs_98_percent():
    # p = 0.0355 is significant at 95% but NOT at 98%
    v = stats.daily_verdict(5, 1000, 100, 1000, 130, required_n=5000, window_end=14)
    assert v.verdict != WINNER
    # 10% vs 14%: z ~ 2.79, p ~ 0.0053 -> WINNER for B
    v = stats.daily_verdict(5, 1000, 100, 1000, 140, required_n=5000)
    assert v.verdict == WINNER and v.winner == "B" and v.p_value < 0.02
    assert v.uplift_pct == pytest.approx(40.0)


def test_verdict_winner_can_be_a():
    v = stats.daily_verdict(5, 1000, 140, 1000, 100, required_n=5000)
    assert v.verdict == WINNER and v.winner == "A"


def test_verdict_dead_end_unreachable_sample():
    # 100/day per variant, day 5, 9 days left -> 1,400 projected < 5,000 required
    v = stats.daily_verdict(5, 500, 50, 500, 55, required_n=5000, window_end=14)
    assert v.verdict == DEAD and v.projected_n_at_end == 1400 and "cannot be reached" in v.reason


def test_verdict_dead_end_low_conditional_power():
    # identical rates half way to a reachable target -> CP ~ 0
    v = stats.daily_verdict(5, 2500, 125, 2500, 125, required_n=5000, window_end=14)
    assert v.verdict == DEAD and v.conditional_power < 0.10 and "conditional power" in v.reason


def test_verdict_keep_running_before_min_days_and_when_promising():
    v = stats.daily_verdict(2, 1000, 50, 1000, 50, required_n=5000, window_end=14)
    assert v.verdict == KEEP and v.conditional_power < 0.10   # too early to call a dead end
    v = stats.daily_verdict(5, 2500, 125, 2500, 150, required_n=5000, window_end=14)
    assert v.verdict == KEEP and v.conditional_power >= 0.10


def test_run_test_cumulates_and_stops_at_first_decision():
    daily = pd.DataFrame({"day": [1, 2, 3, 4], "users_a": [1000] * 4, "conv_a": [100] * 4,
                          "users_b": [1000] * 4, "conv_b": [120, 120, 120, 120]})
    out = stats.run_test(daily, required_n=10_000, window_end=14)
    # day 1: 10% vs 12% n=1000 p=0.15 keep; day 2: n=2000 p=0.044 keep; day 3: n=3000 p=0.013 winner
    assert [v.verdict for v in out] == [KEEP, KEEP, WINNER]
    assert out[-1].users_a == 3000 and out[-1].conv_b == 360


# ---- emerging behaviour ---------------------------------------------------------

def test_behaviour_alert_fires_when_significant_growing_and_large_enough():
    r = stats.behaviour_alert(base_x=50, base_n=35_000, recent_x=1_500, recent_n=15_000,
                              daily_shares=[0.001, 0.002, 0.03, 0.06, 0.09, 0.10, 0.12],
                              users_affected=1_000, group_conversion=0.5, alpha=0.02,
                              journey_uplift=0.2)
    # journey test on a 50% converting group, +20%: 2 x 496 = 992 users needed
    assert r["min_users_needed"] == 2 * stats.sample_size_per_variant(0.5, 0.2) == 992
    assert r["significant"] and r["growing"] and r["enough_users"] and r["alert"]


def test_behaviour_alert_not_enough_users():
    r = stats.behaviour_alert(50, 35_000, 1_500, 15_000, [0.01, 0.05, 0.1], 500, 0.5, 0.02, 0.2)
    assert r["significant"] and not r["enough_users"] and not r["alert"]


def test_behaviour_alert_not_significant_or_shrinking():
    r = stats.behaviour_alert(350, 35_000, 152, 15_000, [0.01, 0.01, 0.0101], 5_000, 0.5, 0.02, 0.2)
    assert not r["significant"] and not r["alert"]
    r = stats.behaviour_alert(1_500, 35_000, 50, 15_000, [0.05, 0.02, 0.001], 5_000, 0.5, 0.02, 0.2)
    assert not r["significant"] and not r["alert"]   # decline is not an emerging behaviour


# ---- review follow-ups ----------------------------------------------------------

def test_verdict_control_wins_is_flagged_not_shipped():
    v = stats.daily_verdict(5, 1000, 140, 1000, 100, required_n=5000)
    assert v.verdict == WINNER and v.winner == "A" and v.uplift_pct < 0
    assert "do not roll out B" in v.reason


def test_verdict_planned_sample_reached_is_dead_end_even_before_min_days():
    v = stats.daily_verdict(3, 6000, 300, 6000, 300, required_n=5000)
    assert v.verdict == DEAD and "planned sample" in v.reason


@pytest.mark.parametrize("day,req", [(0, 100), (1, 0)])
def test_verdict_rejects_invalid_inputs(day, req):
    with pytest.raises(ValueError):
        stats.daily_verdict(day, 10, 1, 10, 1, required_n=req)


def test_verdict_with_zero_users_keeps_running():
    v = stats.daily_verdict(1, 0, 0, 0, 0, required_n=100)
    assert v.verdict == KEEP and v.p_value == 1.0


def test_daily_counts_with_missing_variant():
    df = pd.DataFrame({"day": [1, 1], "channel": ["email"] * 2, "test_1_variant": ["A", "A"],
                       "purchases": [1, 0]})
    d = stats.daily_test_counts(df, "test_1_variant", "email")
    assert d.loc[0, "users_a"] == 2 and d.loc[0, "users_b"] == 0


def test_detect_behaviours_rejects_overlapping_window():
    df = pd.DataFrame({"customer_token": ["tok_aaaaaaaa"], "day": [14], "channel": ["app"],
                       "purchase_hour": [21.0], "purchases": [1]})
    with pytest.raises(ValueError):
        stats.detect_behaviours(df, eval_days=range(8, 15))


def test_group_conversion_excludes_selection_day():
    # one user, flagged on day 10 (a purchase by definition), no purchase on days 8, 9
    df = pd.DataFrame({"customer_token": ["tok_aaaaaaaa"] * 10, "day": list(range(1, 11)),
                       "channel": ["app"] * 10, "purchase_hour": [None] * 9 + [21.0],
                       "purchases": [0] * 9 + [1]})
    r = stats.detect_behaviours(df, eval_days=range(10, 11))
    row = r[(r.behaviour == "app_evening_purchase")].iloc[0]
    assert row["users_affected"] == 1 and row["group_conversion"] == 0.0

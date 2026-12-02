"""Deterministic statistics. These functions make every decision; models only explain them.

- sample_size_per_variant: two proportions, alpha 0.02 two-sided, power 0.8
- days_needed: from daily eligible users per variant
- two_proportion_test: pooled z-test on conversion (never opens)
- conditional_power: under the current trend, at the planned sample size
- daily_verdict: WINNER / DEAD END / KEEP RUNNING with the numbers behind it
- run_test: cumulative daily verdicts, stopping at the first WINNER or DEAD END
- behaviour_alert / detect_behaviours: emerging behaviour vs days 1 to 7
"""
from __future__ import annotations

import math
from dataclasses import asdict, dataclass

import numpy as np
import pandas as pd
from scipy.stats import norm

from uplift import config

KEEP, WINNER, DEAD = "KEEP RUNNING", "WINNER", "DEAD END"


# ---- planning -------------------------------------------------------------------

def sample_size_per_variant(baseline: float, min_uplift: float,
                            alpha: float = config.ALPHA, power: float = config.POWER) -> int:
    """Users per variant to detect a relative uplift `min_uplift` on `baseline` conversion.

    n = (z_{1-a/2} * sqrt(2 p(1-p)) + z_{power} * sqrt(p1(1-p1) + p2(1-p2)))^2 / (p2 - p1)^2
    with p2 = p1 (1 + min_uplift) and p = (p1 + p2) / 2.
    """
    p1 = baseline
    p2 = baseline * (1 + min_uplift)
    if not (0 < p1 < 1 and 0 < p2 < 1) or p1 == p2:
        raise ValueError("baseline and uplift must give two distinct rates in (0, 1)")
    pbar = (p1 + p2) / 2
    za = norm.ppf(1 - alpha / 2)
    zb = norm.ppf(power)
    num = (za * math.sqrt(2 * pbar * (1 - pbar)) + zb * math.sqrt(p1 * (1 - p1) + p2 * (1 - p2))) ** 2
    return math.ceil(num / (p2 - p1) ** 2)


def days_needed(n_per_variant: int, daily_users_per_variant: float) -> int:
    if daily_users_per_variant <= 0:
        raise ValueError("daily_users_per_variant must be positive")
    return math.ceil(n_per_variant / daily_users_per_variant)


def feasibility(baseline: float, min_uplift: float, daily_users_per_variant: float,
                window_days: int = config.N_DAYS) -> dict:
    n = sample_size_per_variant(baseline, min_uplift)
    d = days_needed(n, daily_users_per_variant)
    return {"baseline_rate": baseline, "min_uplift": min_uplift,
            "daily_users_per_variant": daily_users_per_variant,
            "required_n_per_variant": n, "days_needed": d, "feasible": d <= window_days}


# ---- testing --------------------------------------------------------------------

def two_proportion_test(x_a: int, n_a: int, x_b: int, n_b: int) -> tuple[float, float]:
    """Pooled two-proportion z-test. Returns (z, two-sided p). z > 0 means B converts better."""
    if n_a <= 0 or n_b <= 0:
        return 0.0, 1.0
    pa, pb = x_a / n_a, x_b / n_b
    pool = (x_a + x_b) / (n_a + n_b)
    se = math.sqrt(pool * (1 - pool) * (1 / n_a + 1 / n_b))
    if se == 0:
        return 0.0, 1.0
    z = (pb - pa) / se
    return z, float(2 * norm.sf(abs(z)))


def conditional_power(z: float, info_fraction: float, alpha: float = config.ALPHA) -> float:
    """Probability of reaching significance at the planned sample if the current trend continues.

    Brownian-motion form: CP = 1 - Phi((z_crit - |z| / sqrt(t)) / sqrt(1 - t)).
    At or beyond the planned sample (t >= 1) there is no more data to come: CP is 1 if already
    significant, else 0.
    """
    zc = norm.ppf(1 - alpha / 2)
    if info_fraction <= 0:
        return float("nan")
    if info_fraction >= 1:
        return 1.0 if abs(z) >= zc else 0.0
    t = info_fraction
    return float(1 - norm.cdf((zc - abs(z) / math.sqrt(t)) / math.sqrt(1 - t)))


@dataclass
class Verdict:
    day: int
    users_a: int
    conv_a: int
    users_b: int
    conv_b: int
    rate_a: float
    rate_b: float
    uplift_pct: float
    z: float
    p_value: float
    info_fraction: float
    conditional_power: float
    projected_n_at_end: int
    required_n_per_variant: int
    verdict: str
    winner: str | None
    reason: str

    def as_dict(self) -> dict:
        return asdict(self)


def daily_verdict(day: int, users_a: int, conv_a: int, users_b: int, conv_b: int,
                  required_n: int, window_end: int = config.N_DAYS,
                  alpha: float = config.ALPHA, cp_floor: float = config.DEAD_END_CP,
                  min_days: int = config.MIN_DAYS_BEFORE_DEAD_END) -> Verdict:
    """Verdict on cumulative counts up to `day`. Conversion decides; opens are never an input.

    Note: checking daily at alpha 0.02 without alpha spending raises the real false-winner rate
    above 2% (peeking). This is the rule the product spec fixes; it is documented as a limitation.
    """
    if day < 1 or required_n < 1:
        raise ValueError("day and required_n must be >= 1")
    z, p = two_proportion_test(conv_a, users_a, conv_b, users_b)
    ra = conv_a / users_a if users_a else 0.0
    rb = conv_b / users_b if users_b else 0.0
    uplift = (rb - ra) / ra * 100 if ra > 0 else float("nan")
    n_min = min(users_a, users_b)
    t = n_min / required_n
    cp = conditional_power(z, t, alpha)
    daily_rate = n_min / day
    projected = int(n_min + daily_rate * max(window_end - day, 0))

    if p < alpha:
        verdict, winner = WINNER, ("B" if z > 0 else "A")
        if winner == "B":
            reason = f"variant B converts better, significant at {100 * (1 - alpha):.0f}% (p={p:.4f})"
        else:
            reason = (f"control A converts better, significant at {100 * (1 - alpha):.0f}% (p={p:.4f}); "
                      f"do not roll out B")
    elif t >= 1:
        verdict, winner = DEAD, None
        reason = f"planned sample of {required_n} per variant reached without significance (p={p:.4f})"
    elif day >= min_days and projected < required_n:
        verdict, winner = DEAD, None
        reason = (f"required {required_n} users per variant cannot be reached by day {window_end} "
                  f"(projected {projected})")
    elif day >= min_days and cp < cp_floor:
        verdict, winner = DEAD, None
        reason = f"conditional power {cp:.1%} at the planned sample is below {cp_floor:.0%}"
    else:
        verdict, winner = KEEP, None
        reason = f"not significant yet (p={p:.4f}), conditional power {cp:.1%}"
    return Verdict(day, users_a, conv_a, users_b, conv_b, ra, rb, uplift, z, p, t, cp,
                   projected, required_n, verdict, winner, reason)


def run_test(daily: pd.DataFrame, required_n: int, window_end: int = config.N_DAYS) -> list[Verdict]:
    """`daily` has one row per day with NON-cumulative users_a, conv_a, users_b, conv_b.
    Returns cumulative verdicts, stopping at the first WINNER or DEAD END (the test ends there)."""
    out: list[Verdict] = []
    cum = daily.sort_values("day")[["users_a", "conv_a", "users_b", "conv_b"]].cumsum()
    for day, row in zip(daily.sort_values("day")["day"], cum.itertuples(index=False)):
        v = daily_verdict(int(day), int(row.users_a), int(row.conv_a), int(row.users_b),
                          int(row.conv_b), required_n, window_end)
        out.append(v)
        if v.verdict != KEEP:
            break
    return out


def daily_test_counts(df: pd.DataFrame, variant_col: str, channel: str) -> pd.DataFrame:
    """Exposures = rows on the test channel for assigned customers; conversion = purchases > 0."""
    s = df[(df["channel"] == channel) & df[variant_col].notna()]
    g = s.assign(conv=(s["purchases"] > 0).astype(int)).groupby(["day", variant_col])
    users = g.size().unstack(fill_value=0).reindex(columns=["A", "B"], fill_value=0)
    conv = g["conv"].sum().unstack(fill_value=0).reindex(columns=["A", "B"], fill_value=0)
    return pd.DataFrame({"day": users.index, "users_a": users["A"].values, "conv_a": conv["A"].values,
                         "users_b": users["B"].values, "conv_b": conv["B"].values})


# ---- emerging behaviour ---------------------------------------------------------

def behaviour_alert(base_x: int, base_n: int, recent_x: int, recent_n: int,
                    daily_shares: list[float], users_affected: int, group_conversion: float,
                    alpha: float, journey_uplift: float = config.JOURNEY_MIN_UPLIFT) -> dict:
    """ALERT when the share grew significantly (one-sided upward evidence via the two-sided test
    plus a positive trend) AND enough users share the behaviour to test a journey on them
    (2 x required n per variant: journey vs holdout)."""
    z, p = two_proportion_test(base_x, base_n, recent_x, recent_n)
    slope = float(np.polyfit(np.arange(len(daily_shares)), daily_shares, 1)[0]) if len(daily_shares) >= 2 else 0.0
    try:
        min_users = 2 * sample_size_per_variant(group_conversion, journey_uplift)
    except ValueError:
        min_users = None
    significant = p < alpha and z > 0
    growing = slope > 0
    enough = min_users is not None and users_affected >= min_users
    return {"baseline_share": base_x / base_n if base_n else 0.0,
            "recent_share": recent_x / recent_n if recent_n else 0.0,
            "z": z, "p_value": p, "trend_slope": slope, "users_affected": users_affected,
            "group_conversion": group_conversion, "min_users_needed": min_users,
            "significant": significant, "growing": growing, "enough_users": enough,
            "alert": bool(significant and growing and enough)}


TIME_BANDS = {"night": (0, 5), "morning": (6, 11), "afternoon": (12, 19), "evening": (20, 23)}


def behaviour_flags(df: pd.DataFrame) -> pd.DataFrame:
    """One boolean column per behaviour (channel x purchase time band) for each customer-day."""
    hour = df["purchase_hour"]
    flags = {}
    for ch in ["email", "push", "app", "web"]:
        for band, (lo, hi) in TIME_BANDS.items():
            flags[f"{ch}_{band}_purchase"] = (df["channel"] == ch) & hour.between(lo, hi)
    return pd.DataFrame(flags, index=df.index)


def detect_behaviours(df: pd.DataFrame, eval_days: range | None = None, n_segments: int = 1) -> pd.DataFrame:
    """For each behaviour and evaluation day d, compare days 1-7 with days d-2..d.

    Bonferroni over the behaviours controls false alarms across behaviours on a given day; repeated
    evaluation over days is not corrected (documented limitation).
    Group conversion (the baseline for sizing a journey test) excludes each affected user's first
    qualifying day in the window: that day is a purchase by definition and would bias it upward."""
    flags = behaviour_flags(df)
    n_days = int(df["day"].max())
    if eval_days is None:
        eval_days = range(config.BASELINE_DAYS[1] + config.RECENT_DAYS, n_days + 1)
    if min(eval_days, default=n_days) - config.RECENT_DAYS + 1 <= config.BASELINE_DAYS[1]:
        raise ValueError("recent window must not overlap the baseline days")
    alpha = config.ALPHA / (flags.shape[1] * n_segments)
    b0, b1 = config.BASELINE_DAYS
    day = df["day"]
    users_per_day = df.groupby("day")["customer_token"].nunique()
    rows = []
    for name in flags.columns:
        f = flags[name]
        daily_share = (f.groupby(day).sum() / users_per_day).reindex(range(1, n_days + 1), fill_value=0)
        base_mask = day.between(b0, b1)
        for d in eval_days:
            rec_mask = day.between(d - config.RECENT_DAYS + 1, d)
            hits = df.loc[rec_mask & f, ["customer_token", "day"]]
            affected = hits["customer_token"].unique()
            first_hit = hits.groupby("customer_token")["day"].min()
            grp = df.loc[rec_mask & df["customer_token"].isin(affected), ["customer_token", "day", "purchases"]]
            grp = grp[grp["day"] != grp["customer_token"].map(first_hit)]
            group_conv = float((grp["purchases"] > 0).mean()) if len(grp) else 0.0
            res = behaviour_alert(int(f[base_mask].sum()), int(base_mask.sum()),
                                  int(f[rec_mask].sum()), int(rec_mask.sum()),
                                  daily_share.loc[max(1, d - 6):d].tolist(), len(affected),
                                  group_conv, alpha)
            rows.append({"behaviour": name, "day": d, **res})
    return pd.DataFrame(rows)


def first_alerts(results: pd.DataFrame) -> pd.DataFrame:
    """First day each behaviour (per account type, if present) triggers an ALERT."""
    keys = ["account_type", "behaviour"] if "account_type" in results.columns else ["behaviour"]
    hits = results[results["alert"]].sort_values("day")
    return hits.groupby(keys, as_index=False).first()


ACCOUNT_TYPES = ["private", "business"]


def detect_by_segment(df: pd.DataFrame, eval_days: range | None = None) -> pd.DataFrame:
    """Emerging behaviour per account type. Bonferroni covers behaviours x segments.
    Each alert therefore says which account type it concerns."""
    parts = []
    for seg in ACCOUNT_TYPES:
        sub = df[df["account_type"] == seg]
        if len(sub):
            parts.append(detect_behaviours(sub, eval_days, n_segments=len(ACCOUNT_TYPES))
                         .assign(account_type=seg))
    return pd.concat(parts, ignore_index=True)


def test_breakdown(df: pd.DataFrame, variant_col: str, channel: str, day: int, required_n: int) -> list[dict]:
    """Private vs business view of a test at a given day. Descriptive only: the overall verdict
    decides; subgroup verdicts would inflate false winners and are labelled as not deciding."""
    rows = []
    for seg in ACCOUNT_TYPES:
        d = daily_test_counts(df[df["account_type"] == seg], variant_col, channel)
        d = d[d["day"] <= day]
        if d.empty:
            continue
        tot = d[["users_a", "conv_a", "users_b", "conv_b"]].sum()
        v = daily_verdict(day, int(tot.users_a), int(tot.conv_a), int(tot.users_b), int(tot.conv_b), required_n)
        rows.append({"account_type": seg, "day": day, "users_a": v.users_a, "conv_a": v.conv_a,
                     "users_b": v.users_b, "conv_b": v.conv_b, "uplift_pct": v.uplift_pct,
                     "p_value": v.p_value, "segment_verdict": v.verdict, "decides": False})
    return rows

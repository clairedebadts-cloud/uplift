"""Pipeline: generate -> clean -> stats -> models -> Supabase.

Run: .venv/bin/python -m uplift.publish [--no-models]

- Stop button first: if system_state.paused, nothing runs and only "skipped: paused" is logged.
- Raw data stays local (data/raw/). Only cleaned aggregates and 5 labelled synthetic preview
  rows are written to Supabase, with the service role key (local only).
- Stats decide. Kimi explains with the company context (in the prompt only).
- Human decisions are stored in decision_log (via record_decision) and are not fed back to models.
- New alerts are only added while fewer than MAX_OPEN_ALERTS are pending; an existing alert's
  status (a human decision) is never overwritten.
"""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pandas as pd

from uplift import config, control, llm, stats
from uplift import pipeline
from uplift.privacy import ACTIONS, clean, mask_card, minimise, scrub_text
from uplift.tenancy import WorkspaceWriter

CONTEXT_FILE = config.ROOT / "context" / "company_context.md"
EM_DASH = re.compile(r"[—–]")


# ---- helpers -----------------------------------------------------------------------

def supabase_client():
    from supabase import create_client
    return create_client(config.env("SUPABASE_URL"), config.env("SUPABASE_SERVICE_ROLE_KEY"))


def r4(d: dict) -> dict:
    """Round floats so payloads are compact and readable for models."""
    out = {}
    for k, v in d.items():
        if isinstance(v, float):
            out[k] = None if v != v else round(v, 4)
        else:
            out[k] = v
    return out


def parse_context(path: Path = CONTEXT_FILE) -> dict[str, str]:
    sections, key = {}, None
    for line in path.read_text().splitlines():
        if line.startswith("## "):
            key = line[3:].strip()
            sections[key] = ""
        elif key and line.strip():
            sections[key] = (sections[key] + "\n" + line.strip()).strip()
    return sections


def context_text(ctx: dict[str, str], decisions: list[dict]) -> str:
    parts = ["<company_context>"] + [f"{k}: {v}" for k, v in ctx.items()] + ["</company_context>"]
    parts.append(
        "Each next_step must support one goal from goals_2027: put its id (for example G2) in the "
        "field goal. If no goal fits, set goal to null and say so in next_step instead of inventing "
        "one. Only propose channels and journey types listed in the company context.")
    if decisions:
        parts.append("<past_human_decisions> (most recent first; learn from what was approved or rejected)")
        for d in decisions:
            reason, _ = scrub_text(d.get("reason") or "")
            parts.append(f"- {d['ref_type']} {d['ref_id']}: {d['decision']}. Reason: {reason}")
        parts.append("</past_human_decisions>")
    return "\n".join(parts)


def assert_no_em_dash(rows: list[dict], table: str) -> None:
    for row in rows:
        for k, v in row.items():
            if isinstance(v, str) and EM_DASH.search(v):
                raise ValueError(f"em dash in {table}.{k}")


# ---- stages ------------------------------------------------------------------------

def build_tests(df: pd.DataFrame, tests_cfg: dict | None = None) -> tuple[list[dict], list[dict]]:
    tests_cfg = config.TESTS if tests_cfg is None else tests_cfg
    tests, daily_rows = [], []
    for test_id, t in tests_cfg.items():
        daily = stats.daily_test_counts(df, t["variant_col"], t["channel"])
        per_day = round((daily["users_a"].mean() + daily["users_b"].mean()) / 2)
        f = stats.feasibility(t["baseline_rate"], t["min_uplift"], per_day)
        tests.append({"test_id": test_id, "name": t["name"], "description": t["description"],
                      "baseline_rate": t["baseline_rate"], "min_uplift": t["min_uplift"],
                      "required_n_per_variant": f["required_n_per_variant"],
                      "days_needed": f["days_needed"]})
        for v in stats.run_test(daily, f["required_n_per_variant"]):
            daily_rows.append({"test_id": test_id, "test_name": t["name"], "channel": t["channel"],
                               "metric": "conversion", "daily_users_per_variant": per_day,
                               "days_needed": f["days_needed"], **r4(v.as_dict())})
    return tests, daily_rows


def build_breakdowns(df: pd.DataFrame, tests: list[dict], daily: list[dict],
                     tests_cfg: dict | None = None) -> list[dict]:
    """Private vs business view at each test's last published day. Descriptive only."""
    rows = []
    for t in tests:
        cfg = (config.TESTS if tests_cfg is None else tests_cfg)[t["test_id"]]
        last = max(v["day"] for v in daily if v["test_id"] == t["test_id"])
        for b in stats.test_breakdown(df, cfg["variant_col"], cfg["channel"], last, t["required_n_per_variant"]):
            rows.append({"test_id": t["test_id"], **r4(b),
                         "note": "Breakdown only. The overall verdict decides."})
    return rows


def classify_all(feedback: pd.DataFrame, use_models: bool, persist: bool = True) -> pd.Series:
    """Classifier labels (Nemotron Nano, V4.1 Flash fallback) for scrubbed feedback, cached by text hash.
    persist=False (workspaces): the cache lives in memory for this run only, so no hash of a
    company's feedback is kept on disk or shared across workspaces."""
    cache_file = config.CACHE_DIR / "classifications.json"
    if persist:
        config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    cache = json.loads(cache_file.read_text()) if persist and cache_file.exists() else {}
    key = lambda t: hashlib.sha256(f"{config.CLASSIFIER_MODEL}>{config.CLASSIFIER_FALLBACK}|{t}".encode()).hexdigest()
    todo = [t for t in feedback["feedback_text"].unique() if key(t) not in cache]
    if use_models and todo:
        with ThreadPoolExecutor(max_workers=8) as pool:
            for t, r in zip(todo, pool.map(llm.classify_product, todo)):
                if r.status == "ok":
                    cache[key(t)] = r.data.label
        if persist:
            cache_file.write_text(json.dumps(cache))
    return feedback["feedback_text"].map(lambda t: cache.get(key(t), "unclassified"))


def build_theme_daily(feedback: pd.DataFrame, labels: pd.Series) -> list[dict]:
    fb = feedback.assign(theme=labels.values)
    counts = fb.groupby(["day", "theme"]).size().rename("count").reset_index()
    totals = fb.groupby("day").size()
    counts["share"] = (counts["count"] / counts["day"].map(totals)).round(4)
    return counts.to_dict("records")


def theme_support(theme_rows: list[dict], theme: str, day: int) -> dict:
    t = pd.DataFrame(theme_rows)
    tot = t.groupby("day")["count"].sum()
    hit = t[t["theme"] == theme].set_index("day")["count"].reindex(tot.index, fill_value=0)
    b0, b1 = config.BASELINE_DAYS
    rec = range(day - config.RECENT_DAYS + 1, day + 1)
    return {"feedback_theme": theme,
            "feedback_share_days_1_7": round(hit.loc[b0:b1].sum() / tot.loc[b0:b1].sum(), 4),
            "feedback_share_recent": round(hit.loc[list(rec)].sum() / tot.loc[list(rec)].sum(), 4)}


BEHAVIOUR_THEME = {"app_evening_purchase": "app_evening_shopping"}


def build_alerts(df: pd.DataFrame, theme_rows: list[dict]) -> list[dict]:
    first = stats.first_alerts(stats.detect_by_segment(df))
    alerts = []
    for row in first.to_dict("records"):
        a = {"alert_id": f"{row['behaviour']}-{row['account_type']}-day{row['day']}",
             "day_triggered": int(row["day"]), "behaviour": row["behaviour"],
             "account_type": row["account_type"], "users_affected": int(row["users_affected"]),
             "baseline_share": round(row["baseline_share"], 4), "recent_share": round(row["recent_share"], 4),
             "p_value": float(f"{row['p_value']:.3g}"), "min_users_needed": int(row["min_users_needed"]),
             "group_conversion": round(row["group_conversion"], 4)}
        if row["behaviour"] in BEHAVIOUR_THEME:
            a.update(theme_support(theme_rows, BEHAVIOUR_THEME[row["behaviour"]], int(row["day"])))
        alerts.append(a)
    return alerts


def explain_payload_test(v: dict) -> dict:
    keys = ["test_name", "channel", "metric", "day", "users_a", "conv_a", "users_b", "conv_b", "rate_a",
            "rate_b", "uplift_pct", "p_value", "conditional_power", "required_n_per_variant",
            "projected_n_at_end", "days_needed", "verdict", "winner", "reason"]
    return {"kind": "test_verdict", **{k: v[k] for k in keys}}


def explain_payload_alert(a: dict) -> dict:
    return {"kind": "segment_alert", "verdict": "ALERT",
            **{k: v for k, v in a.items() if k != "alert_id"},
            "rule": "share in last 3 days vs days 1 to 7 is significant and growing, and enough users "
                    "share it to test a journey (journey vs holdout)"}


def run_explanations(payloads: list[dict], context: str, use_models: bool, prompt_version: str = "v1",
                     model: str = config.KIMI_MODEL) -> list[llm.CallResult | None]:
    if not use_models:
        return [None] * len(payloads)
    with ThreadPoolExecutor(max_workers=6) as pool:
        return list(pool.map(lambda p: llm.explain(p, model=model, prompt_version=prompt_version,
                                                   context=context, purpose="product_explain"), payloads))


def text_of(r: llm.CallResult | None, with_goal: bool = False) -> str | None:
    if r is None or r.status != "ok":
        return None
    text = llm.no_em_dash(r.data.explanation)
    if with_goal:
        goal = r.data.goal or "no matching goal"
        text = f"{text} Next step: {llm.no_em_dash(r.data.next_step)} (supports: {goal})"
    else:
        text = f"{text} Next step: {llm.no_em_dash(r.data.next_step)}"
    return text


def goal_ids(ctx: dict[str, str]) -> list[str]:
    return re.findall(r"^(G\d+)\b", ctx.get("goals_2027", ""), re.M)


def supported_goal(r: llm.CallResult | None, ctx: dict[str, str]) -> str | None:
    """Only a goal id that exists in the company context is accepted; anything else -> None."""
    if r is None or r.status != "ok" or not r.data.goal:
        return None
    m = re.match(r"\s*(G\d+)\b", r.data.goal)
    return m.group(1) if m and m.group(1) in goal_ids(ctx) else None


def sample_preview(raw: pd.DataFrame, cleaned: pd.DataFrame) -> list[dict]:
    fb = raw["feedback_text"].fillna("")
    idx = list(raw.index[fb.str.contains("@")][:2]) + list(raw.index[fb.str.contains(r"\+\d")][:2]) + \
        list(raw.index[raw["feedback_text"].isna()][:1])
    raw_cols = ["customer_id", "email", "full_name", "street_address", "city", "country", "card_id",
                "account_type", "business_account_id",
                "day", "channel", "purchases", "feedback_text"]
    clean_cols = ["customer_token", "card_token", "account_type", "business_token", "city", "country", "day", "channel", "purchases", "feedback_text"]
    rows = []
    for n, i in enumerate(idx, start=1):
        r = {k: (None if pd.isna(raw.at[i, k]) else raw.at[i, k]) for k in raw_cols}
        c = {k: (None if pd.isna(cleaned.at[i, k]) else cleaned.at[i, k]) for k in clean_cols}
        r = {k: (int(v) if hasattr(v, "item") else v) for k, v in r.items()}
        r["card_id"] = mask_card(r["card_id"])  # raw card numbers never leave the local pipeline
        c = {k: (int(v) if hasattr(v, "item") else v) for k, v in c.items()}
        rows.append({"row_no": n, "raw": {"_label": "synthetic", **r}, "clean": {"_label": "synthetic", **c},
                     "synthetic": True})
    return rows


# ---- compute and write ----------------------------------------------------------------

OUTPUT_TABLES = ["tests", "test_daily", "test_breakdown", "privacy_report", "theme_daily", "alerts"]


def compute(df: pd.DataFrame, report: dict[str, int], ctx: dict[str, str], existing: dict[str, str],
            use_models: bool, tests_cfg: dict | None = None, persist_cache: bool = True,
            tolerant: bool = False) -> tuple[dict[str, list[dict]], dict]:
    """Stats decide, models explain. Returns the aggregate rows per output table and a summary.
    `existing` maps alert_id -> status already in the workspace (human decisions are kept).
    tolerant=True (customer workspaces): a test or the alert scan that lacks enough data is
    skipped with a note instead of failing the whole run."""
    notes: list[str] = []
    tests_cfg = config.TESTS if tests_cfg is None else tests_cfg
    tests, daily, breakdowns = [], [], []
    for test_id, cfg in tests_cfg.items():
        try:
            t, d = build_tests(df, {test_id: cfg})
            b = build_breakdowns(df, t, d, {test_id: cfg})
        except (KeyError, ValueError, ZeroDivisionError):
            if not tolerant:
                raise
            notes.append(f"test {test_id}: not enough data for a verdict yet")
            continue
        tests += t
        daily += d
        breakdowns += b
    feedback = df.loc[df["feedback_text"].notna(), ["day", "feedback_text"]]
    labels = classify_all(feedback, use_models, persist=persist_cache)
    themes = build_theme_daily(feedback, labels) if len(feedback) else []
    try:
        alerts = build_alerts(df, themes)
    except (KeyError, ValueError, ZeroDivisionError):
        if not tolerant:
            raise
        alerts = []
        notes.append(f"segment alerts need at least {config.BASELINE_DAYS[1] + config.RECENT_DAYS} days of data")

    # guardrail: at most MAX_OPEN_ALERTS pending; existing alerts (and their status) are kept
    open_count = sum(1 for s in existing.values() if s == "pending")
    kept = []
    for a in alerts:
        if a["alert_id"] in existing or open_count < config.MAX_OPEN_ALERTS:
            kept.append(a)
            open_count += a["alert_id"] not in existing
        else:
            control.log_line(f"alert {a['alert_id']} not added: {config.MAX_OPEN_ALERTS} alerts already open")

    context = context_text(ctx, [])  # decisions are logged only, not fed back
    payloads = [explain_payload_test(v) for v in daily] + [explain_payload_alert(a) for a in kept]
    results = run_explanations(payloads, context, use_models)
    for v, r in zip(daily, results[:len(daily)]):
        v["explanation"] = text_of(r, with_goal=v["verdict"] != stats.KEEP)
    for a, r in zip(kept, results[len(daily):]):
        a["proposal"] = text_of(r, with_goal=True)
        a["supported_goal"] = supported_goal(r, ctx)

    rows = {
        "tests": tests,
        "test_daily": [{k: v[k] for k in ["test_id", "day", "users_a", "conv_a", "users_b", "conv_b",
                                          "uplift_pct", "p_value", "conditional_power", "verdict",
                                          "winner", "explanation"]} for v in daily],
        "privacy_report": [{"field": k, "removed_count": n, "action": ACTIONS.get(k, "removed")}
                           for k, n in report.items()],
        "theme_daily": themes,
        "test_breakdown": breakdowns,
        "alerts": [{k: a.get(k) for k in ["alert_id", "day_triggered", "behaviour", "account_type", "users_affected",
                                          "baseline_share", "recent_share", "p_value",
                                          "min_users_needed", "proposal", "supported_goal"]} for a in kept],
    }
    # never overwrite a human-written proposal with an empty one if a model call failed
    rows["alerts"] = [{k: v for k, v in a.items() if not (k in ("proposal", "supported_goal") and v is None)}
                      for a in rows["alerts"]]
    rows["test_daily"] = [{k: v for k, v in r.items() if not (k == "explanation" and v is None)}
                          for r in rows["test_daily"]]
    summary = {"explanations_ok": sum(1 for r in results if r is not None and r.status == "ok"),
               "explanations_total": len(results),
               "unclassified_feedback": int((labels == "unclassified").sum()), "notes": notes}
    return rows, summary


def write(writer: WorkspaceWriter, rows: dict[str, list[dict]]) -> None:
    for table, data in rows.items():
        assert_no_em_dash(data, table)
    order = ["tests", "test_daily", "test_breakdown", "privacy_report", "sample_preview",
             "theme_daily", "alerts", "company_context"]
    for table in order:
        if table in rows:
            writer.upsert(table, rows[table])


# ---- main (Demo) ----------------------------------------------------------------------

def run(use_models: bool = True, workspace_id: str = config.DEMO_WORKSPACE_ID) -> dict:
    """Demo path: the local synthetic export, published into the Demo workspace.
    Only the Demo gets sample_preview rows (5 labelled synthetic rows); customer workspaces never do."""
    client = supabase_client()
    if control.paused(client, workspace_id):
        return {"skipped": "paused"}
    writer = WorkspaceWriter(client, workspace_id)

    cleaned, report = pipeline.process()   # raw stays read-only; work copy deleted
    raw = pipeline.read_raw()               # read-only, for the 5 masked preview rows
    df = minimise(cleaned)

    existing = {r["alert_id"]: r["status"] for r in writer.select("alerts", "alert_id,status")}
    ctx = parse_context()
    rows, info = compute(df, report, ctx, existing, use_models)
    rows["sample_preview"] = sample_preview(raw, cleaned)
    rows["company_context"] = [{"key": k, "value": v} for k, v in ctx.items()]

    for table, data in rows.items():
        assert_no_em_dash(data, table)
    if control.paused(client, workspace_id):  # re-check right before writing
        return {"skipped": "paused"}
    write(writer, rows)
    summary = {t: len(r) for t, r in rows.items()}
    summary.update({k: v for k, v in info.items() if k != "notes"})
    control.log_line(f"published {json.dumps(summary)}")
    return summary


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-models", action="store_true", help="stats only, no model calls")
    args = ap.parse_args()
    print(json.dumps(run(use_models=not args.no_models), indent=2))


if __name__ == "__main__":
    main()

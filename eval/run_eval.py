"""Classification eval: keyword rules vs DeepSeek V4.1 Flash vs Kimi K3.1 Pro vs Claude Haiku.

Run: .venv/bin/python -m eval.run_eval [--no-publish]

- 200 labelled feedback items (seed 42 sample of the scrubbed, synthetic feedback), same prompt for
  every model. Accuracy, macro F1, cost per 1,000 items, median latency, PII leaks.
- Theme detection: every method labels all feedback; the first day on which the app_evening_shopping
  share in the last 3 days is significantly higher than in days 1 to 7 (same z-test and alpha as
  stats.py) is the method's first detection day.
- Monthly cost estimate for 50,000 feedback items.
- Claude Haiku is eval only, on synthetic data. If its call fails, the baseline is skipped and reported.
"""
from __future__ import annotations

import argparse
import json
import statistics
import time
from concurrent.futures import ThreadPoolExecutor

import numpy as np
import pandas as pd

from uplift import config, keywords, llm, stats
from uplift.generate_data import generate
from uplift.privacy import clean, find_pii, minimise

EVAL_DIR = config.ROOT / "eval"
N_EVAL = 200
MONTHLY_ITEMS = 50_000
THEME = "app_evening_shopping"
MODELS = [
    ("deepseek-v4.1-flash", "nebius", config.DEEPSEEK_MODEL),
    ("kimi-k3.1-pro", "nebius", config.KIMI_MODEL),
    ("claude-haiku-5-5", "anthropic", config.HAIKU_MODEL),
]


def macro_f1(y_true: list[str], y_pred: list[str]) -> float:
    f1s = []
    for label in config.FEEDBACK_LABELS:
        tp = sum(t == label and p == label for t, p in zip(y_true, y_pred))
        fp = sum(t != label and p == label for t, p in zip(y_true, y_pred))
        fn = sum(t == label and p != label for t, p in zip(y_true, y_pred))
        prec = tp / (tp + fp) if tp + fp else 0.0
        rec = tp / (tp + fn) if tp + fn else 0.0
        f1s.append(2 * prec * rec / (prec + rec) if prec + rec else 0.0)
    return float(np.mean(f1s))


def first_detection_day(days: pd.Series, labels: pd.Series) -> int | None:
    hit = labels == THEME
    b0, b1 = config.BASELINE_DAYS
    base = days.between(b0, b1)
    for d in range(b1 + config.RECENT_DAYS, int(days.max()) + 1):
        rec = days.between(d - config.RECENT_DAYS + 1, d)
        z, p = stats.two_proportion_test(int(hit[base].sum()), int(base.sum()),
                                         int(hit[rec].sum()), int(rec.sum()))
        if p < config.ALPHA and z > 0:
            return d
    return None


def load_feedback() -> pd.DataFrame:
    df = minimise(clean(generate())[0])
    fb = df.loc[df["feedback_text"].notna(), ["day", "feedback_text", "feedback_label"]].reset_index(drop=True)
    fb["in_eval"] = False
    fb.loc[fb.sample(n=N_EVAL, random_state=config.SEED).index, "in_eval"] = True
    return fb


def run_model(model_id: str, texts: list[str]) -> list[llm.CallResult]:
    workers = 8
    with ThreadPoolExecutor(max_workers=workers) as pool:
        return list(pool.map(lambda t: llm.classify_feedback(t, model=model_id, purpose="eval_classify"), texts))


def evaluate(publish: bool = True) -> pd.DataFrame:
    fb = load_feedback()
    texts = fb["feedback_text"].tolist()
    ev = fb["in_eval"].to_numpy()
    y_true = fb.loc[ev, "feedback_label"].tolist()
    rows, preds = [], {}

    # no-model baseline
    t0 = time.perf_counter()
    kw = [keywords.classify(t) for t in texts]
    kw_ms = (time.perf_counter() - t0) * 1000 / len(texts)
    preds["keyword-rules"] = kw
    rows.append({"model": "keyword-rules", "provider": "none (rules)",
                 "accuracy": np.mean([p == t for p, t in zip(np.array(kw)[ev], y_true)]),
                 "macro_f1": macro_f1(y_true, list(np.array(kw)[ev])),
                 "cost_per_1k_usd": 0.0, "median_latency_ms": round(kw_ms, 3), "pii_leaks": 0,
                 "first_detection_day": first_detection_day(fb["day"], pd.Series(kw)),
                 "monthly_cost_usd_50k": 0.0, "invalid_or_failed": 0, "price_verified": True})

    for name, provider, model_id in MODELS:
        results = run_model(model_id, texts)
        ok = [r for r in results if r.status == "ok"]
        if not ok:
            statuses = sorted({r.status for r in results})
            print(f"{name}: no successful calls ({statuses}); baseline skipped")
            rows.append({"model": name, "provider": provider, "skipped": f"all calls failed: {statuses}"})
            continue
        labels = [r.data.label if r.status == "ok" else "invalid" for r in results]
        preds[name] = labels
        ev_results = [r for r, e in zip(results, ev) if e]
        cost_item = float(np.mean([r.cost_usd for r in results]))
        leaks = sum(r.output_pii for r in results) + sum(r.status == "blocked" for r in results)
        rows.append({
            "model": name, "provider": provider,
            "accuracy": np.mean([p == t for p, t in zip(np.array(labels)[ev], y_true)]),
            "macro_f1": macro_f1(y_true, list(np.array(labels)[ev])),
            "cost_per_1k_usd": round(cost_item * 1000, 4),
            "median_latency_ms": round(statistics.median(r.latency_ms for r in ev_results if r.latency_ms), 1),
            "pii_leaks": int(leaks),
            "first_detection_day": first_detection_day(fb["day"], pd.Series(labels)),
            "monthly_cost_usd_50k": round(cost_item * MONTHLY_ITEMS, 2),
            "invalid_or_failed": sum(r.status != "ok" for r in results),
            "price_verified": config.PRICES[model_id][2],
        })

    truth_day = first_detection_day(fb["day"], fb["feedback_label"])
    out = pd.DataFrame(rows)
    out["accuracy"] = out["accuracy"].astype(float).round(4)
    out["macro_f1"] = out["macro_f1"].astype(float).round(4)
    EVAL_DIR.mkdir(exist_ok=True)
    out.to_csv(EVAL_DIR / "results.csv", index=False)
    config.CACHE_DIR.mkdir(parents=True, exist_ok=True)
    pd.DataFrame(preds).assign(day=fb["day"], truth=fb["feedback_label"], in_eval=fb["in_eval"]) \
        .to_csv(config.CACHE_DIR / "eval_predictions.csv", index=False)
    meta = {"n_eval": int(ev.sum()), "n_feedback_all": len(fb), "unique_texts": int(fb["feedback_text"].nunique()),
            "ground_truth_first_detection_day": truth_day, "seed": config.SEED,
            "inputs_with_pii": int(sum(bool(find_pii(t)) for t in texts))}
    (EVAL_DIR / "results_meta.json").write_text(json.dumps(meta, indent=2))
    print(out.to_string(index=False))
    print(json.dumps(meta))

    if publish:
        from uplift import control
        from uplift.publish import supabase_client
        client = supabase_client()
        if control.paused(client):
            return out
        cols = ["model", "provider", "accuracy", "macro_f1", "cost_per_1k_usd", "median_latency_ms",
                "pii_leaks", "first_detection_day", "monthly_cost_usd_50k"]
        pub = out[out.get("skipped", pd.Series([None] * len(out))).isna()][cols]
        records = json.loads(pub.to_json(orient="records"))
        client.table("eval_results").upsert(records, on_conflict="model").execute()
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--no-publish", action="store_true")
    args = ap.parse_args()
    evaluate(publish=not args.no_publish)


if __name__ == "__main__":
    main()

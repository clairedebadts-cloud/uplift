"""Held-out multilingual eval set (frozen once created).

200 items: 4 languages (EN, DE, FR, IT) x 5 labels x 10 items, written by an OpenAI model
(config.JUDGE_MODEL) on request for a given label and language. The requested label is the ground
truth; a human hand-checks a random sample (eval/handcheck.md) before results are published.

The file eval/heldout_v1.jsonl is created once and never regenerated. The keyword lists were frozen
before the set was created (KEYWORDS_SHA256 is recorded with every result).

Days: items are spread over days 1 to 14 with a fixed seed. Non-evening labels are spread evenly;
app_evening_shopping items appear mostly from day 8 with growing frequency (like the planted data),
so each method's first detection day can be measured with the same z-test as stats.py.
"""
from __future__ import annotations

import hashlib
import inspect
import json
from concurrent.futures import ThreadPoolExecutor

import numpy as np
from pydantic import BaseModel

from uplift import config, keywords, llm

PATH = config.ROOT / "eval" / "heldout_v1.jsonl"
LANGS = {"EN": "English", "DE": "German", "FR": "French", "IT": "Italian"}
PER_CELL = 10
KEYWORDS_SHA256 = hashlib.sha256(inspect.getsource(keywords).encode()).hexdigest()

LABEL_BRIEF = {
    "delivery_delay": "late, slow or missing delivery, shipping delays, tracking problems",
    "price": "prices, fees, discounts, deals, too expensive",
    "product_quality": "broken, damaged, poor material, not as described",
    "app_evening_shopping": "the customer shops in the shop's mobile app in the evening or at night, "
                            "or asks for evening offers in the app",
    "other": "anything else: customer service, account, payment options, praise, questions, returns process",
}

SYSTEM = """You write realistic, varied customer feedback for an online home and lifestyle shop.
Write exactly the number of items asked for, all in the requested language, all clearly about the
requested topic (it must be the main point), but vary length (3 to 40 words), tone, wording,
spelling mistakes and details. Do not reuse the same key words in every item. Use everyday
vocabulary a real customer would use. Do not include names, emails, phone numbers, addresses,
order numbers or any other personal data.
Answer with JSON only: {"items": ["...", "..."]}"""


class Items(BaseModel):
    items: list[str]


def _generate_cell(lang: str, label: str) -> list[dict]:
    user = (f"Language: {LANGS[lang]}\nTopic: {LABEL_BRIEF[label]}\n"
            f"Number of items: {PER_CELL}")
    r = llm.call_json(config.JUDGE_MODEL, SYSTEM, user, Items, purpose="eval_generate", max_tokens=3000)
    if r.status != "ok":
        raise RuntimeError(f"generation failed for {lang}/{label}: {r.status}")
    texts = [t.strip() for t in r.data.items if t.strip()][:PER_CELL]
    if len(texts) < PER_CELL:
        raise RuntimeError(f"too few items for {lang}/{label}")
    return [{"lang": lang, "label": label, "text": t} for t in texts]


def _assign_days(items: list[dict], seed: int = config.SEED) -> None:
    rng = np.random.default_rng(seed)
    days = np.arange(1, config.N_DAYS + 1)
    growth = np.where(days >= 8, days - 6, 0.15).astype(float)   # evening theme grows from day 8
    for it in items:
        p = growth / growth.sum() if it["label"] == "app_evening_shopping" else np.full(len(days), 1 / len(days))
        it["day"] = int(rng.choice(days, p=p))


def create() -> list[dict]:
    if PATH.exists():
        raise FileExistsError(f"{PATH.name} is frozen; it is never regenerated")
    cells = [(lang, label) for lang in LANGS for label in config.FEEDBACK_LABELS]
    with ThreadPoolExecutor(max_workers=8) as pool:
        items = [it for cell in pool.map(lambda c: _generate_cell(*c), cells) for it in cell]
    _assign_days(items)
    for i, it in enumerate(items, start=1):
        it["id"] = i
    with open(PATH, "w") as f:
        for it in items:
            f.write(json.dumps(it, ensure_ascii=False) + "\n")
    return items


def load() -> list[dict]:
    return [json.loads(line) for line in open(PATH)]


def write_handcheck(n: int = 20, seed: int = config.SEED) -> None:
    items = load()
    rng = np.random.default_rng(seed)
    pick = sorted(rng.choice(len(items), size=n, replace=False))
    lines = ["# Hand-check of held-out labels",
             "",
             f"{n} random items (seed {seed}) from `eval/heldout_v1.jsonl`. The label is the topic the "
             "generator was asked to write about. Mark each row OK or write the correct label.",
             "",
             "Allowed labels: delivery_delay, price, product_quality, app_evening_shopping, other.",
             "",
             "| # | id | lang | label | text | your check |",
             "|---|---|---|---|---|---|"]
    for k, i in enumerate(pick, start=1):
        it = items[i]
        text = it["text"].replace("|", "/").replace("\n", " ")
        lines.append(f"| {k} | {it['id']} | {it['lang']} | {it['label']} | {text} | |")
    (config.ROOT / "eval" / "handcheck.md").write_text("\n".join(lines) + "\n")


if __name__ == "__main__":
    if not PATH.exists():
        print(f"created {len(create())} items")
    write_handcheck()
    print(f"keywords sha256 {KEYWORDS_SHA256}")

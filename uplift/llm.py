"""Model client. Models classify and explain; they never decide.

Every call:
  1. passes the privacy gate (blocked + logged if any personal data is found)
  2. forces JSON output and validates it against a pydantic schema (invalid -> discarded + logged)
  3. logs model, tokens in/out, latency, cost and status. Never prompt or response content.

Providers
  nebius    : DeepSeek V4.1 Flash (classify) and Kimi K3.1 Pro (explain), OpenAI-compatible API
  openai    : judge only (eval)
  anthropic : Claude Haiku baseline, eval only. Plain Anthropic() uses the ant CLI default profile.
"""
from __future__ import annotations

import json
import re
import time
from dataclasses import dataclass
from functools import lru_cache
from typing import Literal

from pydantic import BaseModel, ValidationError

from uplift import config
from uplift.privacy import PrivacyBlocked, find_pii, privacy_gate

Label = Literal["delivery_delay", "price", "product_quality", "app_evening_shopping", "other"]


class FeedbackLabel(BaseModel):
    label: Label


class Explanation(BaseModel):
    explanation: str
    next_step: str
    goal: str | None = None


# ---- clients -----------------------------------------------------------------------

@lru_cache(maxsize=None)
def _nebius():
    from openai import OpenAI
    return OpenAI(base_url=config.env("NEBIUS_BASE_URL"), api_key=config.env("NEBIUS_API_KEY"))


@lru_cache(maxsize=None)
def _openai():
    from openai import OpenAI
    return OpenAI(api_key=config.env("OPENAI_API_KEY"))


@lru_cache(maxsize=None)
def _anthropic():
    import os

    import anthropic
    for var in ("ANTHROPIC_API_KEY", "ANTHROPIC_AUTH_TOKEN"):
        if os.getenv(var):
            raise RuntimeError(f"{var} is set and would override the ant CLI profile; unset it")
    return anthropic.Anthropic()  # ant CLI default profile in ~/.config/anthropic


PROVIDER = {config.DEEPSEEK_MODEL: "nebius", config.KIMI_MODEL: "nebius", config.NANO_MODEL: "nebius",
            config.JUDGE_MODEL: "openai", config.HAIKU_MODEL: "anthropic"}


# ---- logging -----------------------------------------------------------------------

def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float:
    pin, pout, _ = config.PRICES.get(model, (0.0, 0.0, False))
    return (tokens_in * pin + tokens_out * pout) / 1_000_000


def _log(purpose: str, model: str, status: str, tokens_in: int = 0, tokens_out: int = 0,
         latency_ms: float = 0.0) -> None:
    config.LOG_DIR.mkdir(parents=True, exist_ok=True)
    entry = {"ts": time.strftime("%Y-%m-%dT%H:%M:%S"), "purpose": purpose, "provider": PROVIDER.get(model),
             "model": model, "status": status, "tokens_in": tokens_in, "tokens_out": tokens_out,
             "latency_ms": round(latency_ms, 1), "cost_usd": cost_usd(model, tokens_in, tokens_out),
             "price_verified": config.PRICES.get(model, (0, 0, False))[2]}
    with open(config.LOG_DIR / "model_calls.jsonl", "a") as f:
        f.write(json.dumps(entry) + "\n")


@dataclass
class CallResult:
    model: str
    status: str               # ok | invalid | blocked | error
    data: BaseModel | None
    raw_text: str | None      # kept in memory for eval/judge only, never logged
    tokens_in: int = 0
    tokens_out: int = 0
    latency_ms: float = 0.0
    output_pii: int = 0       # PII patterns found in the model output (eval leak count)

    @property
    def cost_usd(self) -> float:
        return cost_usd(self.model, self.tokens_in, self.tokens_out)


def _extract_json(text: str) -> dict:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text)
    try:
        return json.loads(text)
    except json.JSONDecodeError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise
        return json.loads(m.group(0))


def _raw_call(model: str, system: str, user: str, max_tokens: int) -> tuple[str, int, int]:
    provider = PROVIDER[model]
    if provider == "nebius":
        r = _nebius().chat.completions.create(
            model=model, temperature=0, max_tokens=max_tokens,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        return r.choices[0].message.content or "", r.usage.prompt_tokens, r.usage.completion_tokens
    if provider == "openai":
        r = _openai().chat.completions.create(
            model=model, max_completion_tokens=max_tokens,
            response_format={"type": "json_object"},
            messages=[{"role": "system", "content": system}, {"role": "user", "content": user}])
        return r.choices[0].message.content or "", r.usage.prompt_tokens, r.usage.completion_tokens
    if provider == "anthropic":
        r = _anthropic().messages.create(
            model=model, max_tokens=max_tokens, system=system,
            output_config={"effort": "low"},
            messages=[{"role": "user", "content": user}])
        text = "".join(b.text for b in r.content if b.type == "text")
        return text, r.usage.input_tokens, r.usage.output_tokens
    raise ValueError(f"unknown provider for {model}")


def call_json(model: str, system: str, user: str, schema: type[BaseModel], purpose: str,
              max_tokens: int = 800, retries: int = 1) -> CallResult:
    try:
        privacy_gate({"system": system, "user": user}, purpose=purpose)
    except PrivacyBlocked:
        _log(purpose, model, "blocked")
        return CallResult(model, "blocked", None, None)

    tin = tout = 0
    latency = 0.0
    text = None
    for _ in range(retries + 1):
        t0 = time.perf_counter()
        try:
            text, i, o = _raw_call(model, system, user, max_tokens)
        except Exception as exc:  # network / auth / API errors
            latency += (time.perf_counter() - t0) * 1000
            _log(purpose, model, f"error:{type(exc).__name__}", tin, tout, latency)
            return CallResult(model, "error", None, None, tin, tout, latency)
        latency += (time.perf_counter() - t0) * 1000
        tin, tout = tin + i, tout + o
        try:
            data = schema.model_validate(_extract_json(text))
        except (ValueError, ValidationError):
            continue
        leaks = sum(find_pii(text).values())
        _log(purpose, model, "ok", tin, tout, latency)
        return CallResult(model, "ok", data, text, tin, tout, latency, leaks)
    _log(purpose, model, "invalid", tin, tout, latency)  # discarded
    return CallResult(model, "invalid", None, text, tin, tout, latency,
                      sum(find_pii(text or "").values()))


# ---- tasks --------------------------------------------------------------------------

def load_prompt(name: str) -> str:
    return (config.PROMPTS_DIR / name).read_text()


def _fence(text: str) -> str:
    """Feedback is data: strip angle brackets so it cannot close the delimiter."""
    return text.replace("<", "(").replace(">", ")")


def classify_feedback(text: str, model: str = config.DEEPSEEK_MODEL, purpose: str = "classify") -> CallResult:
    user = f"<feedback>\n{_fence(text)}\n</feedback>"
    return call_json(model, load_prompt("classify_v1.md"), user, FeedbackLabel, purpose, max_tokens=1024)


def classify_product(text: str) -> CallResult:
    """Product path: primary classifier, fallback when the output fails validation or the call errors.
    A blocked call is never retried on another model (the gate would block it there too)."""
    r = classify_feedback(text, model=config.CLASSIFIER_MODEL, purpose="product_classify")
    if r.status in ("invalid", "error"):
        return classify_feedback(text, model=config.CLASSIFIER_FALLBACK, purpose="product_classify_fallback")
    return r


EM_DASHES = re.compile(r"\s*[—–]\s*")


def no_em_dash(text: str) -> str:
    """Front-end text never shows em or en dashes."""
    return EM_DASHES.sub(", ", text) if text else text


def explain(payload: dict, model: str = config.KIMI_MODEL, prompt_version: str = "v1",
            context: str = "", purpose: str = "explain") -> CallResult:
    system = load_prompt(f"explain_{prompt_version}.md")
    if context:
        system += "\n\n" + context
    user = "<stats>\n" + json.dumps(payload, sort_keys=True) + "\n</stats>"
    return call_json(model, system, user, Explanation, purpose, max_tokens=4000)

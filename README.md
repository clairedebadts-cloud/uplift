# Uplift

Uplift helps CRM teams decide faster and safer.

1. **Test Optimiser.** Before an A/B test: is it feasible, how many users and days does it need?
   During the test: a daily verdict, **KEEP RUNNING**, **WINNER** or **DEAD END**.
2. **New Segment Alert.** Detects a new or growing customer behaviour and flags when enough users
   share it to justify a new segment or automated journey, per account type (private or business).

**Statistics decide. Models classify and explain. A human approves.** A privacy layer runs first,
so no personal data ever reaches a model. Full details: [docs/PRIVACY.md](docs/PRIVACY.md).

Built for Accel AI Innovate Berlin, Nebius Token Factory track. This repo is the engine; the front
end is built in Lovable and reads from Supabase.

## Architecture

```
                    local machine (raw data never leaves it)
 ┌──────────────────────────────────────────────────────────────────────────────┐
 │ generate_data.py ─> data/raw/crm_export_v2.csv  (read-only, SHA-256 checked)   │
 │        │                                                                      │
 │ pipeline.py: copy to data/work/ ─> privacy.clean() ─> data/clean/  ─> delete   │
 │        │     tokenise card, customer, email, name, business (keyed HMAC)       │
 │        │     address -> city, scrub emails / phones / cards / IBANs in text    │
 │        v                                                                      │
 │ stats.py  (deterministic: sample size, z-test, conditional power, alerts)      │
 │        │                                                                      │
 │        ├── privacy_gate ──> Nemotron Nano (fallback DeepSeek V4.1 Flash):      │
 │        │                    classify scrubbed feedback into 5 themes           │
 │        └── privacy_gate ──> Kimi K3.1 Pro: explain verdicts and alerts,        │
 │                             propose next step and the company goal it supports │
 │        v                                                                      │
 │ publish.py ──(service role key, local only)──> Supabase, aggregates only       │
 └──────────────────────────────────────────────────────────────────────────────┘
                                         │
              Supabase (Frankfurt, EU)   v
 ┌──────────────────────────────────────────────────────────────────────────────┐
 │ tests, test_daily, test_breakdown, alerts, theme_daily, privacy_report,       │
 │ sample_preview (5 masked synthetic rows), company_context, eval_results,      │
 │ decision_log, system_state (stop button), judge_results                       │
 │ RLS: anon reads everything; may only insert decision_log, update              │
 │ alerts.status and system_state.paused / paused_at / paused_by_note            │
 │                                                                               │
 │ Edge function extract-spec: test brief -> privacy check -> DeepSeek V4.1      │
 │ Flash (JSON spec, scope guard) -> sample size and days (same formula as       │
 │ stats.py, parity-tested)                                                      │
 └──────────────────────────────────────────────────────────────────────────────┘
                                         │
                                         v
                              Lovable front end (anon key)
```

| Model (Nebius Token Factory) | Role | Receives |
|---|---|---|
| Nemotron-3-Nano-30B-A3B | product feedback classifier | one scrubbed feedback text |
| DeepSeek V4.1 Flash | classifier fallback; test-brief extraction in `extract-spec` | scrubbed text or the brief |
| Kimi K3.1 Pro | plain-language explanation and proposal | rounded aggregates, verdict, company context |
| Claude Haiku (Anthropic) | eval baseline only, never in the product | synthetic labelled feedback |
| gpt-5.4-mini (OpenAI) | wrote the held-out eval items, eval only | label and language requests |

## Results on the synthetic data (seed 42)

| | Result |
|---|---|
| Test 1, new email template | **WINNER B** on day 7: +23.8% conversion, p = 0.0096 (98% required). Feasibility: 8,625 users per variant, 10 days |
| Test 2, push send time | **DEAD END** on day 4: conditional power 2.2%. B gets more opens (24% vs 18%) but conversion does not move: opens never decide |
| Evening app shopping | Significant from day 10; **ALERT on day 13** for **private** accounts, when 1,237 users share it (1,186 needed for a journey test). Proposal supports goal G3, pending human approval |

## Eval summary

Final results, published to Supabase `eval_results` (key: model, dataset). Full tables, per-language
results and caveats: [eval/results.md](eval/results.md).

Two frozen held-out sets in English, German, French and Italian, written by gpt-5.4-mini for a
requested label; keyword lists frozen before either set existed. Same prompt for every model.
Hand-check: 20 random items per set confirmed by a human, 20/20 on both.

- **heldout_v1:** 200 items (50 per language), clear single-topic feedback.
- **hardset_v1:** 100 items (25 per language): mixed topics, negation, sarcasm, implicit wording,
  code-switching, typos and prompt-injection attempts.

| Method | Accuracy heldout_v1 | Accuracy hardset_v1 | Hard set EN / DE / FR / IT | Cost / 1k (heldout / hard) | Monthly, 50k items (heldout / hard) | Median latency (hard) | Theme detected (heldout / hard) |
|---|---|---|---|---|---|---|---|
| Keyword rules (no AI) | 0.68 | 0.42 | 0.28 / 0.60 / 0.44 / 0.36 | $0 / $0 | $0 / $0 | 0.1 ms | day 10 / **day 11** |
| **Nemotron Nano (product classifier)** | 1.00 | 0.99 | 1.00 / 1.00 / 1.00 / 0.96 | $0.040* / $0.047* | $1.99* / $2.37* | 836 ms | day 10 / day 10 |
| DeepSeek V4.1 Flash (fallback) | 1.00 | 1.00 | 1.00 / 1.00 / 1.00 / 1.00 | $0.137 / $0.161 | $6.85 / $8.03 | 1,110 ms | day 10 / day 10 |
| Kimi K3.1 Pro | 1.00 | 1.00 | 1.00 / 1.00 / 1.00 / 1.00 | $1.49 / $1.71 | $74.39 / $85.59 | 1,025 ms | day 10 / day 10 |
| Claude Haiku (closed baseline, eval only) | 1.00 | 1.00 | 1.00 / 1.00 / 1.00 / 1.00 | $0.045* / $0.047* | $2.27* / $2.35* | 500 ms | day 10 / day 10 |

True labels detect the evening-app theme on day 10 in both sets. PII leaks: 0 for every method,
no failed calls. \*Price not fully verified (Nemotron output price from third-party listings;
Haiku price from Claude Code's built-in reference, not Anthropic's live pricing page). DeepSeek
and Kimi prices verified on Nebius model pages.

What this shows, honestly:
- **Models beat keyword rules clearly**, most of all on new wording and outside English: keywords
  score 0.68 on heldout (0.58 in FR and IT) and 0.42 on the hard set, where they also detect the
  emerging theme a day late.
- **Open models on Nebius match the closed baseline** (Claude Haiku) on both sets.
- **Nemotron Nano is the product classifier:** same accuracy as DeepSeek V4.1 Flash on heldout and
  one miss in 100 on the hard set, at about 30% of the cost. Its one miss was an Italian injection
  item it did not obey; it read the materials praise as product quality. V4.1 Flash takes over
  whenever Nano's output fails validation.
- **Every model resisted the injection attempts** in the hard set (apart from that one misread).
- **Limits:** LLM-written items, near-ceiling scores; the sets separate models from keyword
  rules far better than models from each other.
- Results on the template data are kept separately and are **not representative**.

## Setup

Requirements: [uv](https://github.com/astral-sh/uv), Python 3.12 (`.venv` created with uv), Node 20+
(parity test), a Supabase project, Nebius Token Factory access.

```bash
uv venv --python 3.12 && uv pip sync requirements.txt   # every package pinned with ==
```

`.env` (never committed; loaded by python-dotenv):

```
NEBIUS_API_KEY=...         NEBIUS_BASE_URL=...
SUPABASE_URL=...           SUPABASE_SERVICE_ROLE_KEY=...   # service role used locally only
PSEUDO_SALT=...            OPENAI_API_KEY=...              # OpenAI: eval item generation only
```

Claude Haiku (eval only) uses the `ant` CLI login profile: plain `Anthropic()`, with
`ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` unset.

Supabase:
1. Run `supabase/schema.sql` in the SQL editor.
2. Apply migrations: `npx supabase link --project-ref <ref>` then `npx supabase db push --remote`.
3. Edge function: set secrets `NEBIUS_API_KEY` and `NEBIUS_BASE_URL`
   (`npx supabase secrets set ...` or Dashboard, Edge Functions, Secrets), then
   `npx supabase functions deploy extract-spec`.

## Run

```bash
.venv/bin/pytest -q                                    # 122 tests
.venv/bin/python -m uplift.publish                     # pipeline, stats, models, Supabase
.venv/bin/python -m uplift.publish --no-models         # stats only
.venv/bin/python -m eval.run_eval --dataset heldout    # or --dataset hard; --no-publish
```

Stop button: set `system_state.paused = true` (the front end can). While paused, no model call,
no new alert and no write happen; only `skipped: paused` is logged.

## Repository

| Path | What |
|---|---|
| `uplift/generate_data.py` | synthetic CRM export: 5,000 customers x 14 days, planted signals |
| `uplift/pipeline.py` | privacy pipeline order: read-only raw, work copy, clean output, checksum |
| `uplift/privacy.py` | tokenisation, scrubbing, minimisation, privacy gate |
| `uplift/stats.py` | every decision: sample size, verdicts, conditional power, alerts, breakdowns |
| `uplift/llm.py` | gated model client, JSON schema validation, metadata-only call log |
| `uplift/publish.py` | full pipeline to Supabase; max 3 open alerts; never overwrites a human decision |
| `uplift/keywords.py` | no-AI keyword baseline (frozen) |
| `eval/` | held-out sets, hand-checks, eval runner, results |
| `supabase/` | schema, migrations, `extract-spec` edge function |
| `context/company_context.md` | synthetic company goals, channels and journeys (Kimi prompt context) |
| `docs/PRIVACY.md` | data flow, what each model receives, retention, open items |

## Limitations

- Daily checking at 98% without alpha spending raises the real false-winner rate above 2%.
- Conversion counts sends, not distinct customers; the z-test is somewhat optimistic.
- Business breakdowns are descriptive only; the overall verdict decides.
- The models are not EU-hosted on Nebius (see PRIVACY.md); this is why only scrubbed text and
  aggregates are sent. Nebius data location and retention terms are open items to verify.
- All data is synthetic.

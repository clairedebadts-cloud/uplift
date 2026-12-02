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

Full tables and caveats: [eval/results.md](eval/results.md).

| Method | heldout_v1 (200, EN/DE/FR/IT) | hardset_v1 (100, hard) | Cost / 1k | Monthly, 50k items | Theme detected (hard set) |
|---|---|---|---|---|---|
| Keyword rules (no AI) | 0.68 | 0.42 | $0 | $0 | day 11 |
| Nemotron Nano (product) | 1.00 | 0.99 | $0.05* | $2.37* | day 10 |
| DeepSeek V4.1 Flash | 1.00 | 1.00 | $0.16 | $8.03 | day 10 |
| Kimi K3.1 Pro | 1.00 | 1.00 | $1.71 | $85.59 | day 10 |
| Claude Haiku (closed baseline) | 1.00 | 1.00 | $0.05* | $2.35* | day 10 |

Cost columns from the hard-set run. \*Price not fully verified. PII leaks: 0 for every method.

What this shows, honestly:
- Models beat keyword rules clearly, most of all on new wording and outside English
  (keywords: 0.58 in FR and IT on heldout, 0.42 overall on the hard set).
- The open models on Nebius match the closed baseline on these sets. Nemotron Nano gives the
  same accuracy as DeepSeek V4.1 Flash on heldout (one miss on the hard set) at about a third of
  the cost, so it is the product classifier, with V4.1 Flash as fallback.
- The eval items were written by an LLM with a requested label; 20 items per set were checked by
  a human. All models score near 100%, so these sets do not separate the models well.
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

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

## Multi-tenant product (branch `multi-tenant`)

Any company can sign up, create a workspace, connect its own Klaviyo account (read-only) or upload
a CSV, and see only its own results. The Python pipeline is unchanged at its core; it now runs as
a **worker** per workspace. Privacy details: [docs/PRIVACY.md](docs/PRIVACY.md). Legal items still
open: [docs/LEGAL_TODO.md](docs/LEGAL_TODO.md).

```
 browser (Lovable)  --magic link-->  Supabase Auth
        |  reads own workspace rows (RLS)          Supabase (EU): workspaces, members, aggregates,
        |  Sync now -> request_sync() -> jobs        data_sources, jobs, Vault (salts, Klaviyo keys)
        |  Connect Klaviyo -> connect-klaviyo edge function -> Vault (key never returned)
        v
 worker (local Mac for now; Fly.io Frankfurt prepared)
   claim_job -> pause check -> salt + key from Vault -> temp dir: pull (Klaviyo, GET only) or
   download (CSV) -> privacy pipeline -> stats -> models (privacy gate) -> aggregates with
   workspace_id -> temp dir deleted
```

### Sign up and create a workspace

1. Sign in with an email magic link (enable it in Supabase: Authentication, Providers, Email).
2. Create a workspace: `select create_workspace('Acme CRM');` through the app (RPC). You become its
   owner; a random salt for your workspace is stored in Vault.
3. Add teammates (they sign up first): `add_member(workspace_id, email)`, owner only.

### Connect Klaviyo (read-only)

1. In Klaviyo, create a **private API key** with read-only access to exactly these scopes:
   `accounts:read events:read metrics:read profiles:read`. Do not grant any write
   access. (Scopes of an existing key cannot be edited; create a new key instead.) Klaviyo does not
   let an app read a key's scopes, so Uplift cannot check this for you.
2. In Uplift, paste the key once. The `connect-klaviyo` function checks you own the workspace,
   validates the key with one read-only call (`GET /api/accounts`) and stores it in Vault. From
   then on the app only shows "connected" and the last 4 characters.
3. Click **Sync now** (`request_sync(workspace_id)`) or wait for the daily sync at 03:00 UTC.

What a sync reads: metric names, events of the last 14 days (time and a short list of event
properties) and, for the profiles in those events, only `location.country` (the market) and the
`account_type` and `business_account_id` custom properties. Email, name, city and the rest of the
location are not requested.

Conversion attribution: a Placed Order counts as a conversion of the most recent email the profile
received at or before the order, if the order falls at most **3 calendar days** after the email in
the **workspace's time zone** (default Europe/Berlin; day 0 to day 3 count, day 4 does not). Orders
with no email in their window are counted as channel `web` on their own day. Owners change both
with `set_workspace_settings(workspace_id, 'Europe/Paris', 5)` (0 to 30 days; the 14 analysis days
are local calendar days too). A/B tests come
from the `$variation` property of Received Email events, only when every recipient of a campaign
message has exactly one of exactly two variations; otherwise no test is built and the reason
appears in `data_sources.notes`.

Settings per source (`data_sources.settings`, editable by members): `feedback_metric` (default
"Submitted Feedback"), `feedback_text_property` (default "text"), `metric_integration` (optional,
for accounts with the same metric name from several integrations), `baseline_rate` (0.04) and
`min_uplift` (0.25) used to size each test.

### Upload a CSV instead

Call `enable_csv_source(workspace_id)`, then upload a file to the private `uploads` bucket at
`<workspace_id>/<any name>.csv` and click Sync now. The file must have exactly these columns, in this
order: `customer_id, email, full_name, street_address, city, country, card_id, account_type,
business_account_id, signup_date, day, channel, opens, clicks, purchases, revenue, purchase_hour,
test_1_variant, test_2_variant, feedback_text, feedback_label` (`day` 1 to 14; `channel` email,
push, app or web; `test_1_variant` is an email A/B test, `test_2_variant` a push A/B test; empty
cells are fine). The worker deletes the upload after the run.

### Run the worker (locally, for now)

```bash
.venv/bin/python -m uplift.worker          # polls the jobs table every 20 s
.venv/bin/python -m uplift.worker --once   # one job, then exit
```

It uses `SUPABASE_URL` and `SUPABASE_SERVICE_ROLE_KEY` (service role, server side only) and the
Nebius keys from `.env`.

### Moving the worker to Fly.io (prepared, not deployed)

```bash
fly launch --no-deploy --copy-config        # uses fly.toml: app uplift-worker, region fra
fly secrets set SUPABASE_URL=... SUPABASE_SERVICE_ROLE_KEY=... NEBIUS_API_KEY=... NEBIUS_BASE_URL=...
fly deploy
fly scale count 1 --process-group worker    # exactly one always-on worker
```

Secrets go only into Fly's secret store (encrypted, injected as environment variables), never into
the image or `fly.toml`. Then stop the local worker and update the sub-processor list in
docs/PRIVACY.md. The worker needs no public port. Fly's price for a 512 MB shared machine was about
USD 3.70/month in its cheapest region when checked on 2026-12-03; the Frankfurt price was not listed.

### End-to-end with your own Klaviyo test account

1. Seed (one-off, writes synthetic data to **your test account only**; uses
   `KLAVIYO_API_KEY_SEED` with `events:write`, `profiles:write` and `accounts:read`):
   `.venv/bin/python scripts/seed_klaviyo.py --i-confirm-test-account --customers 300`
2. Check what Klaviyo returns (read-only, prints key names and counts only; uses
   `KLAVIYO_API_KEY_READONLY`): `.venv/bin/python scripts/probe_klaviyo.py`
3. Create a workspace, connect the read-only key, click Sync now, run the worker.

### Klaviyo OAuth (phase 2, not built)

A "Connect with Klaviyo" button needs a registered Klaviyo OAuth app: created by an owner, admin or
manager of a Klaviyo account; PKCE with S256 for every client; redirect URIs that match the app's
allowlist exactly, and support for installs started from klaviyo.com; access tokens of about one hour
and refresh tokens revoked after 90 days unused (a refresh job is needed); the smallest scope set
(apps asking for more are rejected in review); a Marketplace listing needs 5 active installs.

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
SUPABASE_URL=...           SUPABASE_SERVICE_ROLE_KEY=...   # service role: worker and local only
PSEUDO_SALT=...            OPENAI_API_KEY=...              # OpenAI: eval item generation only
# staging project for the live tenant-isolation tests (never production)
SUPABASE_TEST_URL=...      SUPABASE_TEST_ANON_KEY=...
SUPABASE_TEST_SERVICE_ROLE_KEY=...   SUPABASE_TEST_DB_URL=...   # Postgres connection string
# your own Klaviyo test account (scripts only)
KLAVIYO_API_KEY_SEED=...   KLAVIYO_API_KEY_READONLY=...
```

Claude Haiku (eval only) uses the `ant` CLI login profile: plain `Anthropic()`, with
`ANTHROPIC_API_KEY` and `ANTHROPIC_AUTH_TOKEN` unset.

Supabase:
1. Run `supabase/schema.sql` in the SQL editor.
2. Apply migrations: `npx supabase link --project-ref <ref>` then `npx supabase db push --remote`.
   Migrations 20261203* make Uplift multi-tenant. **Test them on staging first**:
   `.venv/bin/python scripts/apply_migrations.py` applies schema and migrations to the staging
   project only (`SUPABASE_TEST_DB_URL`), then `.venv/bin/pytest -m live` runs the isolation tests.
   After the production migration the Demo is read-only, so the Lovable app's anonymous Approve and
   Pause buttons stop working until sign-in is added. The front end must select explicit columns
   from `data_sources` (`select=*` is refused because the Vault reference column is not readable).
3. Edge functions: set secrets `NEBIUS_API_KEY` and `NEBIUS_BASE_URL`
   (`npx supabase secrets set ...` or Dashboard, Edge Functions, Secrets), then
   `npx supabase functions deploy extract-spec` and `npx supabase functions deploy connect-klaviyo`.

## Run

```bash
.venv/bin/pytest -q                                    # 197 offline tests; 35 live tests skip without staging env
.venv/bin/pytest -q -m live                            # tenant isolation, Vault, jobs on staging
.venv/bin/python -m uplift.publish                     # pipeline, stats, models, Supabase
.venv/bin/python -m uplift.publish --no-models         # stats only
.venv/bin/python -m eval.run_eval --dataset heldout    # or --dataset hard; --no-publish
```

Stop button: set `system_state.paused = true` for a workspace (members can; one row per workspace). While paused, no model call,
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
| `uplift/tenancy.py` | `WorkspaceWriter`: every service-role write scoped to one workspace |
| `uplift/sources/klaviyo.py` | read-only Klaviyo adapter: allowlisted fields, pagination, 429 backoff |
| `uplift/sources/csv_upload.py` | CSV upload validation |
| `uplift/worker.py` | per-workspace job runner (local now; Dockerfile and fly.toml prepared) |
| `supabase/functions/connect-klaviyo/` | stores a Klaviyo key in Vault; returns only connected + last 4 |
| `scripts/` | staging migrations, Klaviyo seed (test account) and read-only probe |
| `docs/LEGAL_TODO.md` | what a lawyer must review before real customer data |

## Limitations

- Multi-tenant (Klaviyo): conversion is a Placed Order within the workspace's attribution window
  (default 3 days, workspace time zone), credited to the day the email was received, so the last
  days of the window are still filling up (their conversions can still arrive). At most two A/B
  tests per workspace are analysed (the export has two test slots); A/B variants rely on
  `$variation`, not yet confirmed on a live account; orders with no email in their window count as
  channel `web`.
- Country is pulled and stored in the canonical export, but verdict breakdowns and segment alerts
  are still split by account type only; per-market breakdowns need a change in `stats.py` and in
  the `test_breakdown` and `alerts` tables (not built yet). Klaviyo stores country as free text, so
  "Germany" and "DE" would be two markets until values are normalised.
- The worker runs on a developer's Mac until it is moved to a cloud host (LEGAL_TODO.md).

- Daily checking at 98% without alpha spending raises the real false-winner rate above 2%.
- Conversion counts sends, not distinct customers; the z-test is somewhat optimistic.
- Business breakdowns are descriptive only; the overall verdict decides.
- The models are not EU-hosted on Nebius (see PRIVACY.md); this is why only scrubbed text and
  aggregates are sent. Nebius data location and retention terms are open items to verify.
- All data is synthetic.

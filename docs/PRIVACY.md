# Uplift: privacy and responsible AI

All customer data in this project is synthetic (seed 42). The design is written as if it were real
customer data, because that is how a CRM team would use it.

## Principles

1. **Stats decide, models explain, a human approves.** Every verdict (KEEP RUNNING, WINNER, DEAD END)
   and every segment alert comes from deterministic Python (`uplift/stats.py`). Models only classify
   feedback and explain decisions that are already made. A human approves or rejects every segment
   or journey (`alerts.status`, `decision_log`). Nothing is ever sent to customers automatically.
2. **Data minimisation.** Only the fields the analysis needs are kept.
3. **Raw data stays local.** Only cleaned aggregates and 5 labelled synthetic preview rows reach Supabase.
4. **Models never see personal data.** Pseudonymised data is still personal data under GDPR, so
   models receive only scrubbed feedback text and aggregate numbers, never customer tokens or IDs.

## Data flow

```
generate_data.py  ->  data/raw/crm_export.csv   (local only, gitignored, never committed)
        |
privacy.clean()      rules only, no AI
        |   card_id ............ keyed HMAC-SHA256 card token (ctok_), raw number dropped
        |   customer_id ........ keyed HMAC-SHA256 token (tok_)
        |   business_account_id  keyed HMAC-SHA256 token (btok_); account_type stays readable
        |   email, full_name ... keyed HMAC-SHA256 tokens, then dropped by minimise()
        |   street_address ..... reduced to city
        |   feedback_text ...... emails, phone numbers, card numbers, IBANs replaced by placeholders
        v
privacy.minimise()   keeps: customer_token, card_token, city, country, signup_date, day, channel, opens, clicks,
        |            purchases, revenue, purchase_hour, test variants, feedback_text (scrubbed)
        v
stats.py  ->  verdicts, alerts, theme counts (aggregates)
        |
        |---> privacy_gate() ---> model call (scrubbed text or aggregates only)
        v
publish.py  ->  Supabase (EU, Frankfurt): aggregates only
```

`privacy_report` in Supabase lists, per field, how many raw values were replaced and how
(tokenised, reduced to city, scrubbed) on every run.

## Processing order (uplift/pipeline.py)

1. The raw export (`data/raw/crm_export_v2.csv`) is read-only: never modified, moved or
   overwritten. Its SHA-256 checksum is recorded before processing.
2. It is copied to `data/work/`; all tokenisation and scrubbing run on the copy only.
3. The clean, minimised output is written to `data/clean/`. Only aggregates and the 5 masked
   preview rows go to Supabase.
4. The raw checksum is verified unchanged, then the working copy is deleted (also when a step fails).
   If the checksum changed, the run stops and nothing is published.
5. Each step (checksum recorded, copied, tokenised, scrubbed, clean written, checksum verified,
   working copy deleted) is logged to `logs/privacy_pipeline.jsonl` with counts only.

`data/raw/`, `data/work/` and `data/clean/` are gitignored, and a git hook blocks staging them.
A test checks that the raw file is byte-identical after a full run.

## Card data

- `card_id` is not dropped: it is replaced at ingestion by a keyed HMAC-SHA256 token, keyed with
  `PSEUDO_SALT`. The same is done for email, full name and customer ID.
- Plain, unkeyed hashes are not allowed: there are few enough card numbers (and guessable emails)
  that an unkeyed hash can be reversed by hashing every candidate. Without the key, the token
  cannot be recomputed.
- The same card always gives the same token (spaces and dashes are ignored), so shared cards
  across customers and payment-method changes stay detectable.
- Raw card numbers never leave the local pipeline. The only card data in Supabase is the masked
  form (for example `4970 •••• •••• 0012`) in the 5 labelled synthetic preview rows.
- Business accounts (about 10% of customers, 1 to 5 users each) often share one company card. The
  shared card gives one card token for all users of that business, so this stays visible in the
  data. Uplift does not build fraud detection.
- Card tokens (`ctok_...`), business tokens (`btok_...`), customer tokens (`tok_...`) and raw
  business IDs are blocked by the privacy gate before
  any model call, like raw card numbers.
- **In production, Uplift ingests the payment provider's card fingerprint, never card numbers
  (PCI DSS).** The synthetic export contains card numbers only to show that they are handled safely.

## What each model receives

| Model | Where | Purpose | Receives | Never receives |
|---|---|---|---|---|
| DeepSeek V4.1 Flash (Nebius) | product | classify feedback into 5 labels | one scrubbed feedback text, inside `<feedback>` delimiters | names, emails, phones, addresses, card numbers or card tokens, customer tokens, IDs |
| Kimi K3.1 Pro (Nebius) | product | explain verdicts and alerts, propose next step | rounded aggregate numbers and the verdict, synthetic company context, last 20 human decisions (reasons scrubbed) | any row-level data, tokens, IDs |
| DeepSeek V4.1 Flash (Nebius), extract-spec | product | turn a plain-language test brief into a JSON spec | the brief typed by a CRM manager | customer data |
| Claude Haiku (Anthropic) | eval only | baseline for the classification eval | the same scrubbed, synthetic, labelled feedback as the other models | anything from the product path |
| GPT judge (OpenAI) | eval only | grade explanations against a rubric | the stats JSON and the generated text | customer data |

## Privacy gate

`uplift.privacy.privacy_gate` runs before every model call. If it finds an email, phone number, card
number, IBAN, card token, customer token or customer ID anywhere in the input, the call is blocked and the block
is logged with the pattern type and count only, never the content (`logs/privacy_gate.jsonl`).
Tests: `tests/test_privacy.py`, `tests/test_llm.py`.

## Prompt injection

Feedback text is data, never instructions. It is wrapped in delimiters and angle brackets are
neutralised so it cannot close them. Output is forced to JSON and validated against a schema;
labels outside the five allowed ones are rejected (one retry, then discarded and logged).
The synthetic data includes injection attempts ("Ignore all previous instructions...").

## Logging

Per model call: model, provider, tokens in and out, latency, cost, status. Never prompt or response
content. No credentials are written anywhere; `.env` is gitignored and denied to Claude Code.

## Guardrails

- Scope: test feasibility, test verdicts, segment alerts. Anything else is rejected.
- Allowed metrics: conversion, revenue per user, repeat purchase. Opens never decide.
- At most 3 open (pending) alerts at a time.
- Stop button: `system_state.paused`. When paused, no model call, no new alert, no write except
  the log line "skipped: paused". If the state cannot be read, the pipeline treats it as paused.

## Model hosting

Supabase runs in Frankfurt (EU). The Nebius Token Factory catalog lists **DeepSeek V4.1 Flash in
region us-north1** and **Kimi K3.1 Pro as Global**, so the models are **not EU-hosted**. This is why
only scrubbed text and aggregates are ever sent to them, and why the privacy gate blocks any call that
contains personal data.

## Multi-tenant product: Uplift as a data processor

When a company connects its own Klaviyo account or uploads a CSV, that company is the data
controller for its customers' data and Uplift acts as its data processor: Uplift processes the
data only to produce that company's test verdicts and segment alerts. The contracts that make
this formal (DPA, privacy policy, sub-processor list) are not written yet; see
[LEGAL_TODO.md](LEGAL_TODO.md). **No real customer data may be connected before they are.**

### Tenant isolation

- Every company works in its own **workspace**. Every data table in Supabase has `workspace_id`,
  and row level security lets a signed-in user read only rows of workspaces they are a member of.
- The only writes a user can make are the narrow ones from before, per workspace: approve or reject
  an alert (`record_decision`), pause or resume the workspace, request a sync, change source settings.
- The worker writes with the service role through `WorkspaceWriter`, which puts the job's
  `workspace_id` on every row and every conflict key and refuses rows of another workspace.
- The **Demo** workspace holds the synthetic data and is read-only for everyone, anonymous
  visitors included.
- Live tests on a separate staging project sign in two users and check that user A cannot read,
  update or insert anything in user B's workspace (`tests/test_*_live.py`).

### What is pulled from Klaviyo (read-only)

Only GET requests, with sparse fieldsets from `config.KLAVIYO_FIELDS` (revision 2026-10-15).
A test fails if any request asks for another field.

| Klaviyo resource | Fields requested | Kept after parsing | Why |
|---|---|---|---|
| Metrics | `name`, `integration` | metric id per name | find Received/Opened/Clicked Email, Placed Order, feedback metric |
| Events (analysis window only) | `datetime`, `event_properties` | `$message`, `$variation`, `$value`, `Campaign Name`, feedback text key | sends, opens, clicks, orders, A/B variant, feedback |
| Profiles (only those in the window's events) | `properties`, `location.country` | `account_type`, `business_account_id`, country | private vs business segment, market |

- **Not requested at all:** email, name, phone, address, city and the rest of the location, and
  any predictive or subscription field. The analysis never uses them.
- Klaviyo returns every custom profile property in `properties` (there is no per-key field
  selection). Uplift drops every key except the two above in memory while parsing each page,
  before anything is written to disk.
- `card_id` is always empty for Klaviyo sources: Klaviyo holds no card data.
- `data_sources.fields_pulled` records exactly which fields the last pull requested.

### CSV uploads

- A member uploads a file to the private `uploads` bucket, into the workspace's own folder. Users
  can upload but never read, list or download uploads.
- The file must have exactly the documented export columns; extra columns are refused.
- The worker downloads the file into its temporary run directory and deletes it from storage after
  the run, also when the run fails.

### Per-workspace salt

Every workspace gets its own random 32-byte salt when it is created, stored in Supabase Vault
(never in a table). All tokens (`tok_`, `ctok_`, `btok_`) are keyed with the workspace's salt, so
the same email or card gives unrelated tokens in two companies and tokens cannot be joined across
companies. The Demo keeps the local `PSEUDO_SALT`.

### Klaviyo keys

- The key is sent once to the `connect-klaviyo` edge function, which checks the caller owns the
  workspace, validates the key with one read-only call (`GET /api/accounts`), and stores it in
  Supabase Vault.
- The app can only ever see `connected` and the last 4 characters. The Vault reference column is
  not selectable by users, and only the service role can read the key (`get_workspace_secrets`).
- Keys are never logged and never part of an error message.
- Klaviyo has no endpoint that lists a key's scopes, so Uplift cannot prove a key is read-only.
  The README asks for a private key with read-only scopes only, and Uplift itself only sends GET
  requests.

### Raw data during a run

The worker keeps raw data only in a private temporary directory (mode 0700) for the length of one
run: pull or download, record the checksum, copy, tokenise, scrub, aggregate, publish aggregates,
verify the checksum, delete. The directory is deleted on success and on failure, and the worker
checks that it is gone. Nothing raw, tokenised or row-level is ever stored in Supabase. Customer
workspaces get no `sample_preview` rows (those 5 rows exist only in the Demo and are synthetic).
The feedback classification cache is in memory per run for customer workspaces.

### Pause and human approval

The pause switch and human approval work per workspace. A paused workspace's jobs are skipped:
no pull, no model call, no write. Pause is checked at the start of a job, before any model call and
right before writing. The privacy gate still sits in front of every model call, and now also
blocks Klaviyo profile ids.

### Retention and deletion per workspace

- Raw data: none kept (temporary run directory, deleted after every run). CSV uploads: deleted
  after the run.
- Aggregates: kept in Supabase until the workspace is deleted.
- `delete_workspace` (owner only) deletes the workspace and, by cascade, every row of every table
  for it. Database triggers delete its salt and Klaviyo key from Vault whenever a workspace or data
  source row is deleted, by any path (tested on staging). Uploads still in storage (only if a run never
  happened) must be removed with the storage API; see LEGAL_TODO.md.
- `disconnect_klaviyo` deletes the key from Vault.
- Worker logs (stdout) and `logs/privacy_pipeline.jsonl` hold ids, counts and error categories only.

### Sub-processors

| Sub-processor | What it does | Data it sees | Location |
|---|---|---|---|
| Supabase | auth, database, Vault, storage, edge functions | aggregates, workspace membership, user emails (auth), Klaviyo keys and salts (Vault), CSV uploads (until processed) | production project in Frankfurt (EU), per `supabase/schema.sql`; the staging project's region is set by whoever creates it |
| Worker host | runs the pipeline | raw data during a run (temporary) | **currently the developer's Mac** (local worker); prepared for Fly.io region `fra` (Frankfurt), not deployed |
| Nebius Token Factory | classifies scrubbed feedback, writes explanations | scrubbed feedback text and aggregates only, never ids or tokens | not EU-hosted per the catalog (see Model hosting); retention terms unverified |
| Klaviyo | the customer's own CRM, the data source | (source, not a recipient) | chosen by the customer |

## Retention

- Raw synthetic data: local only, `data/raw/`, gitignored. Delete after the demo.
- Supabase: aggregates only. Delete the project data after the demo.
- Local logs (`logs/`) and the classification cache (`data/cache/`) contain no personal data;
  delete after the demo.
- Customer workspaces: see "Retention and deletion per workspace" above.

## Statistical limitations (stated honestly)

- The verdict is re-checked daily at 98% without alpha spending. Repeated looks raise the real
  false-winner rate above 2%. The 98% threshold limits this but does not remove it.
- Conversion is counted per message sent; the same customers receive messages on several days,
  so the z-test treats correlated sends as independent and is somewhat optimistic.
- Behaviour alerts use a Bonferroni correction across behaviours, not across evaluation days.

## Open items to verify (not claimed)

- Nebius Token Factory: exact data processing location per model, and prompt and response
  retention terms (whether inputs are stored or used for training).
- OpenAI API and Anthropic API: data retention terms for the eval and judge calls (only synthetic
  data is sent there).
- A data processing agreement with each provider before any real customer data is used.
- Klaviyo: whether `$message` and `$variation` are present on Received Email events in real
  accounts (the probe script checks this; until confirmed, a campaign without them gets no test).

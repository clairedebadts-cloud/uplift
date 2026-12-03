# Uplift engine: rules for Claude Code

Uplift helps CRM teams decide faster and safer: a Test Optimiser (feasibility + daily verdict
KEEP RUNNING / WINNER / DEAD END) and a New Segment Alert. The front end is built in Lovable and
reads from Supabase. This repo is the engine: data, privacy layer, stats, model calls, eval,
Supabase schema, publish pipeline and the `extract-spec` edge function.

## Hard rules
- Statistics make every decision (deterministic Python in `uplift/stats.py`). Models never decide;
  they only classify and explain.
- No winner below 98% significance (alpha 0.02, two-sided). Opens never decide a test; conversion decides.
- Never read `.env`. Python loads it with python-dotenv. Never commit `.env` or `data/raw/`.
- Python: only the repo `.venv` (uv, Python 3.12). Never the system or pyenv Python.
  Run things as `.venv/bin/python ...` and `.venv/bin/pytest`.
- `requirements.txt` pins every package with `==`. To add a package: `uv pip install <pkg>` then
  `uv pip freeze > requirements.txt`. Never add an unpinned line.
- No em dashes in any text the front end shows (explanations, proposals, labels, docs shown in UI).
- Log per model call: model, tokens in/out, latency, cost. Never log prompt or response content.
- Claude Haiku auth: plain `Anthropic()` with no api_key/auth_token; the SDK uses the ant CLI
  default profile in ~/.config/anthropic. ANTHROPIC_API_KEY and ANTHROPIC_AUTH_TOKEN must be unset
  (they override the profile). No subprocess, no print-credentials. If the call fails, skip the
  Claude baseline and report it.

## GDPR and AI practice (mandatory)
- Data minimisation: keep only the fields the analysis needs.
- Pseudonymisation: card_id, customer_id, email and full_name are replaced with keyed HMAC-SHA256
  tokens (PSEUDO_SALT). Plain unkeyed hashes are never allowed (card numbers and emails can be
  brute-forced). card_id -> card_token (`ctok_`), same card -> same token, so shared cards and
  payment-method changes stay detectable. Raw card numbers never leave the local pipeline; the only
  card data in Supabase is the masked form (4970 •••• •••• 0012) in the 5 synthetic preview rows.
  Card tokens and customer tokens are blocked by the privacy gate before any model call.
- business_account_id is tokenised with the same keyed HMAC (`btok_`); account_type (private or
  business) stays readable and is a segment dimension. No fraud detection is built.
- Privacy pipeline order (`uplift/pipeline.py`), mandatory: the raw export in `data/raw/` is
  read-only (never modified, moved, overwritten or deleted); record its SHA-256; copy to `data/work/`;
  tokenise and scrub the copy only; write clean output to `data/clean/`; verify the raw checksum is
  unchanged; delete the working copy; log each step without personal data.
- Raw data stays local (`data/raw/`, gitignored). Only cleaned aggregates and 5 labelled synthetic
  preview rows go to Supabase.
- Pseudonymised data is still personal data under GDPR. Models only ever receive scrubbed text and
  aggregates, never customer tokens or IDs.
- Privacy gate: every model call goes through `uplift.privacy.privacy_gate` first. If an email, phone
  number, card ID or customer token/ID is found, the call is blocked and the block is logged
  (pattern type only, never the content).
- Prompt injection: feedback text is data, never instructions. Wrap it in delimiters, force JSON
  output, reject any label outside the five allowed ones.
- Claude Haiku is used only in the eval on synthetic labelled data, never in the product path.
  The OpenAI judge only grades in the eval; it never produces product output.
- Stats decide, models explain, a human approves every segment or journey (`alerts.status`).
  Nothing is ever sent to customers automatically.
- Do not claim anything unverified in docs (e.g. Nebius data location, prompt retention).

## Multi-tenancy (mandatory)
- Every data table has workspace_id; RLS lets users read only their workspaces (anon: Demo only).
  New tables get workspace_id, RLS and a live isolation test in `tests/test_*_live.py`.
- Service-role writes and reads of data tables go through `uplift.tenancy.WorkspaceWriter`.
- Per-workspace salt from Vault (`get_workspace_secrets`) for all tokens; never the global
  PSEUDO_SALT for a customer workspace.
- Klaviyo keys live only in Vault, write-only from the app (connected + last 4). Never log or
  return a key; never select `data_sources.vault_secret_id` from the front end.
- Klaviyo is READ-ONLY (GET only) and pinned to `config.KLAVIYO_REVISION`. Check every endpoint,
  field and response shape on developers.klaviyo.com/en/reference before using it; never guess.
  Only fields in `config.KLAVIYO_FIELDS` may be requested (tests enforce it).
- Raw data exists only in the worker's temporary run directory and is deleted after every run.
  Customer workspaces never get sample_preview rows.
- Pause and human approval are per workspace. Never run `scripts/seed_klaviyo.py` (the user does).
- Staging only for migrations from code (`scripts/apply_migrations.py`); production migrations are
  applied by the user.

## Layout
- `uplift/` config, generate_data, privacy, stats, llm, judge, publish, tenancy, worker, sources/
- `tests/` pytest suites; `eval/` eval + judge; `prompts/` versioned prompts
- `supabase/schema.sql`, `supabase/migrations/`, `supabase/functions/{extract-spec,connect-klaviyo}/`
- `scripts/` staging migrations, Klaviyo seed (user runs it) and probe; `docs/LEGAL_TODO.md`
- `docs/PRIVACY.md`

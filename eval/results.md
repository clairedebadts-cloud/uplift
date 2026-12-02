# Eval results

## Held-out multilingual set (heldout_v1), published to `eval_results`

200 items, EN/DE/FR/IT x 5 labels x 10, written by gpt-5.4-mini on request per label, no personal
data, frozen in `eval/heldout_v1.jsonl`. Keyword lists were frozen before the set existed
(sha256 `7690f8eb...c8788`, unchanged since commit efd6533). Same prompt for every model.

Hand-check: 20 random items (`eval/handcheck.md`) checked by a human; 20/20 labels correct
(#14 and #17 borderline but defensible).

| Method | Accuracy | Macro F1 | EN | DE | FR | IT | Cost / 1k | Monthly, 50k items | Median latency | First detection day | PII leaks |
|---|---|---|---|---|---|---|---|---|---|---|---|
| Keyword rules (no AI) | 0.68 | 0.69 | 0.86 | 0.70 | 0.58 | 0.58 | $0 | $0 | <0.1 ms | 10 | 0 |
| DeepSeek V4.1 Flash | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | $0.14 | $6.85 | 750 ms | 10 | 0 |
| Kimi K3.1 Pro | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | $1.49 | $74.39 | 1,219 ms | 10 | 0 |
| Claude Haiku (eval only) | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | $0.05* | $2.27* | 487 ms | 10 | 0 |
| Nemotron-3-Nano-30B-A3B | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | 1.00 | $0.04* | $1.99* | 823 ms | 10 | 0 |

Ground-truth first detection day: 10. \*Price unverified (see below).

**Product classifier:** Nemotron-3-Nano-30B-A3B (`nvidia/NVIDIA-Nemotron-3-Nano-30B-A3B`) matched
DeepSeek V4.1 Flash on accuracy in every language at about 3.4x lower cost, so it is now the
product classifier; V4.1 Flash is the fallback when Nano's output fails validation or the call
errors. Given the ceiling effect below and the unverified Nano price, this choice should be
re-checked on harder data. DeepSeek-V4-Flash-0731 was requested but is not served by Nebius
(GET /models, 2026-12-02), so it was not evaluated.

### Caveats

- **Ceiling effect.** The items were written by an LLM, one clear topic each. All three models
  score 100%, so this set does not separate the models; it separates models from keyword rules.
- **Keyword rules do not generalise.** 0.93 on the template data versus 0.68 here (0.58 in FR and
  IT). The lists were tuned on templates they had seen; the held-out wording is new.
- **Detection day does not separate methods** on this set: every method, including the keyword
  rules, flags the evening-app theme on day 10, the same day as the true labels.
- **Labels are the requested topic**, not independent annotation; the 20-item hand-check found no
  errors, but the remaining 180 were not checked by a human.
- **Days are assigned** with a fixed seed (evening theme growing from day 8), not observed.

### Prices

- DeepSeek V4.1 Flash ($0.30 / $1.20 per 1M) and Kimi K3.1 Pro ($2.00 / $10.00; cached input not
  tracked, so cost is slightly overstated): verified on Nebius model pages, 2026-12-02.
- Nemotron-3-Nano-30B-A3B ($0.06 / $0.24 per 1M): input price confirmed on Nebius's Nemotron page;
  output price from third-party listings of Nebius pricing, **not confirmed** by Nebius.
- Claude Haiku ($0.10 / $0.50 per 1M): taken from the Claude API model table in Claude Code's
  built-in reference (cached 2026-11-03), **not verified** on Anthropic's live pricing page.

## Template data (not representative, not published)

`results_template_not_representative.csv`: 200 items drawn from 301 product feedback rows built
from only 94 template texts, and keyword lists written after seeing them. Keyword 0.93, DeepSeek
1.00, Kimi 0.97 (10 Nebius HTTP 500 errors counted as wrong), Haiku 1.00. Kept for reference only.

# Uplift: 3-minute demo script

Speaking pace: about 140 words per minute. Every number below is from the published Supabase data
(seed 42) or `eval/results.md`. Screen names are generic; match them to the Lovable app.

---

## 0:00 to 0:20 | The problem

**Show:** title screen, "Uplift: decide faster, decide safer".

**Say:**
"CRM teams run A/B tests every week. Most are too small to ever give an answer, some get stopped
on a lucky day, and many are judged on opens instead of purchases. Meanwhile new customer
behaviour shows up in the data weeks before anyone builds a journey for it. Uplift fixes both,
without sending customer data to a model."

## 0:20 to 0:50 | Test Optimiser, before the test

**Show:** the test brief box. Paste:
> Test a new subject line for the welcome email to new customers. We want at least 15% more
> purchases. Current conversion is about 4%.

**Say:**
"A CRM manager types a test idea in plain words. DeepSeek on Nebius turns it into a spec:
segment, metric, variants, minimum uplift. Then plain statistics take over: 22,943 users per
variant, 26 days. Not feasible in a two-week window. That test would have burned a month and
answered nothing. Uplift says so before it starts."

*(Out-of-scope request returns "outside Uplift's scope"; a brief with an email address is
rejected before any model sees it. Show only if asked.)*

## 0:50 to 1:25 | Test Optimiser, during the test

**Show:** Test 1, new email template, daily timeline to day 7.

**Say:**
"During a test, Uplift gives one verdict per day. Test 1: day 7, WINNER, variant B converts
23.8% better, p below 0.01. We only call a winner at 98% significance, and only on conversion."

**Show:** Test 2, push send time.

**Say:**
"Test 2 is the trap. Variant B gets more opens, 24% versus 18%. Most teams would ship it. But
purchases do not move, and conditional power is 2%. Uplift calls DEAD END on day 4, ten days of
traffic saved. Opens never decide. Every verdict comes with a plain-language explanation from
Kimi that repeats the numbers and names the company goal it supports. Statistics decide,
the model only explains."

## 1:25 to 1:55 | New Segment Alert

**Show:** the alert card: evening app shopping, private accounts, day 13, status pending.

**Say:**
"From day 8, a group of customers starts buying in the app between 8 and 11 at night, and the
feedback says the same thing. It is significant from day 10, but Uplift waits: on day 13, 1,237
users share it, enough to test a journey against a holdout. It proposes an evening in-app offer,
linked to our goal of growing app revenue. Nothing is sent. A human approves or rejects, and the
reason is logged."

**Show:** click Approve (or Reject with a reason).

## 1:55 to 2:30 | Measurable model advantage and Token Factory

**Show:** eval table (eval_results).

**Say:**
"We measured it. On 300 held-out feedback messages in English, German, French and Italian,
including a hard set with sarcasm, mixed topics and prompt-injection attempts, keyword rules
score 68%, then 42% on the hard set, and spot the trend a day late. The open models on Nebius
score 99 to 100%, the same as the closed Claude Haiku baseline. We then picked Nemotron Nano as
our classifier: same accuracy as DeepSeek V4.1 Flash at a third of the cost, about 2 dollars a
month for 50,000 messages, with V4.1 Flash as automatic fallback. Kimi writes the explanations.
Three Token Factory models, each where it fits."

## 2:30 to 2:55 | Responsible by design

**Show:** privacy report and the masked preview row (card shown as `4970 •••• •••• 0012`).

**Say:**
"Privacy runs first. The raw export is never touched; a copy is tokenised with a keyed hash and
scrubbed, then deleted. Card numbers, emails and customer IDs never reach a model: a gate blocks
the call if any slip through. Only aggregates go to Supabase in Frankfurt. And there is a stop
button: one switch, and no model is called and nothing is written."

**Show:** toggle Pause on, then off.

## 2:55 to 3:00 | Close

**Say:**
"Uplift: statistics decide, open models explain, humans approve. Faster decisions, no personal
data in any prompt."

---

## Backup and honest answers for Q&A

- **If the live brief call is slow or fails:** show the result already in the app or this
  answer: 22,943 users per variant, 26 days, not feasible in 14.
- **"Is the data real?"** No, synthetic: 5,000 customers over 14 days with planted signals,
  including 10% business accounts that share company cards.
- **"Why do all models score 100%?"** The eval items were written by an LLM and hand-checked
  (20 of 20 per set). They separate models from keyword rules clearly, models from each other
  only a little. We say that in the results.
- **"Where does Nebius run the models?"** The catalog lists them outside the EU, which is
  exactly why only scrubbed text and aggregates are sent. Data location and retention terms are
  open items we have not verified.
- **"Peeking?"** Daily checks raise the real false-winner rate above 2%; the 98% threshold
  limits it. Alpha spending is the next step.
- **Prices:** DeepSeek and Kimi verified on Nebius pages; Nemotron output price and Haiku price
  not fully verified.

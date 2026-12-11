# Week 10 writeup: Gateway, Routing and Cost

Berke Eren Akçay. Gateway: LiteLLM 1.113 in `gateway_app.py`. Provider: Google Gemini
through a free AI Studio key, set in `.env` and never committed (`.env.example` lists the
names). Raw data: [`results/runs.csv`](results/runs.csv), table:
[`results/summary.md`](results/summary.md), fallback run:
[`results/fallback-demo.txt`](results/fallback-demo.txt).

## 1. Routing and fallback config

| Setting | Value | Why |
| --- | --- | --- |
| `EASY_MODEL` | `gemini/gemini-3.5-flash-lite` ($0.30 in / $2.50 out per 1M tokens) | One-word sentiment needs no reasoning |
| `HARD_MODEL` | `gemini/gemini-3.5-flash` ($1.50 / $9.00) | Bug explanations need reasoning; 5x the input price of the easy model |
| `FALLBACK_MODEL` | `gemini/gemini-3.6-flash` ($0.75 / $3.75) | A different model, so a quota or outage on one model does not take both down |
| `MODEL_TIMEOUT_S` | 60 | A hung call counts as a failure and falls back |

Rules, all in two functions:

- `route(task, prompt)`: `"easy"` goes to `EASY_MODEL`, `"hard"` to `HARD_MODEL`; any other
  task raises `ValueError` instead of silently picking a model.
- `call_model(model, prompt)`: the single choke point. It times the call, reads the token
  usage and prices it (LiteLLM's price table; local models $0). On any error or timeout it
  retries **once** on `FALLBACK_MODEL` with fallback turned off, so a failing fallback raises
  instead of looping; if the primary already is the fallback model there is no second try.
  LiteLLM's own retries are off (`num_retries=0`) so the gateway decides, not the library.

I first wanted `gemini-3.1-pro-preview` as the hard model, which would have made the price
gap larger, but the free tier gives it zero quota (every call returned 429), and the 2.5
models are closed to new keys. That itself is a routing input: what a team can call is
limited by its plan, not only by the price list.

Seven unit tests with a fake LiteLLM check each rule: easy and hard go to their own models,
an unknown task raises, a failing primary falls back once, a failing fallback raises with
exactly two calls made, there is no fallback when the primary is the fallback, and the cost
math.

## 2. Results

10 sentiment inputs (labelled positive/negative/neutral) and 10 buggy snippets (each with
the word a correct explanation must mention). The baseline ("always use the strong model")
sends the 10 sentiment inputs to `HARD_MODEL`. Latency is per call; waits between calls
(the free tier allows 5 requests a minute per model) are not counted.

| Route | Model | Calls | Mean latency | p90 latency | Mean cost / request | Total cost | Quality | Fallbacks |
| --- | --- | --- | --- | --- | --- | --- | --- | --- |
| easy → EASY_MODEL | gemini-3.5-flash-lite | 10 | 0.55 s | 0.60 s | $0.000009 | $0.000091 | 10/10 | 0 |
| hard → HARD_MODEL | gemini-3.5-flash | 10 | 6.09 s | 6.55 s | $0.010224 | $0.102242 | 10/10 | 0 |
| baseline: easy → HARD | gemini-3.5-flash (2), 3.6-flash (1) | 3 | 1.57 s | 1.77 s | $0.001088 | $0.003264 | 3/3 | 1 |

**Honest notes on the data.**

- **The baseline is short.** It has 3 calls instead of 10. During it, the free tier's
  daily quota ran out, which is 20 requests per day per model, and today's earlier tests had
  used most of it.
  - Call 2 got a quota error on `gemini-3.5-flash`, and the gateway answered from the
    fallback (`3.6-flash`).
  - Call 4 failed on both models. The gateway raised and did not loop: a real-world check
    of the loop guard.
  - The two pure `gemini-3.5-flash` calls cost $0.001425 and $0.001436, so I use
    **$0.00143** as the strong model's price per sentiment call.
- **The quality checks are rough.** Sentiment answers are scored against a label. A bug
  explanation counts as correct if it mentions the expected word. All 20 routed answers
  passed. Reading them, the flash-lite sentiment answers were correct one-word replies.
- **The fallback demo** ([`fallback-demo.txt`](results/fallback-demo.txt)) points the
  primary at a model that does not exist. It got a 404, then one call went to the fallback
  and returned a correct answer, in 2.43 s including the failed attempt.

## 3. Recommended policy and savings

**Policy:** send classification-style tasks (one-word or short structured answers) to
`gemini-3.5-flash-lite`, and reasoning tasks to `gemini-3.5-flash`, with `gemini-3.6-flash`
as the fallback for both. On the easy task the cheap model was just as correct (10/10) and
cut the price per request from $0.00143 to $0.000009 (**99.4% less**) and the latency from
about 1.6 s to 0.55 s.

**Savings against "always use the strong model".** The hard calls dominate the bill: a bug
explanation costs over 1,000 times a sentiment call, because the answer is long and the
model reasons first. So the total saving depends on the traffic mix. Per 1,000 requests:

| Mix (easy / hard) | Always strong | Routed | Saving |
| --- | --- | --- | --- |
| 95% / 5% | $1.87 | $0.52 | 72% |
| 80% / 20% | $3.19 | $2.05 | 36% |
| 50% / 50% | $5.83 | $5.12 | 12% |

So routing pays most for a mostly-easy workload, which is the common case (classification,
tagging, extraction). The next lever is the hard route itself: capping its answer length or
trying a mid-price model there (only worth it after checking quality on real bug reports;
this run did not test that). And one practical rule from today: watch per-model daily quotas,
because the fallback only helps if it sits on a different quota than the primary.

## 4. What I learned

Putting every model call behind one function made the team-level questions easy to answer:
who called which model, how long it took and what it cost were one table, not a guess. The
cost was not where I expected it. Making the easy task cheap was a 99% saving per call, but
the long reasoning answers of the hard task were most of the bill, so routing alone saves
36% on an 80/20 mix and much less on a 50/50 one. The fallback proved itself in the
measurement itself: when a free-tier quota ran out, the gateway answered from a different
model, and when that one was out too it failed loudly instead of looping. Treating model
calls as infrastructure also means treating quotas and keys like any other shared
dependency: one key in `.env`, never in code, and limits you plan for.

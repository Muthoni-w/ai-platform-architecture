# Drill 002: Cost spike

**Date:** 2026-12-16 · **Type:** planned drill (local) · **Status:** gate extended

## The gap
The release gate checked quality only. v3 went to production costing 42% more per request than v1,
and nothing flagged it.

## Decision
Early warning **plus** a hard limit, per app, in `prompts/<app>/policy.json`:

| Rule | App B value | Effect |
|---|---|---|
| `max_monthly_cost_usd` × `expected_monthly_requests` | $3.00 at 50,000 | **Blocks**: absolute, so cost can't creep up across releases |
| `warn_cost_increase` vs production | +20% | **Warns** (GitHub annotation), still passes |

- Cost = tokens actually used in the eval × the gateway's own prices (`/model/info`).
  Promptfoo reported `cost: 0` because it doesn't know our alias.
- Applied to promotions and to the "production must still pass" check on every PR.

## What we ran

| Change | Quality | Cost / month | Gate |
|---|---|---|---|
| v4: adds a "think step by step, be thorough" `reasoning` field | 30/30 | $5.74 (+193%) | **BLOCKED** on cost |
| `chat-default` re-pointed to `gpt-4o`, no prompt change | 8/10 (1 run) | $32.94 | **BLOCKED** on cost and quality |
| v1 → v3 replayed | 10/10 | $1.96 (+42%) | PASSED with warning |

## What we learned
- **Tokens are not cost.** v3 used 68% more tokens than v1 but cost 42% more: the extra tokens were input.
  v4 cost +193% because output tokens cost 4× input. Prompts that make the model *write* more are the expensive kind.
- **A perfect-quality release can still be a bad release.** A quality-only gate would have promoted v4.
- **Cost can spike without a prompt change.** A one-line alias edit in the gateway config cost 17× more.
  Pricing from the gateway catches it, because the price follows the alias.
- **"Bigger model" didn't mean "better" on this task.** Only the evals decide that.

## Open risks
- **The projection is an estimate.** It rests on 10 short test tickets and an assumed 50,000 requests a month.
  Long real tickets cost more. Compare with Langfuse/spend logs monthly and adjust.
- **The runtime budget and the gate disagree.** App B's gateway budget is $2.00 / 30 days. v3 projects
  to $1.96, so App B would get HTTP 422 near month end at 50k requests. The gate limit ($3) and the
  runtime budget should come from the same decision.
- **Prices are list prices**, from LiteLLM's built-in price table. They ignore discounts, caching
  and price changes until the gateway image updates.
- **Warnings are easy to ignore.** Nothing requires anyone to acknowledge one.

# Drill 003: A bad release reaches production

**Date:** 2026-12-16 · **Type:** planned drill (local) · **Status:** eval set extended, detection gap open

## Why this can happen
On a free private GitHub repo a failed `prompt-gate` check doesn't stop a merge. We simulated the
result: `release.json` pointing at an unvetted version. Traffic came from `scripts/traffic.py`,
which sends real App B requests with tickets that are *not* in the eval set.

## Loud failure: v2-broken (output missing a required key)

| Step | Result |
|---|---|
| Traffic | 0/10 OK: `model output missing fields: ['product']` |
| Gateway (spend logs) | **20/20 success**. The model returned valid JSON, so the gateway saw no problem |
| `scripts/health.py` (Langfuse) | **ALERT**: v2-broken error rate 100% |
| `gate.py app_b --rollback` | **0.9 s**, no eval. The next requests were on v3, 5/5 OK |

## Silent failure: v5 ("never miss an urgent issue": blocking rule loosened)

| Step | Result |
|---|---|
| Traffic | 10/10 OK, no errors. Blocking flagged on 60% of tickets vs 33% for v3 |
| `scripts/health.py` | **No alert**: a 27-point gap, under the 30-point threshold |
| Release gate (if it had run) | **PASSED, 30/30**. The golden set had no borderline tickets |
| After adding 3 production tickets to the golden set | **BLOCKED**: 77%, 2 regressions |

## What we learned
- **The gateway can't see application failures.** All its metrics were green during a 100% outage of App B.
  App-level traces are the only place this failure exists.
- **Rollback is fast, detection isn't.** Recovery took under a second. Detection happened only because we ran
  `health.py` by hand. Nothing runs it on a schedule, so in reality the time to detect is "whenever someone looks".
- **Silent failures beat both safety nets.** No errors, and drift too small to separate from noise with 10 requests.
  With small volumes, statistical drift alerts are either noisy or blind.
- **Evals only test what they contain.** v3 and v5 both scored 100% on ten clear-cut tickets.
  The fix is a loop: **production mistakes become golden tickets**. After adding them, v5 was blocked.
- **The loop also exposed v3.** It flags "tablet app keeps logging out" as blocking (0/3).
  Production still passes at 92%, but now the defect is measured: candidate for v6.

## Changes
- `scripts/traffic.py`: simulated App B production traffic.
- `scripts/health.py`: error rate and decision drift per prompt version from Langfuse; exit 1 on alert.
- `evals/app_b/tickets.yaml`: 3 borderline production tickets (13 total).
- `prompts/app_b/versions/v5.json`: kept as a record of a blocked candidate.

## Open gaps
1. **No scheduled detection.** Run `health.py` every few minutes (cron or a scheduled CI job) and page on exit code 1.
2. **No human feedback channel.** Silent failures are usually reported by people ("why is everything marked urgent?").
   Langfuse scores on traces would capture that and feed the golden set.
3. **Merges aren't blocked** without branch protection (GitHub Pro or a public repo).

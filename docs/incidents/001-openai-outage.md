# Drill 001: OpenAI outage

**Date:** 2026-12-16 · **Type:** planned drill (local) · **Status:** fixed

## What we simulated
The primary model (`chat-default` → OpenAI) was made unreachable in two ways:
1. **Fails fast:** connection refused immediately.
2. **Hangs:** the address never answers (closer to a real degraded provider).

Probe: `python scripts/probe.py APP_A_KEY 8` / `APP_B_KEY 3`. Healthy baseline: 1–2 s per request.

## What happened (before the fix)

| | App A (has Gemini fallback) | App B (no fallback, by policy) |
|---|---|---|
| Fails fast | Every request answered by Gemini, 6–12 s | HTTP 500 after 4.5 s |
| Hangs | Every request answered by Gemini, **70 s** | — |

- Fallback worked, but **latency made it a real outage**: no user waits 70 s.
- The circuit breaker **never tripped** (`Cooldown Deployments=[]`). LiteLLM won't cool down
  the only deployment in a model group unless the policy names the error type. The generic
  `allowed_fails: 3` was ignored, with no warning.
- Each request retried a dead provider. With a 30 s timeout, retries are what cost 70 s.
- App B was correctly refused the Google fallback ("caller is not authorized"). Governance held during the incident.

## Fix (`gateway/config.yaml`)
- `timeout: 10` on the primary: our calls take 1–3 s.
- `retry_policy`: **0 retries on timeouts**, 1 on 5xx/connection errors, 2 on 429s.
- `allowed_fails_policy` per error type, plus `cooldown_time: 60`, so the breaker actually trips.

## After the fix (provider hanging)

| Request | 1–3 | 4–6 |
|---|---|---|
| App A | 12–15 s (timeout, then Gemini) | **0.8–2 s** (OpenAI skipped) |
| App B | — | **HTTP 429 in 0.1 s**, "try again in 60 seconds" |

Recovery: once OpenAI was restored, traffic returned to `chat-default` automatically.

## Trade-offs and open risks
- **A 10 s timeout cuts off legitimately long answers.** Fine for short summaries and extraction.
  Revisit for any app that generates long text or streams.
- **The breaker is shared.** App A's failures tripped it for App B too. That's right for provider
  health, but it means one app's traffic decides what another app sees.
- **App B now gets a misleading status.** 429 normally means "slow down". Here it means "the provider is down".
  A client that auto-retries 429s would hammer the gateway. Apps must not retry blindly.
- **Breaker state lives in the gateway's memory.** With several gateway instances, each one learns
  separately, and a restart forgets. Several instances would need shared state (Redis): a Phase 6 concern.
- **First requests in an outage still pay about 12–15 s.** Removing that would need active health checks
  instead of learning from failed user requests.
- **Detection:** nothing alerted us. We saw it because we ran the probe. Langfuse shows the
  failures and the Gemini answers, but nobody is watching it. Alerting is an open gap.

# ADR-001: Apps are granted access to their fallback model

**Status:** Accepted (2026-12-16)

## Context

App A calls the alias `chat-default` (OpenAI). The gateway falls back to `chat-backup`
(Gemini) when OpenAI fails.

LiteLLM applies an app's model permissions to fallbacks too. With App A restricted to
`chat-default` only, the gateway skipped the fallback ("caller is not authorized") and an
OpenAI outage took App A down. Two goals conflicted:

1. App A must survive a provider outage.
2. App A should not call the backup model directly.

## Decision

Add `chat-backup` to App A's team models: `chat-default` and `chat-backup`.

## Alternatives considered

- **Keep App A restricted to `chat-default`:** the fallback never runs. Rejected: no resilience.
- **Put both providers under the single alias `chat-default`** (primary first, backup second):
  both goals hold, but one alias then hides two providers, so the spend logs and costs must be
  read per real model. It also needs LiteLLM's deployment-priority setting to be confirmed.
  Can be revisited if direct backup use becomes a problem.

## Consequences

- An OpenAI outage no longer takes App A down (tested: simulated outage, answered by Gemini).
- App A **can** now call `chat-backup` directly. The platform relies on App A not doing so;
  nothing in the gateway prevents it. Direct use is detectable but not obvious: a fallback
  is logged as ONE `LiteLLM_SpendLogs` row with `model_group = chat-backup`, identical to a
  direct call in the main columns. The difference is in the row's `metadata`: a fallback has
  `original_model_group = "chat-default"` and `attempted_fallbacks = 1`.
- Every app with a fallback needs its backup alias in its team's models. Forgetting it fails
  silently until the next outage. Test fallbacks per app, not only per gateway.
- Approving a fallback is also a data decision: App A's tickets can go to Google.

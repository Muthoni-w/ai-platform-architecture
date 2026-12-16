# AI Platform Architecture (local, v1)

**Status:** working locally in Docker, CI gate on GitHub · **Last updated:** 2026-12-16
**Next:** AWS deployment, see [aws-phase.md](aws-phase.md)

A small, production-minded platform that lets several internal applications use LLMs through one
controlled entry point. It is controlled (who can call what, at what cost), observable (what
happened on each request), and changed safely (no prompt reaches production without evidence).

Built deliberately small. Each piece was added when a real problem called for it, and the
[drills](incidents/) show how it behaves when things break.

---

## 1. System overview

```mermaid
flowchart LR
    subgraph Apps["Applications (data plane clients)"]
        A["App A<br/>ticket summarizer"]
        B["App B<br/>field extractor"]
    end

    subgraph Platform["Platform (Docker locally)"]
        GW["LiteLLM gateway<br/>auth · budgets · rate limits<br/>routing · retries · fallback<br/>circuit breaker"]
        PG[("Postgres<br/>teams · keys · budgets<br/>spend logs")]
    end

    subgraph Providers
        OAI["OpenAI<br/>gpt-4o-mini<br/>(chat-default)"]
        GEM["Google Gemini<br/>flash-lite<br/>(chat-backup)"]
    end

    LF["Langfuse Cloud<br/>traces · costs · errors"]

    subgraph Release["Release path (Git + CI)"]
        P["prompts/&lt;app&gt;/<br/>versions · release.json · policy.json"]
        E["evals/&lt;app&gt;/<br/>golden tickets"]
        G["Release gate<br/>quality · regressions · cost"]
    end

    A -- "virtual key A" --> GW
    B -- "virtual key B" --> GW
    GW -- "key check (every request)<br/>spend (batched, async)" --> PG
    GW --> OAI
    GW -. "fallback (App A only)" .-> GEM
    GW -. "async callback" .-> LF
    B -. "app traces (async)" .-> LF
    P --> G
    E --> G
    G -- "evals go through the gateway<br/>with their own key" --> GW
    B -- "reads production version" --> P
```

## 2. Components and responsibilities

| Component | Responsible for | Not responsible for |
|---|---|---|
| **Apps** | Business logic, prompt *use*, validating output, their own traces | Provider keys, retries, fallback, choosing a model |
| **LiteLLM gateway** | Single entry point: per-app keys, model permissions, budgets, rate limits, alias → model routing, retries, fallback, circuit breaker, cost per request | Knowing whether the *answer* was right: it only sees HTTP success |
| **Postgres** | Gateway state: teams, hashed keys, budgets, spend logs | Prompts or responses (not stored) |
| **Langfuse Cloud** | Traces: one tree per app request, with the gateway's LLM call nested inside, plus versions, errors, cost and latency | Enforcement: it records, it never blocks |
| **Prompts in Git** (`prompts/<app>/`) | Immutable prompt versions; `release.json` says which is production; `policy.json` sets cost limits | Running anything |
| **Evals** (`evals/<app>/`, Promptfoo) | Golden tickets with known correct answers, run 3× each | Covering cases nobody wrote down |
| **Release gate** (`scripts/gate.py`, `ci_gate.py`) | Decides promotion: quality ≥ 90%, no regressions vs production, cost within policy. Rollback without eval | Stopping a merge (needs branch protection) |
| **Admin CLI** (`scripts/tenants.py`) | Control plane: create teams, issue keys, set budgets and models (master key) | Day-to-day app traffic |
| **Health check** (`scripts/health.py`) | Error rate and decision drift per prompt version, from Langfuse | Running itself: not scheduled yet |

### Control plane vs data plane
- **Data plane:** apps send requests with their own virtual key. A key can only *follow* rules.
- **Control plane:** the master key and `tenants.py` *change* the rules (teams, budgets, models).
  It never leaves the operator's machine or CI. Apps never see it.

### Two design rules
1. **Things that decide stay on the request path; things that record run in the background.**
   Key checks hit Postgres on every request, so Postgres down means the gateway down. Spend writes, Langfuse
   callbacks and app traces are asynchronous, so a Langfuse outage costs nothing in latency (verified),
   but records can be lost (verified: a gateway restart lost a batched spend write).
2. **Apps use aliases, not models.** `chat-default` and `chat-backup` hide the vendor. Switching providers is a
   gateway config change, and **it goes through the gate**, because aliases hide the interface, not the behaviour.
   Re-pointing `chat-default` to gpt-4o cost 17× more and scored lower ([drill 002](incidents/002-cost-spike.md)).

---

## 3. Request lifecycle (App B)

```mermaid
sequenceDiagram
    autonumber
    participant B as App B
    participant LF as Langfuse
    participant GW as Gateway
    participant PG as Postgres
    participant O as OpenAI

    B->>B: read release.json → prompt v6
    B->>LF: open trace "extract-ticket-fields" (async)
    B->>GW: POST /chat/completions model=chat-default<br/>key B, metadata: trace id, version
    GW->>PG: key valid? model allowed? budget left? rpm ok?
    alt over budget
        GW-->>B: 422 (no provider call, $0)
    end
    GW->>O: gpt-4o-mini, timeout 10 s
    alt timeout / 5xx
        GW->>O: retry per policy (0 on timeout, 1 on 5xx)
        Note over GW: App B has no fallback (data not approved for Google).<br/>After repeated failures the breaker opens: fast 429 for 60 s.
    end
    O-->>GW: JSON
    GW-->>B: response + usage
    GW--)PG: spend row (batched)
    GW--)LF: generation nested under App B's trace
    B->>B: validate required fields
    B--)LF: span OK / ERROR
```

**App A differs in one way:** its team is allowed `chat-backup`, so when OpenAI fails the gateway answers from
Gemini ([ADR-001](adr/001-fallback-model-access.md)). This is a **data decision** as well as a resilience one:
App A's tickets can go to Google during an outage, and App B's can't.

---

## 4. Release lifecycle (prompts)

```mermaid
flowchart LR
    W["Write new version<br/>versions/v7.json"] --> PR["Pull request"]
    PR --> CI{"prompt-gate (CI)"}
    CI -->|"edits a released version"| X1["BLOCKED<br/>versions are immutable"]
    CI -->|"promotion"| Q{"quality ≥ 90%?<br/>no regressions?<br/>cost ≤ hard limit?"}
    Q -->|no| X2["BLOCKED"]
    Q -->|"yes (cost warning if +20%)"| M["Merge → production"]
    CI -->|"rollback to previous"| M
    M --> H["Monitor<br/>health.py: errors, drift"]
    H -->|"incident"| RB["Rollback<br/>one step, no eval, < 1 s"]
    H -->|"production mistake"| T["Add to golden tickets"]
    T --> W
```

| Rule | Why |
|---|---|
| Released versions are immutable | "v3" in the audit trail must mean what was tested |
| Gate = threshold **and** no regressions **and** cost | Each one alone let a bad version through in drills |
| Every test runs 3×, majority decides | Same prompt, same ticket, different answers (the tablet ticket: 0/3, then 1/3) |
| Fail closed | No eval result means no release |
| Rollback skips the eval, one step only | It already passed and ran in production; speed matters. A second rollback is refused |
| Anything other than `previous` is a promotion | An old version was tested against old tests and old config |
| Production mistakes become golden tickets | The gate only tests what's in the set ([drill 003](incidents/003-bad-release.md)) |

**CI on every relevant PR** (`prompts/**`, `evals/**`, `gateway/config.yaml`, gate scripts): GitHub starts a
throwaway gateway and Postgres, creates a CI-only team with a $1 budget, runs `ci_gate.py` against `main`,
uploads the report and discards everything. With no release change, **production must still pass**, which
is how a gateway config change or a new test gets checked.

---

## 5. Decisions and trade-offs

| Decision | Chosen | Main alternative | Trade-off accepted |
|---|---|---|---|
| Entry point | LiteLLM gateway | SDKs called directly from each app | A new single point of failure and a hop, in exchange for one place for keys, budgets, routing and attribution |
| Gateway state | Postgres | SQLite (preferred for lightness) | LiteLLM's schema only supports Postgres. It's on the request path, so it's a second SPOF |
| Observability | Langfuse Cloud (US) | Self-hosted Langfuse | Prompts and responses leave our infrastructure; no ops burden. `turn_off_message_logging` is the switch if that's not acceptable |
| Fallback | Different provider, App A only | Same provider, other region; or none | Survives a vendor outage; different model behaviour and a data-residency decision per app ([ADR-001](adr/001-fallback-model-access.md)) |
| Retries | Gateway only (`max_retries=0` in apps), per error type | Retries in both | No retry multiplication (3 × 3 = 9 calls to a struggling provider) |
| Prompt storage | JSON files in Git, shared by app and evals | Prompt registry (Langfuse prompt management) | Reviewable, versioned, tested-is-what-runs; but the deployed checkout decides production (fix in AWS phase) |
| Evals | Deterministic assertions (schema plus exact fields) | LLM-as-judge | Cheap, repeatable, no judge to trust; only works because outputs are structured |
| Cost control | Gate: hard limit plus warning. Runtime: team budget | Runtime budget only | Catches expensive *designs* before release; budget catches unpredicted *behaviour*. Budget must be ≥ gate limit |
| Budgets | Soft (checked before the call, cost known after) | Hard pre-reservation | Overshoot possible: 20% observed with one request, more with concurrency |

---

## 6. Failure modes (tested)

| Failure | What happens | Evidence |
|---|---|---|
| OpenAI down / hanging | App A → Gemini (12–15 s for the first requests, then < 2 s once the breaker opens). App B → fast 429 | [Drill 001](incidents/001-openai-outage.md) |
| Gateway down | Every app fails. No bypass by design | Tested: gateway stopped, App A connection error |
| Postgres down | Gateway can't check keys, so requests fail | Not tested; follows from the key check being on the request path |
| Langfuse down | No latency impact; exporter retries 1 s / 2 s / 4 s; traces may be lost | Tested: Langfuse URL pointed at a dead address, latency unchanged (~4.3 s both ways) |
| App over budget | HTTP 422, $0 cost; other apps unaffected. One request overshot the budget by 20% | Tested: App A budget set to $0.0001 |
| Wrong model for an app | HTTP 403 (App B calling `chat-backup`) | Tested |
| Expensive prompt or model | Gate blocks on cost; quality-only gate would have passed v4 | [Drill 002](incidents/002-cost-spike.md) |
| Broken prompt merged | Gateway shows 100% success; Langfuse/health.py shows 100% errors; rollback < 1 s | [Drill 003](incidents/003-bad-release.md) |
| Wrong-but-valid prompt merged | No errors anywhere; drift too small to alert at low volume; gate passed it until production tickets were added | [Drill 003](incidents/003-bad-release.md) |

## 7. Sources of truth

| Question | Source | Why not the others |
|---|---|---|
| Can this app make this call right now? | **Postgres** (gateway) | Langfuse is async and may lose records |
| What happened on this request, and why did the app fail? | **Langfuse** | The gateway can't see application-level failures |
| What did we actually spend? | **Provider invoice** | Gateway prices are list prices, and batched writes can be lost |
| What is in production? | **`release.json` on `main`** | (Locally: the checked-out branch, a known gap) |

---

## 8. Multiple applications: how every app goes through the gate

**Current state, honestly:** only App B is gated. App A's prompt is hard-coded in `app_a/main.py`,
`ci_gate.py` only discovers apps by `prompts/*/release.json`, and the workflow doesn't trigger on `app_a/**`.
A change to App A's prompt merges with no eval.

No single control makes this airtight: an app holding a valid key can send any prompt it likes.
It takes four layers:

| Layer | Mechanism | Stops |
|---|---|---|
| **1. Convention** | Every LLM app has `prompts/<app>/` (versions, `release.json`, `policy.json`) and `evals/<app>/`. Apps load prompts from there, never from code | Prompts scattered in code |
| **2. CI discovery** (already built) | `ci_gate.py` gates every `prompts/*/release.json` it finds. A new app is gated automatically once it follows the convention | Forgetting to add an app to CI |
| **3. Onboarding control** (control plane) | `tenants.py create-team` refuses to issue a gateway key unless `prompts/<app>/release.json` and `evals/<app>/` exist. No eval suite, no key | New apps skipping the convention |
| **4. Detection** (runtime) | Apps send `metadata.version` on every call. Alert on gateway traffic with no version, or a version that isn't in that app's `release.json` | Apps that comply at onboarding and drift later |

Plus **CODEOWNERS** on `prompts/` and `evals/` so the platform team reviews release changes, and branch protection
so a red check actually blocks (not available on a free private repo).

**With many repos** (the usual case), layer 2 becomes a **reusable GitHub workflow** each app repo calls, or a
central gate service the app's CI calls with its prompt and evals. The gate logic stays in one place.

**First concrete step:** move App A's prompt to `prompts/app_a/` with a golden set and policy. That's the same
onboarding every future app follows.

---

## 9. Cost: the steady climb

Each "clearer instructions" fix lengthens the prompt: v1 → v3 **+42%**, v3 → v6 **+15%**. Five more fixes at
+15% each is **about 2×** v6 cost (≈ $4.50/month at 50,000 requests). That is past the $3.00 hard limit, so the
gate will eventually block a *good* fix. The hard limit stops the worst case. It doesn't manage the climb.

What to do:
- **Compare with the first approved version, not only the last.** Warn on cumulative growth since a reference
  version (e.g. v1), so +15% steps that look harmless one at a time still show up.
- **Schedule a compression release.** Periodically write a version whose only goal is *same score, fewer tokens*.
  The gate already measures both. Shorter rules, fewer examples.
- **Prefer cheaper levers.** Output tokens cost 4× input; trimming *output* (no reasoning field, short JSON) beats trimming instructions.
  Provider prompt caching makes a long, stable system prompt cheap. Test it before relying on it.
- **Revisit the limit with the product owner** when value per ticket changes. The limit is a business
  number, not an engineering one, and the runtime budget must move with it.

---

## 10. Operating it

```powershell
docker compose up -d                                         # start gateway + Postgres
python scripts/tenants.py create-team app-c --models chat-default --budget 2 --rpm 20
python scripts/tenants.py new-key app-c                      # key goes straight into .env
python scripts/probe.py APP_A_KEY 5                          # who answers, how fast
python scripts/gate.py app_b v7                              # evaluate a candidate
python scripts/gate.py app_b v7 --promote                    # ...and promote if it passes (then PR)
python scripts/gate.py app_b --rollback                      # one step back, no eval
python scripts/gate.py app_b --status                        # what's in production
python scripts/health.py 30                                  # errors and drift per version, last 30 min
```

Secrets live in `.env` locally (never committed) and GitHub Actions secrets in CI. The CI run generates its own
master key, salt and database password each time.

## 11. Known gaps

| Gap | Impact | Planned fix |
|---|---|---|
| App A not gated | Its prompt changes ship unevaluated | Onboard it to `prompts/app_a/` (§8) |
| No scheduled detection | Time to detect = whenever someone runs `health.py` | Scheduler plus paging (AWS phase) |
| No human feedback loop | Silent failures surface only through complaints | Langfuse scores → golden tickets |
| Merges not blocked | A red check can be ignored | Branch protection (paid plan or public repo) |
| Checkout decides production locally | Wrong branch = wrong prompt | Deploy from `main` only (AWS phase) |
| Gateway is a single instance | Gateway or Postgres down = all apps down; breaker state is in memory | 2+ instances, Multi-AZ database, Redis (AWS phase) |
| `main-stable` image not pinned | CI and local may run different LiteLLM versions | Pin a version tag |
| No PII guardrail | Ticket text goes to providers and Langfuse unmasked | Decide fail-open vs fail-closed first, then a pre-call guardrail |
| Small golden set (13 tickets) | Scores are noisy; borderline cases under-covered | Grow it from production mistakes |

---

## 12. Questions this design should let you answer

- Why a gateway at all, and what does it cost you? *(Control and attribution vs a new SPOF and a hop.)*
- Why did the circuit breaker not trip at first? *(Single-deployment groups are protected unless the policy names the error type.)*
- Why did the gateway show 100% success during an outage? *(It sees HTTP, not meaning.)*
- Why is a budget not a guarantee? *(Checked before the call, cost known after; concurrency multiplies overshoot.)*
- Why didn't 100% on the evals mean the prompt was right? *(The set had no borderline cases.)*
- Who can roll back at 2 a.m.? *(On-call, alone: one step, audited, owner reviews next day.)*
- Why are the gate limit and the runtime budget different numbers? *(Design-time vs runtime; budget ≥ limit × headroom.)*

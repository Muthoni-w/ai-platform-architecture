# AWS phase: plan (not started)

**Status:** proposal, saved for later · **Written:** 2026-12-16
**Starting point:** the local platform in [architecture.md](architecture.md), unchanged in behaviour.

The goal is **not** to rebuild the platform in AWS. It's to close the gaps that only exist because it runs on
one laptop: one gateway instance, no scheduled detection, production decided by a local checkout, secrets
in a file. Everything the drills proved (retries, breaker, gate, rollback) carries over as-is.

## 1. What changes and why

| Local today | AWS target | Gap it closes |
|---|---|---|
| 1 LiteLLM container | **ECS Fargate service, 2+ tasks** across 2 Availability Zones, behind an **internal ALB** | Gateway = single point of failure |
| Postgres container | **RDS Postgres, Multi-AZ**, automated backups | Postgres on the request path = second SPOF |
| Breaker / rate-limit state in each gateway's memory | **ElastiCache Redis**, shared by all gateway tasks | Each instance learns about outages separately; RPM limits are per instance ([drill 001](incidents/001-openai-outage.md)) |
| `.env` file | **Secrets Manager**, injected into tasks at start | Secrets on disk; no rotation; no audit of reads |
| `health.py` run by hand | **EventBridge Scheduler** → small scheduled task every 5 min → **SNS** alert on exit 1 | Time to detect = whenever someone looks ([drill 003](incidents/003-bad-release.md)) |
| Checked-out branch decides the prompt | Prompts **deployed from `main` only** (see §3) | Wrong branch = wrong production prompt |
| `main-stable` image tag | Pinned LiteLLM version, mirrored to **ECR** | CI, staging and production run different versions |
| Docker logs | **CloudWatch** logs and alarms for gateway health (5xx rate, latency, task count, DB connections) | No infrastructure alerting |
| Langfuse Cloud | **Unchanged** at first | Re-decide only if data-residency rules require self-hosting |

## 2. Target picture

```mermaid
flowchart LR
    subgraph VPC
        subgraph Private["Private subnets (2 AZs)"]
            APPS["App A / App B<br/>(ECS or Lambda)"]
            ALB["Internal ALB"]
            GW1["LiteLLM task (AZ a)"]
            GW2["LiteLLM task (AZ b)"]
            RDS[("RDS Postgres<br/>Multi-AZ")]
            RED[("ElastiCache Redis")]
            HC["Scheduled health check"]
        end
        NAT["NAT gateway"]
    end
    SM["Secrets Manager"]
    SNS["SNS → on-call"]
    CW["CloudWatch"]
    EXT["OpenAI · Gemini · Langfuse Cloud"]

    APPS --> ALB --> GW1 & GW2
    GW1 & GW2 --> RDS
    GW1 & GW2 --> RED
    GW1 & GW2 --> NAT --> EXT
    SM -. "at task start" .-> GW1 & GW2
    HC --> NAT
    HC -- "alert" --> SNS
    GW1 & GW2 -. logs/metrics .-> CW
```

- **The gateway is not public.** Apps reach it inside the VPC only. Nothing on the internet can present a key to it.
- **The NAT gateway is the one way out** to providers and Langfuse. Restricting egress to known domains is a
  later hardening step.

## 3. How a prompt release reaches production

Today App B reads `release.json` from disk, so the checkout decides. Options:

| Option | How | For | Against |
|---|---|---|---|
| **A. Bake into the app image** | CI builds App B's image from `main`, with `prompts/` inside | Simplest; what's deployed is exactly what was tested; rollback = previous image | Every prompt release is an app deploy |
| B. Publish to S3 / Parameter Store | On merge to `main`, CI uploads the prompt files; App B reads them at start or on a short cache | Prompt releases without app deploys | A second deploy path; cache timing during rollback |
| C. Prompt registry (Langfuse prompt management) | The gate sets the `production` label; App B fetches by label | Instant switch, UI for non-engineers | App depends on Langfuse at request time (or cached); moves the source of truth out of Git |

**Recommendation: A first.** It keeps "tested = deployed" with no new moving parts. Move to B only when
prompt releases become frequent enough that app deploys get in the way.

## 4. CI/CD changes

- **GitHub → AWS via OIDC** (no long-lived AWS keys in GitHub secrets). The deploy role can only update the ECS services.
- **Pipeline:** PR → `prompt-gate` (unchanged, still a throwaway gateway in the runner) → merge → build image →
  deploy to **staging** → smoke test (`probe.py`) → deploy to **production**.
- **Branch protection on** (needs a plan that supports it for private repos), so a red gate actually blocks.
- **Rollback:** the `gate.py --rollback` PR still works. The emergency path is "redeploy the previous image",
  which the on-call engineer can run alone.

## 5. Phased steps

| Step | Deliverable | Proves |
|---|---|---|
| 1 | Network, RDS, Secrets Manager, one gateway task; `probe.py` from inside the VPC | The same behaviour as local |
| 2 | Second task in a second AZ, Redis, ALB health checks | Kill a task: no failed requests. Breaker shared across tasks |
| 3 | Apps deployed from `main` (option A); OIDC deploys; staging | Production = `main`, nothing else |
| 4 | Scheduled health check plus SNS; CloudWatch alarms | Re-run drill 003: alert without anyone looking |
| 5 | Re-run all drills in AWS: provider outage, cost spike, bad release, plus AZ loss and RDS failover | Each failure mode handled in the new setting |

## 6. Decisions to make first

1. **Data residency and providers.** Is OpenAI/Google over the internet acceptable for production data? If not,
   **Amazon Bedrock** keeps model calls inside AWS. LiteLLM supports it as another `model_list` entry, and
   it could become App B's fallback, since App B's data isn't approved for Google. Requires re-running the evals: a new model is a new behaviour.
2. **Langfuse Cloud or self-hosted.** Self-hosting keeps prompts and responses in your account but adds ClickHouse,
   Redis and object storage to operate. Alternatively keep Cloud and set `turn_off_message_logging: true`.
3. **PII guardrail before production data.** Fail-open (availability) or fail-closed (privacy)? Decide per app.
4. **Budget ownership.** One number per app from the product owner; the gate limit and the runtime budget derived from it.
5. **Cost of the platform itself.** The fixed monthly costs are RDS Multi-AZ, the NAT gateway, the ALB, Redis and
   2+ Fargate tasks. At this traffic they will exceed the LLM spend. Estimate them with the AWS Pricing Calculator
   and decide whether staging runs all the time or only on demand.

## 7. What not to build yet

- Kubernetes (EKS): ECS Fargate is enough for one gateway service.
- Multi-region: two AZs cover the likely failures. Provider outages are already handled by fallback.
- A custom gate service: the reusable workflow is enough until there are several repos.

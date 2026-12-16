"""Production health of App B, per prompt version, from Langfuse traces.

  python scripts/health.py            last 15 minutes
  python scripts/health.py 60         last 60 minutes

Why Langfuse and not the gateway: when the model returns valid JSON with the wrong content,
the gateway records a success. Only the app's traces know the app failed.

Two signals:
  1. LOUD failures:   error rate (App B's validation raised).
  2. SILENT failures: what the app decided. Valid output, wrong answers: no errors at all.
     We watch the share of tickets flagged blocking_production. If a version's rate is far
     from the other versions' in the same window, its behaviour changed.
Exit code 1 if anything is alerting, so a scheduler could page someone.
"""

import json
import os
import sys
from collections import Counter, defaultdict
from datetime import datetime, timedelta, timezone

import httpx
from dotenv import load_dotenv

load_dotenv()

MAX_ERROR_RATE = 0.05   # more than 5% of requests failing
MAX_DRIFT = 0.30        # blocking rate more than 30 points away from the other versions

minutes = int(sys.argv[1]) if len(sys.argv) > 1 else 15
since = (datetime.now(timezone.utc) - timedelta(minutes=minutes)).isoformat()
r = httpx.get(
    os.environ["LANGFUSE_BASE_URL"].rstrip("/") + "/api/public/v2/observations",
    auth=(os.environ["LANGFUSE_PUBLIC_KEY"], os.environ["LANGFUSE_SECRET_KEY"]),
    params={"name": "extract-ticket-fields", "fromStartTime": since, "limit": 1000, "fields": "core,basic,io"},
    timeout=30,
)
r.raise_for_status()
observations = r.json()["data"]
if not observations:
    sys.exit(f"No App B traces in the last {minutes} min. No traffic, or traces aren't arriving: both are worth knowing.")

stats: dict = defaultdict(lambda: {"n": 0, "errors": 0, "blocking": 0, "ok": 0, "cats": Counter()})
for o in observations:
    s = stats[o.get("version") or "?"]
    s["n"] += 1
    if o.get("level") == "ERROR":
        s["errors"] += 1
        continue
    try:
        out = o["output"] if isinstance(o["output"], dict) else json.loads(o["output"])
        s["ok"] += 1
        s["blocking"] += bool(out.get("blocking_production"))
        s["cats"][out.get("category")] += 1
    except (TypeError, ValueError, KeyError):
        pass

def blocking_rate(s: dict) -> float | None:
    return s["blocking"] / s["ok"] if s["ok"] else None

alerts = []
print(f"App B, last {minutes} min ({len(observations)} requests)\n")
print(f"{'version':<11}{'requests':>9}{'errors':>9}{'blocking':>10}  categories")
for v, s in sorted(stats.items()):
    err = s["errors"] / s["n"]
    rate = blocking_rate(s)
    print(f"{v:<11}{s['n']:>9}{err:>9.0%}{'-' if rate is None else f'{rate:.0%}':>10}  "
          + ", ".join(f"{cat} {n}" for cat, n in s["cats"].most_common()))
    if err > MAX_ERROR_RATE:
        alerts.append(f"{v}: error rate {err:.0%} (limit {MAX_ERROR_RATE:.0%})")
    others = [o for k, o in stats.items() if k != v and o["ok"]]
    if rate is not None and others:
        other_rate = sum(o["blocking"] for o in others) / sum(o["ok"] for o in others)
        if abs(rate - other_rate) > MAX_DRIFT:
            alerts.append(f"{v}: flags {rate:.0%} of tickets as blocking vs {other_rate:.0%} for other versions")

print("\n" + ("ALERT\n  " + "\n  ".join(alerts) if alerts else "OK"))
sys.exit(1 if alerts else 0)

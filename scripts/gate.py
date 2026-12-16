"""Release gate for prompt versions: evaluate, decide, promote, roll back.

  python scripts/gate.py app_b v3              evaluate candidate v3 against production
  python scripts/gate.py app_b v3 --promote    ...and make it production if the gate passes
  python scripts/gate.py app_b --rollback      put the previous version back (no eval: speed matters)
  python scripts/gate.py app_b --status        show what's in production

The gate PASSES only if all hold:
  1. candidate pass rate >= threshold (default 90%), counting every repeated run
  2. no regressions: no test that production passes (majority of runs) and the candidate fails
  3. cost (if prompts/<app>/policy.json exists):
       HARD LIMIT: average cost per request x expected_monthly_requests <= max_monthly_cost_usd
       WARNING:    cost per request up more than warn_cost_increase vs production (passes, but flagged)
     The relative check warns and the absolute one blocks: a relative limit alone lets cost creep
     up release after release (+19%, +19%, +19%...), each step "acceptable".
     Prices come from the gateway (/model/info), so if the alias moves to a pricier model, the gate sees it.

Exit code 0 = passed, 1 = blocked. That exit code is what CI uses later.
"""

import argparse
import json
import os
import re
import subprocess
import sys
from collections import defaultdict
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv

ROOT = Path(__file__).resolve().parent.parent
load_dotenv(ROOT / ".env")


def release_file(app: str) -> Path:
    return ROOT / "prompts" / app / "release.json"


def load_release(app: str) -> dict:
    return json.loads(release_file(app).read_text(encoding="utf-8"))


def save_release(app: str, release: dict) -> None:
    release_file(app).write_text(json.dumps(release, indent=2) + "\n", encoding="utf-8")


def run_eval(app: str, versions: list[str], repeat: int) -> list[dict]:
    out = ROOT / "evals" / app / "gate-results.json"
    # Promptfoo labels folder-loaded prompts as "prompts\app_b\versions\v1.json: <content>".
    for v in versions:
        if not re.fullmatch(r"[A-Za-z0-9_-]+", v):
            raise SystemExit(f"Invalid version name: {v!r}")
    pattern = r"[/\\](" + "|".join(versions) + r")\.json:"
    # Call Promptfoo through node directly, not `npx`: on Windows npx is a .cmd file run by
    # cmd.exe, which would treat the `|` in the filter pattern as a pipe.
    cmd = [
        "node", str(ROOT / "node_modules" / "promptfoo" / "dist" / "src" / "entrypoint.js"), "eval",
        "-c", f"evals/{app}/promptfooconfig.yaml",
        "--env-file", ".env",
        "--filter-prompts", pattern,
        "--repeat", str(repeat),
        "--no-cache", "--no-progress-bar", "--no-table",
        "-o", str(out), f"evals/{app}/report.html",
    ]
    print(f"Running eval: {', '.join(versions)} x {repeat} repeats ...", flush=True)
    # Promptfoo exits 100 when any test fails; that's expected (the baseline may fail some).
    # We make the decision ourselves from the results file.
    proc = subprocess.run(cmd, cwd=ROOT,
                          env={**os.environ, "PROMPTFOO_DISABLE_TELEMETRY": "1"},
                          capture_output=True, text=True, encoding="utf-8", errors="replace")
    if not out.exists() or proc.returncode not in (0, 100):
        print(proc.stdout[-2000:], proc.stderr[-2000:])
        raise SystemExit("Eval did not complete: BLOCKED (fail closed: no result means no release)")
    return json.loads(out.read_text(encoding="utf-8"))["results"]["results"]


def version_of(row: dict) -> str:
    raw = row["prompt"].get("label") or row["prompt"].get("raw", "")
    m = re.search(r"([^/\\]+)\.json", raw) or re.search(r"([^/\\]+)\.json", row["prompt"].get("id", ""))
    return m.group(1) if m else raw


def model_prices(alias: str = "chat-default") -> tuple[float, float]:
    """(input, output) USD per token for an alias, as the gateway prices it."""
    base = os.environ["GATEWAY_URL"].rstrip("/").removesuffix("/v1")
    r = httpx.get(f"{base}/model/info", headers={"Authorization": f"Bearer {os.environ['EVAL_KEY']}"}, timeout=10)
    r.raise_for_status()
    for m in r.json()["data"]:
        info = m.get("model_info") or {}
        if m["model_name"] == alias and info.get("input_cost_per_token") is not None:
            return info["input_cost_per_token"], info["output_cost_per_token"]
    raise SystemExit(f"Gateway has no price for {alias}: BLOCKED (can't check cost)")


def cost_check(app: str, rows: list[dict], candidate: str, production: str) -> tuple[bool, dict]:
    policy_file = ROOT / "prompts" / app / "policy.json"
    if not policy_file.exists():
        print("\nCost: no policy.json for this app, not checked")
        return True, {}
    policy = json.loads(policy_file.read_text(encoding="utf-8"))
    p_in, p_out = model_prices()

    # Average cost per request per version, from the tokens each call actually used.
    sums: dict = defaultdict(lambda: [0.0, 0])
    for r in rows:
        t = r.get("tokenUsage") or {}
        if t.get("total"):  # an API error has no tokens; it doesn't tell us the price of a request
            s = sums[version_of(r)]
            s[0] += t.get("prompt", 0) * p_in + t.get("completion", 0) * p_out
            s[1] += 1
    per_req = {v: c / n for v, (c, n) in sums.items()}
    if candidate not in per_req:
        print("\nCost: no successful calls to measure: BLOCKED (fail closed)")
        return False, {}

    monthly = per_req[candidate] * policy["expected_monthly_requests"]
    limit = policy["max_monthly_cost_usd"]
    ok = monthly <= limit
    print(f"\nCost {candidate}: ${per_req[candidate]:.7f}/request -> ${monthly:.2f}/month "
          f"at {policy['expected_monthly_requests']:,} requests (limit ${limit:.2f})  {'OK' if ok else 'FAIL'}")

    change = None
    if candidate != production and per_req.get(production):
        change = per_req[candidate] / per_req[production] - 1
        flag = change > policy["warn_cost_increase"]
        print(f"Cost vs production {production}: {change:+.0%}  "
              + (f"WARNING: above +{policy['warn_cost_increase']:.0%}" if flag else "OK"))
        if flag:  # a GitHub annotation in CI; plain text locally
            print(f"::warning title=Cost increase ({app})::{candidate} costs {change:+.0%} per request vs {production} "
                  f"(${monthly:.2f}/month projected)."
                  + (" Within the hard limit, but someone should agree to this." if ok else ""))
    return ok, {"cost_per_request_usd": round(per_req[candidate], 8), "projected_monthly_usd": round(monthly, 2),
                "cost_change_vs_baseline": None if change is None else round(change, 3)}


def gate(app: str, candidate: str, threshold: float, repeat: int, baseline: str | None = None) -> tuple[bool, dict]:
    # Baseline = what's in production now. Locally that's release.json; in CI the PR has
    # already changed release.json, so CI passes the main branch's version explicitly.
    production = baseline or load_release(app)["production"]
    if not (ROOT / "prompts" / app / "versions" / f"{candidate}.json").exists():
        raise SystemExit(f"No such prompt version: prompts/{app}/versions/{candidate}.json")

    versions = [candidate] if candidate == production else [production, candidate]
    rows = run_eval(app, versions, repeat)

    # results[version][test] = list of pass/fail across repeats (an API error counts as a fail)
    results: dict = defaultdict(lambda: defaultdict(list))
    if not rows:
        raise SystemExit("Eval returned no results: BLOCKED (fail closed)")
    for r in rows:
        results[version_of(r)][r["testCase"].get("description", "?")].append(bool(r["success"]))

    def majority(runs: list[bool]) -> bool:
        return sum(runs) > len(runs) / 2

    cand = results[candidate]
    passed = sum(sum(v) for v in cand.values())
    total = sum(len(v) for v in cand.values())
    rate = passed / total if total else 0.0
    regressions = [t for t, runs in results[production].items()
                   if candidate != production and majority(runs) and not majority(cand.get(t, []))]

    # Report
    cols = versions
    print("\n" + "test".ljust(40) + "".join(f"{c} ({'prod' if c == production else 'candidate'})".rjust(24) for c in cols))
    for t in sorted({t for v in cols for t in results[v]}):
        line = t[:39].ljust(40)
        for c in cols:
            runs = results[c].get(t, [])
            mark = "  << REGRESSION" if c == candidate and t in regressions else ""
            line += f"{sum(runs)}/{len(runs)}".rjust(24) + mark
        print(line)

    ok_rate = rate >= threshold
    ok_regress = not regressions
    print(f"\nCandidate {candidate}: {passed}/{total} = {rate:.0%}  (threshold {threshold:.0%})  {'OK' if ok_rate else 'FAIL'}")
    print(f"Regressions vs production {production}: {len(regressions)}  {'OK' if ok_regress else 'FAIL: ' + ', '.join(regressions)}")
    ok_cost, cost_evidence = cost_check(app, rows, candidate, production)
    ok = ok_rate and ok_regress and ok_cost
    print(f"\nGATE: {'PASSED' if ok else 'BLOCKED'}")
    evidence = {"pass_rate": round(rate, 3), "runs": total, "threshold": threshold,
                "baseline": production, "regressions": regressions, **cost_evidence}
    return ok, evidence


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("app")
    p.add_argument("candidate", nargs="?")
    p.add_argument("--threshold", type=float, default=0.9)
    p.add_argument("--repeat", type=int, default=3)
    p.add_argument("--promote", action="store_true")
    p.add_argument("--rollback", action="store_true")
    p.add_argument("--status", action="store_true")
    a = p.parse_args()

    release = load_release(a.app)
    if a.status:
        print(json.dumps(release, indent=2))
        return
    if a.rollback:
        if not release.get("previous"):
            raise SystemExit("Nothing to roll back to.")
        print(f"Rolling back {a.app}: {release['production']} -> {release['previous']}")
        # previous is cleared: rolling back twice must not silently re-release the bad version.
        save_release(a.app, {"production": release["previous"], "previous": None,
                             "promoted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                             "evidence": {"rolled_back_from": release["production"]}})
        return
    if not a.candidate:
        p.error("candidate version required")

    ok, evidence = gate(a.app, a.candidate, a.threshold, a.repeat)
    if ok and a.promote:
        if a.candidate == release["production"]:
            print(f"{a.candidate} is already production.")
        else:
            save_release(a.app, {"production": a.candidate, "previous": release["production"],
                                 "promoted_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
                                 "evidence": evidence})
            print(f"PROMOTED: {a.app} production is now {a.candidate} (previous: {release['production']})")
    elif a.promote:
        print("Not promoted.")
    sys.exit(0 if ok else 1)


if __name__ == "__main__":
    main()

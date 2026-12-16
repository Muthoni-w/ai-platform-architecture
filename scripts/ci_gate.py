"""CI entry point: decide what a pull request changes, then gate it.

  python scripts/ci_gate.py --base origin/main

For each app with prompts/<app>/release.json, compared with the base branch:

  1. Released prompt versions are IMMUTABLE. Editing or deleting a versions/*.json file that
     exists on the base branch fails: make a new version instead. Otherwise "v3" in the audit
     trail would no longer mean what was tested.
  2. Promotion (production changes to a new version): full gate, candidate vs base production.
  3. Rollback (production changes back to the base's `previous`): no eval. It was already in
     production, and speed matters during an incident.
  4. No release change: the CURRENT production version must still pass. This catches
     changes to the gateway config (e.g. an alias now pointing at another model) and new
     test cases that production fails.

Exit code 0 = every app passed; 1 = something blocked.
"""

import argparse
import json
import subprocess
import sys

from gate import ROOT, gate, load_release


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def base_release(base: str, app: str) -> dict | None:
    try:
        return json.loads(git("show", f"{base}:prompts/{app}/release.json"))
    except subprocess.CalledProcessError:
        return None  # app is new in this PR


def main() -> None:
    p = argparse.ArgumentParser()
    p.add_argument("--base", required=True, help="git ref of the target branch, e.g. origin/main")
    p.add_argument("--threshold", type=float, default=0.9)
    p.add_argument("--repeat", type=int, default=3)
    a = p.parse_args()

    apps = sorted(d.parent.name for d in (ROOT / "prompts").glob("*/release.json"))
    changed = git("diff", "--name-status", f"{a.base}...HEAD").splitlines()
    failures: list[str] = []

    for app in apps:
        print(f"\n===================== {app} =====================")

        # 1. Immutability of released versions
        for line in changed:
            status, *paths = line.split("\t")
            path = paths[0]
            if path.startswith(f"prompts/{app}/versions/") and status[0] in ("M", "D", "R"):
                failures.append(f"{app}: {path} was modified/deleted ({status}). Versions are immutable; add a new one.")
                print(f"BLOCKED: {path} changed ({status}). Released versions are immutable.")

        head, base = load_release(app), base_release(a.base, app)
        new_prod = head["production"]
        old_prod = base["production"] if base else None

        if old_prod and new_prod == old_prod:
            print(f"No release change ({new_prod}). Checking production still passes.")
            ok, _ = gate(app, new_prod, a.threshold, a.repeat, baseline=new_prod)
        elif base and new_prod == base.get("previous"):
            print(f"ROLLBACK {old_prod} -> {new_prod}: no eval (it was already in production).")
            ok = True
        else:
            print(f"PROMOTION {old_prod or '(new app)'} -> {new_prod}")
            ok, _ = gate(app, new_prod, a.threshold, a.repeat, baseline=old_prod or new_prod)

        if not ok:
            failures.append(f"{app}: gate blocked")

    print("\n" + ("CI GATE: PASSED" if not failures else "CI GATE: BLOCKED\n  " + "\n  ".join(failures)))
    sys.exit(1 if failures else 0)


if __name__ == "__main__":
    main()

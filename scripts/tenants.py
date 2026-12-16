"""Platform admin tool: manage app teams, keys and budgets on the gateway.

This is the CONTROL PLANE: it changes the rules. It uses the master key.
Apps never run this; they only get the keys it prints.

Usage (from the project folder):
  python scripts/tenants.py create-team app-a --models chat-default --budget 1 --rpm 10
  python scripts/tenants.py new-key app-a
  python scripts/tenants.py set-budget app-a 0.0005
  python scripts/tenants.py set-models app-a chat-default chat-backup
  python scripts/tenants.py info app-a
"""

import argparse
import json
import os

import httpx
from dotenv import load_dotenv

load_dotenv()

GATEWAY = os.environ["GATEWAY_URL"]
ADMIN = {"Authorization": f"Bearer {os.environ['LITELLM_MASTER_KEY']}"}


def call(method: str, path: str, **kwargs) -> dict:
    r = httpx.request(method, f"{GATEWAY}{path}", headers=ADMIN, timeout=30, **kwargs)
    if r.is_error:
        raise SystemExit(f"{r.status_code} from {path}: {r.text}")
    return r.json()


def create_team(a):
    # A "team" = one application. Budget and rate limit apply to every key the team owns.
    call("POST", "/team/new", json={
        "team_id": a.team,
        "team_alias": a.team,
        "models": a.models,        # the ONLY aliases this app may request
        "max_budget": a.budget,    # USD, per budget period
        "budget_duration": "30d",  # spend resets every 30 days
        "rpm_limit": a.rpm,        # requests per minute
    })
    print(f"Team '{a.team}' created: models={a.models}, budget=${a.budget}/30d, rpm={a.rpm}")


def new_key(a):
    # Keys belong to a team. Revoking one key doesn't affect other apps.
    res = call("POST", "/key/generate", json={"team_id": a.team, "key_alias": f"{a.team}-dev"})
    print(f"New key for '{a.team}' (shown once, put it in .env):\n{res['key']}")


def set_budget(a):
    call("POST", "/team/update", json={"team_id": a.team, "max_budget": a.budget})
    print(f"Team '{a.team}' budget set to ${a.budget}")


def set_models(a):
    call("POST", "/team/update", json={"team_id": a.team, "models": a.models})
    print(f"Team '{a.team}' models set to {a.models}")


def info(a):
    t = call("GET", "/team/info", params={"team_id": a.team})["team_info"]
    print(json.dumps({k: t.get(k) for k in
                      ("team_id", "models", "spend", "max_budget", "budget_duration", "rpm_limit")}, indent=2))


p = argparse.ArgumentParser()
sub = p.add_subparsers(required=True)

s = sub.add_parser("create-team"); s.set_defaults(fn=create_team)
s.add_argument("team"); s.add_argument("--models", nargs="+", required=True)
s.add_argument("--budget", type=float, required=True); s.add_argument("--rpm", type=int, default=10)

s = sub.add_parser("new-key"); s.set_defaults(fn=new_key); s.add_argument("team")

s = sub.add_parser("set-budget"); s.set_defaults(fn=set_budget)
s.add_argument("team"); s.add_argument("budget", type=float)

s = sub.add_parser("set-models"); s.set_defaults(fn=set_models)
s.add_argument("team"); s.add_argument("models", nargs="+")

s = sub.add_parser("info"); s.set_defaults(fn=info); s.add_argument("team")

args = p.parse_args()
args.fn(args)

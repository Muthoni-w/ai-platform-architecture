"""App B: ticket field extractor, with app-level tracing.

Same gateway as App A, but a separate tenant: its own key, budget and allowed models.
Governance choice: App B's data is NOT approved for Google, so its team only has
`chat-default` and gets no Gemini fallback.

Tracing (step 3b): App B creates the trace. The gateway attaches its record of the LLM call
UNDER App B's trace, so one request shows up as one tree:

  extract-ticket-fields          (App B)
  ├── gateway call: chat-default (gateway: model, tokens, cost)
  └── validate-output            (App B: did the JSON have what we need?)

Usage:
  python app_b/main.py              normal run (prompt version from prompts/app_b/release.json)
  python app_b/main.py --break      use a bad prompt version, to see a failure in the trace
"""

import json
import os
import sys
from pathlib import Path

from dotenv import load_dotenv

load_dotenv()  # before get_client(): it reads the LANGFUSE_* variables

from langfuse import get_client, observe, propagate_attributes  # noqa: E402
from openai import OpenAI  # noqa: E402

langfuse = get_client()

client = OpenAI(
    base_url=os.environ["GATEWAY_URL"],
    api_key=os.environ["APP_B_KEY"],  # App B's own key, never App A's
    max_retries=0,                    # retries are the gateway's job
)

# Prompts live in prompts/app_b/versions/<version>.json, shared with the evals (evals/app_b/),
# so what is tested is exactly what runs. The version is recorded on every trace.
# Which version is live is NOT decided here: prompts/app_b/release.json says, and only
# scripts/gate.py changes it (after the eval passes).
# v2-broken is a deliberate "regression": a key renamed in the prompt, which App B can't handle.
PROMPT_DIR = Path(__file__).resolve().parent.parent / "prompts" / "app_b"


def production_version() -> str:
    return json.loads((PROMPT_DIR / "release.json").read_text(encoding="utf-8"))["production"]


def build_messages(prompt_version: str, ticket: str) -> list[dict]:
    template = json.loads((PROMPT_DIR / "versions" / f"{prompt_version}.json").read_text(encoding="utf-8"))
    return [{**m, "content": m["content"].replace("{{ticket}}", ticket)} for m in template]

SAMPLE_TICKET = (
    "Hi, our production line scanner stopped syncing orders since this morning. "
    "We've restarted it twice. Orders are piling up and we ship at 3pm today."
)

REQUIRED = {"product", "category", "blocking_production"}


def call_gateway(ticket: str, prompt_version: str) -> str:
    response = client.chat.completions.create(
        model="chat-default",
        response_format={"type": "json_object"},
        messages=build_messages(prompt_version, ticket),
        # LiteLLM-specific field (not part of OpenAI's API, hence extra_body).
        # Tells the gateway: put your record of this call inside MY trace, under MY current step.
        extra_body={"metadata": {
            "existing_trace_id": langfuse.get_current_trace_id(),
            "parent_observation_id": langfuse.get_current_observation_id(),
            "generation_name": "gateway call: chat-default",
            "version": prompt_version,
        }},
    )
    print(f"[tokens: {response.usage.total_tokens}, prompt: {prompt_version}]")
    return response.choices[0].message.content


@observe(name="validate-output")
def validate(raw: str) -> dict:
    # An exception here marks this step as ERROR in Langfuse, which the gateway can't see:
    # from the gateway's side, the LLM call succeeded.
    fields = json.loads(raw)
    missing = REQUIRED - fields.keys()
    if missing:
        raise ValueError(f"model output missing fields: {sorted(missing)}")
    return fields


@observe(name="extract-ticket-fields")
def extract(ticket: str, prompt_version: str) -> dict:
    with propagate_attributes(tags=["app-b"], version=prompt_version, metadata={"app": "app-b"}):
        raw = call_gateway(ticket, prompt_version)
        return validate(raw)


if __name__ == "__main__":
    args = sys.argv[1:]
    version = "v2-broken" if "--break" in args else production_version()
    ticket = " ".join(a for a in args if a != "--break") or SAMPLE_TICKET
    try:
        print(json.dumps(extract(ticket, version), indent=2))
    finally:
        # Traces are sent in the background. A short script must flush before exiting,
        # or its traces are lost: the same trade-off you saw at the gateway.
        langfuse.flush()

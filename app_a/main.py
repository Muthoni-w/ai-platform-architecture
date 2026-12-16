"""App A: support ticket summarizer.

It talks to the gateway, not to OpenAI. It knows only:
  - where the gateway is (GATEWAY_URL)
  - its key for the gateway
  - the alias it wants ("chat-default")
It does NOT know which provider or model answers.
"""

import os
import sys

from dotenv import load_dotenv
from openai import OpenAI  # OpenAI's SDK, used only as an HTTP client: LiteLLM speaks the same API

load_dotenv()

client = OpenAI(
    base_url=os.environ["GATEWAY_URL"],
    api_key=os.environ["APP_A_KEY"],  # App A's own key: limited models, budget and rate limit
    # Retries are the gateway's job now. If the app retried too, attempts would multiply
    # (3 app tries x 3 gateway tries = 9 calls to a struggling provider for one request).
    max_retries=0,
)

# The prompt lives in code, versioned by Git. That's enough for now.
SYSTEM_PROMPT = (
    "You summarize customer support tickets for an internal team. "
    "Reply with one sentence describing the problem, then one line starting "
    "'Urgency:' with low, medium or high."
)

SAMPLE_TICKET = (
    "Hi, our production line scanner stopped syncing orders since this morning. "
    "We've restarted it twice. Orders are piling up and we ship at 3pm today."
)


def summarize(ticket: str) -> str:
    response = client.chat.completions.create(
        model="chat-default",  # an alias, not a vendor model name
        messages=[
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": ticket},
        ],
    )
    # The gateway reports which real model answered: useful for seeing the alias in action.
    print(f"[answered by: {response.model}, tokens: {response.usage.total_tokens}]")
    return response.choices[0].message.content


if __name__ == "__main__":
    ticket = " ".join(sys.argv[1:]) or SAMPLE_TICKET
    print(summarize(ticket))

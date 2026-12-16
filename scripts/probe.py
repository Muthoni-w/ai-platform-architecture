"""Send N small requests through the gateway as one app and show what happened to each.

Used in incident drills: who answered, how long it took, and what failed.

  python scripts/probe.py APP_A_KEY 8
  python scripts/probe.py APP_B_KEY 3
"""

import os
import sys
import time

from dotenv import load_dotenv
from openai import OpenAI, APIStatusError, APIConnectionError, APITimeoutError

load_dotenv()

key_var = sys.argv[1]
count = int(sys.argv[2]) if len(sys.argv) > 2 else 5

# Same client settings as the apps: retries are the gateway's job.
client = OpenAI(base_url=os.environ["GATEWAY_URL"], api_key=os.environ[key_var], max_retries=0, timeout=120)

print(f"{'#':>2}  {'result':<8} {'seconds':>7}  answered by / error")
for i in range(1, count + 1):
    start = time.perf_counter()
    try:
        r = client.chat.completions.create(
            model="chat-default",
            messages=[{"role": "user", "content": "Reply with the single word: ok"}],
            max_tokens=5,
        )
        outcome, detail = "ok", r.model
    except APIStatusError as e:
        outcome, detail = f"HTTP {e.status_code}", str(e.message)[:90]
    except (APIConnectionError, APITimeoutError) as e:
        outcome, detail = "no-conn", type(e).__name__
    print(f"{i:>2}  {outcome:<8} {time.perf_counter() - start:>7.1f}  {detail}")

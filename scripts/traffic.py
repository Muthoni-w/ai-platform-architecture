"""Simulated production traffic for App B: real App B code, real gateway, real Langfuse traces.

  python scripts/traffic.py 10

The tickets are NOT the eval set: production never looks exactly like your tests.
App B reads release.json on every request, so a release (or rollback) takes effect mid-run.
"""

import itertools
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "app_b"))
import main as app_b  # noqa: E402

TICKETS = [
    "Label printer on packing line 2 prints blank labels. Packing has stopped, truck leaves at 4pm.",
    "Can we get a copy of last month's invoice? Our accountant needs it.",
    "The supplier portal times out when I upload a CSV larger than 5MB. Small files work.",
    "Forklift battery charger shows error E4 and won't charge. We have a spare forklift for now.",
    "Who do I talk to about adding two new users to the reporting tool?",
    "Robot arm on cell 5 stopped mid-cycle with a servo fault. Whole assembly line is down.",
    "We were charged the old price after the contract renewal. Please refund the difference.",
    "The tablet app logs me out every few minutes on the warehouse floor.",
    "Is the training session on the new MES moved to Thursday?",
    "Barcode scanners at receiving can't connect to Wi-Fi since this morning. Receiving is halted.",
]

count = int(sys.argv[1]) if len(sys.argv) > 1 else 10
errors = 0
print(f"{'#':>2}  {'version':<10} {'result':<6} blocking  detail")
for i, ticket in zip(range(1, count + 1), itertools.cycle(TICKETS)):
    version = app_b.production_version()
    try:
        out = app_b.extract(ticket, version)
        print(f"{i:>2}  {version:<10} {'ok':<6} {str(out['blocking_production']):<8}  {out['category']}: {out['product'][:40]}")
    except Exception as e:  # the app's caller would see an error here
        errors += 1
        print(f"{i:>2}  {version:<10} {'ERROR':<6} {'-':<8}  {str(e)[:70]}")
app_b.langfuse.flush()
print(f"\n{count - errors}/{count} ok")

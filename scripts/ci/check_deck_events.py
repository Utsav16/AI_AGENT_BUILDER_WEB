"""CI: check that a scripted Deck session answered.

Reads the events file written by `webpilot deck --events FILE --script "Brief me;;Is the Laptop Stand cheaper on
DemoShop or MarketPlace?"` and checks for the briefing and the price comparison.
"""

import json
import sys

WANT = "MarketPlace is cheaper by $3.49"

with open(sys.argv[1], encoding="utf-8") as f:
    events = json.load(f)["events"]
briefs = [e.get("text") for e in events if e.get("type") == "brief"]
answers = [e.get("text") or "" for e in events if e.get("type") == "done" and e.get("ok")]
print("briefing:", briefs[:1])
print("answers:", answers)
if not briefs or not any(WANT in a for a in answers):
    print(f"::error title=deck window::expected a briefing and an answer containing '{WANT}'")
    sys.exit(1)
print("The Deck opened in a window and answered.")

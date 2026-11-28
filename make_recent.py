#!/usr/bin/env python3
"""Builds recent.json from new_log.jsonl after each scan.

recent.json lists every reportable new posting (no skip_reason) first seen in the
last 72 hours, newest first, so a reader that checks hourly misses nothing between
10-minute runs. Also trims new_log.jsonl to the last 30 days.
"""
import json, os, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
LOG = os.path.join(HERE, "new_log.jsonl")
LATEST = os.path.join(HERE, "latest.json")
OUT = os.path.join(HERE, "recent.json")
now = time.time()

def ts(s):
    try:
        return time.mktime(time.strptime(s[:16], "%Y-%m-%dT%H:%M")) - time.timezone
    except Exception:
        return 0

rows = []
if os.path.exists(LOG):
    for line in open(LOG):
        try:
            rows.append(json.loads(line))
        except Exception:
            pass
keep = [r for r in rows if now - ts(r.get("first_seen_utc", "")) < 30 * 86400]
with open(LOG + ".tmp", "w") as f:
    for r in keep:
        f.write(json.dumps(r) + "\n")
os.replace(LOG + ".tmp", LOG)

recent = [r for r in keep if not r.get("skip_reason") and now - ts(r.get("first_seen_utc", "")) < 72 * 3600]
recent.sort(key=lambda r: r.get("first_seen_utc", ""), reverse=True)
last = {}
try:
    lt = json.load(open(LATEST))
    src = lt.get("sources", {})
    direct = {k: v for k, v in src.items() if k.startswith("direct:")}
    last = {"run_utc": lt.get("run_utc"), "elapsed_s": lt.get("elapsed_s"), "new_count": lt.get("new_count"),
            "errors": lt.get("errors"), "blocked_families": lt.get("blocked_families"),
            "direct_boards_ok": sum(v.get("ok", 0) for v in direct.values()),
            "direct_boards_errors": sum(v.get("errors", 0) for v in direct.values()),
            "direct_boards_blocked": sum(v.get("blocked", 0) for v in direct.values())}
except Exception as e:
    last = {"error": "latest.json unreadable: %s" % e}
json.dump({"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "window_hours": 72,
           "last_run": last, "count": len(recent), "items": recent}, open(OUT, "w"), indent=1)
print(json.dumps(last))

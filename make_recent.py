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

# jobright's posting dates are unreliable: rows known only from jobright carry no posting date
# (scan.py no longer takes one from jobright; this clears rows logged before that change)
for r in keep:
    src = r.get("source") or []
    if src and all(str(x).startswith("jobright") for x in src) and r.get("posted_utc"):
        r["posted_utc"] = None
        r["posted_hours_ago"] = None
        r["posted_precision"] = "none"

def is_backfill(r):
    # older postings the scanner only just started seeing (new board, looser filter): digest, not alert
    return bool(r.get("backfill")) or (r.get("posted_hours_ago") or 0) > 48

# Stateless delivery: each row gets published_utc the first time it appears in recent.json, plus the
# hourly and half-hourly slot it belongs to. A routine that runs once per slot reports exactly the rows
# whose slot is the one it is running for, so nothing repeats and nothing is skipped, with no state.
NOW_MIN = time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(now))
migrating = not any(r.get("published_utc") for r in keep)
def iso(t):
    return time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(t))
def ceil_to(t, step):
    return -(-int(t) // step) * step
for r in keep:
    if not r.get("published_utc"):
        # first rollout: alerts already sent from first_seen keep that time; the held backfill goes out once now
        r["published_utc"] = r.get("first_seen_utc") if (migrating and not is_backfill(r) and r.get("first_seen_utc")) else NOW_MIN
    p = ts(r["published_utc"])
    r["due_hour_utc"] = iso(ceil_to(p, 3600))
    r["due_half_hour_utc"] = iso(ceil_to(p, 1800))
    # crucial rows go out at the next :00 or :30, everything else at the next :00
    r["send_slot_utc"] = r["due_half_hour_utc"] if r.get("crucial") else r["due_hour_utc"]

with open(LOG + ".tmp", "w") as f:
    for r in keep:
        f.write(json.dumps(r) + "\n")
os.replace(LOG + ".tmp", LOG)

recent = [r for r in keep if not r.get("skip_reason") and now - ts(r.get("published_utc") or r.get("first_seen_utc", "")) < 72 * 3600]
recent.sort(key=lambda r: (r.get("published_utc", ""), r.get("first_seen_utc", "")), reverse=True)
fresh = [r for r in recent if not is_backfill(r)]
backfill = [r for r in recent if is_backfill(r)]
last = {}
try:
    lt = json.load(open(LATEST))
    src = lt.get("sources", {})
    direct = {k: v for k, v in src.items() if k.startswith("direct:")}
    last = {"run_utc": lt.get("run_utc"), "elapsed_s": lt.get("elapsed_s"), "new_count": lt.get("new_count"),
            "errors": lt.get("errors"), "blocked_families": lt.get("blocked_families"), "skipped_out_of_time": lt.get("skipped_out_of_time"),
            "direct_boards_ok": sum(v.get("ok", 0) for v in direct.values()),
            "direct_boards_errors": sum(v.get("errors", 0) for v in direct.values()),
            "direct_boards_blocked": sum(v.get("blocked", 0) for v in direct.values())}
except Exception as e:
    last = {"error": "latest.json unreadable: %s" % e}
# board health for top-tier and pursuing companies, so a reader can see if a key board is failing
health = []
try:
    import importlib.util
    spec = importlib.util.spec_from_file_location("tiers", os.path.join(HERE, "tiers.py"))
    tiers = importlib.util.module_from_spec(spec); spec.loader.exec_module(tiers)
    pursuing = {n.lower() for n in tiers.PURSUING}
    bs = json.load(open(os.path.join(HERE, "board_state.json")))
    reg = json.load(open(os.path.join(HERE, "companies.json")))
    for c in reg["companies"]:
        if not (c.get("tier") in ("A+", "A", "A-", "B+") or c["name"].lower() in pursuing):
            continue
        for b in c.get("boards", []):
            if b.get("disabled"):
                continue
            bk = b.get("key") or json.dumps({k: v for k, v in b.items() if k in ("ats", "slug", "host", "tenant", "site")}, sort_keys=True)
            st = bs.get(bk, {})
            ok_t, err_t = st.get("ok") or 0, st.get("err_t") or 0
            health.append({"company": c["name"], "ats": b.get("ats"), "ok": bool(ok_t) and ok_t >= err_t,
                           "postings": st.get("n"), "err": "" if ok_t >= err_t else (st.get("err") or "never fetched")[-120:]})
    # every board, compact, no timestamps (so the committed file only changes when a status flips)
    allb = []
    for c in reg["companies"]:
        if not c.get("scan", True):
            continue
        for b in c.get("boards", []):
            if b.get("disabled"):
                continue
            bk = b.get("key") or json.dumps({k: v for k, v in b.items() if k in ("ats", "slug", "host", "tenant", "site")}, sort_keys=True)
            st = bs.get(bk, {})
            ok_t, err_t = st.get("ok") or 0, st.get("err_t") or 0
            ok = bool(ok_t) and ok_t >= err_t
            allb.append([c["name"], c.get("tier") or "", b.get("ats"), b.get("slug") or b.get("host") or "", 1 if ok else 0,
                         st.get("n") if ok else (st.get("err") or "never fetched").split(": ", 1)[-1][-80:]])
    json.dump({"columns": ["company", "tier", "ats", "board", "ok", "postings_or_error"], "boards": allb},
              open(os.path.join(HERE, "board_health.json"), "w"), separators=(",", ":"))
except Exception as e:
    health = [{"error": "health unavailable: %s" % e}]
last["key_boards_failing"] = sorted({h["company"] for h in health if h.get("ok") is False})

SEND_RULE = ("S = (now UTC - 10 min) rounded down to :00 or :30. Send every row of items and backfill whose "
             "send_slot_utc == S (backfill rows as one digest). Run at :20 (hourly) and :50 (crucial check).")
json.dump({"generated_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(now)), "window_hours": 72, "send_rule": SEND_RULE,
           "last_run": last, "key_boards": health, "count": len(fresh), "items": fresh,
           "backfill_count": len(backfill), "backfill": backfill}, open(OUT, "w"), indent=1)
print(json.dumps(last))
print(json.dumps([h for h in health if not h.get('ok')], indent=0)[:3000])

#!/usr/bin/env python3
"""Adds boards that tools/discover.py found and tested to manual_boards.json (for future registry builds)
and to companies.json (so the next scan uses them). Input: a JSON list of {"company", "board"}."""
import json, os, sys, time
HERE = os.path.dirname(os.path.abspath(__file__)); ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
import scan
KEYS = ("ats", "slug", "host", "tenant", "site", "domain", "path", "website_path")
def bkey(b): return tuple((k, b.get(k)) for k in KEYS)
adds = json.load(open(sys.argv[1]))
man = json.load(open(os.path.join(ROOT, "manual_boards.json")))
reg = json.load(open(os.path.join(ROOT, "companies.json")))
by = {scan.norm_company(c["name"]): c for c in reg["companies"]}
stamp = time.strftime("%Y-%m-%d")
for a in adds:
    b = {k: v for k, v in a["board"].items() if k in KEYS}
    ml = man.setdefault(a["company"], [])
    if bkey(b) not in {bkey(x) for x in ml}:
        ml.append(dict(b, found=f"discover {stamp}"))
    c = by.get(scan.norm_company(a["company"]))
    if not c:
        print("not in registry:", a["company"]); continue
    have = {bkey(x): x for x in c["boards"]}
    if bkey(b) in have:
        have[bkey(b)].pop("disabled", None)
    else:
        nb = dict(b, evidence={"postings": 0, "last_posting_utc": 0, "sources": ["discover"]}, verified=f"discover {stamp}: returned jobs")
        if b["ats"] == "workday":
            nb["queries"] = ["internship", "intern", "co-op"]
        c["boards"].append(nb)
    c["scan"] = True
    print("ok", a["company"], b)
json.dump(man, open(os.path.join(ROOT, "manual_boards.json"), "w"), indent=1)
scan.atomic_write(os.path.join(ROOT, "companies.json"), reg)

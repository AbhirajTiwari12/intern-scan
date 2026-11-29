#!/usr/bin/env python3
"""Finds working job boards for companies that have none (run by the discover workflow, on GitHub's runner).

Input: tools/candidates.json, a list of {"company": name, "boards": [explicit board dicts], "auto": true}.
For each company it tries the explicit boards, plus (with "auto") name-derived slugs on Greenhouse, Ashby,
Lever, SmartRecruiters and Workable, and Workday tenants on the usual wd hosts (the site name is read from
the redirect of the tenant's root page). Every candidate is fetched with scan.py's own fetchers, so a board
that works here works in the scan. Prints one JSON line per working board: FOUND {...}, and MISS lines.
"""
import json, os, re, sys, time, urllib.parse, urllib.request, urllib.error, concurrent.futures as cf
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import scan

def variants(name):
    n = re.sub(r"\(.*?\)", "", name).replace("&", "and")
    base = re.sub(r"[^a-z0-9 ]", "", n.lower()).split()
    out = []
    if base:
        out += ["".join(base), "-".join(base), base[0]]
        core = [w for w in base if w not in ("inc", "the", "corp", "corporation", "company", "co", "group", "llc")]
        if core:
            j = "".join(core)
            out += [j, j + "inc", j + "jobs", j + "careers", j + "hq"]
            if core[-1] not in ("ai", "labs", "technologies", "tech", "systems"):
                out += [j + "ai", j + "labs", j + "technologies", j + "tech", j + "systems"]
    return [v for v in dict.fromkeys(out) if len(v) >= 2]

WD = ["wd1", "wd3", "wd5", "wd12", "wd103", "wd108", "wd501"]
UA = scan.UA

class NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(newurl, code, msg, headers, fp)
NOREDIR = urllib.request.build_opener(NoRedir)

def wd_site(host):
    """Workday redirects a tenant's root page to its default career site; read the site from the redirect."""
    url = f"https://{host}/"
    for _ in range(5):
        try:
            with NOREDIR.open(urllib.request.Request(url, headers={"User-Agent": UA}), timeout=12) as r:
                body = r.read(300000).decode("utf-8", "replace")
            m = re.search(r'myworkdayjobs\.com/(?:[a-z]{2}-[A-Z]{2}/)?([A-Za-z0-9_\-]+)', body)
            return m.group(1) if m and m.group(1).lower() not in ("wday", "community") else None
        except urllib.error.HTTPError as e:
            if e.code not in (301, 302, 303, 307, 308):
                return None
            loc = e.headers.get("Location") or ""
            segs = [x for x in urllib.parse.urlparse(loc).path.split("/") if x]
            if segs and re.fullmatch(r"[a-z]{2}-[A-Z]{2}", segs[0]):
                segs = segs[1:]
            if segs and segs[0].lower() not in ("wday", "community", "login"):
                return segs[0]
            url = loc if loc.startswith("http") else f"https://{host}{loc or '/'}"
        except Exception:
            return None
    return None

def try_board(b):
    try:
        items = list(scan.ATS[b["ats"]](dict(b)))
    except Exception as e:
        return None, f"{type(e).__name__} {str(e)[:80]}"
    if not items:
        return None, "0 jobs"
    intern = [i for i in items if scan.INTERN_RE.search(i.get("title", ""))]
    return {"n": len(items), "intern": len(intern), "sample": [(i.get("title", "")[:70], (i.get("location") or "")[:40]) for i in (intern or items)[:3]],
            "dated": sum(1 for i in items if i.get("posted"))}, ""

def gh_name(slug):
    try:
        return scan.get_json(f"https://boards-api.greenhouse.io/v1/boards/{slug}", timeout=10).get("name")
    except Exception:
        return None

def candidates_for(c):
    out = list(c.get("boards") or [])
    if c.get("auto", True):
        for v in variants(c["company"]) + [re.sub(r"[^a-z0-9]", "", a.lower()) for a in c.get("aliases", [])]:
            out += [{"ats": "greenhouse", "slug": v}, {"ats": "ashby", "slug": v}, {"ats": "lever", "slug": v}]
        for v in variants(c["company"])[:2]:
            out += [{"ats": "smartrecruiters", "slug": v}, {"ats": "workable", "slug": v}]
    return out

def run_company(c):
    found, tried = [], 0
    cands = candidates_for(c)
    # Workday: explicit hosts without a site, plus tenant guesses
    wd_hosts = [b["host"] for b in cands if b.get("ats") == "workday" and not b.get("site")]
    if c.get("wd_auto", c.get("auto", True)) and not c.get("wd_sites"):
        for t in (c.get("wd_tenants") or variants(c["company"])[:2]):
            wd_hosts += [f"{t}.{w}.myworkdayjobs.com" for w in WD]
    cands = [b for b in cands if not (b.get("ats") == "workday" and not b.get("site"))]
    # Workday site-name guesses: the tenant root page now answers 406, so sites can't be read from a redirect
    for t in (c.get("wd_tenants") or []) if c.get("wd_sites") else []:
        T = t[:1].upper() + t[1:]
        for w in c.get("wd_hosts") or ["wd1", "wd3", "wd5", "wd12"]:
            for site in dict.fromkeys(x.format(t=t, T=T) for x in c["wd_sites"]):
                cands.append({"ats": "workday", "host": f"{t}.{w}.myworkdayjobs.com", "tenant": t, "site": site, "max_results": 40})
    for host in dict.fromkeys(wd_hosts):
        site = wd_site(host)
        tried += 1
        if site:
            cands.append({"ats": "workday", "host": host, "tenant": host.split(".")[0], "site": site})
    seen = set()
    for b in cands:
        k = json.dumps(b, sort_keys=True)
        if k in seen:
            continue
        seen.add(k)
        tried += 1
        res, err = try_board(b)
        if res:
            if b["ats"] == "greenhouse":
                res["board_name"] = gh_name(b["slug"])
            found.append({"company": c["company"], "board": b, **res})
        elif b in (c.get("boards") or []):
            print("MISS", json.dumps({"company": c["company"], "board": b, "err": err}), flush=True)
    return c["company"], found, tried

def main():
    cands = json.load(open(sys.argv[1]))
    t0 = time.time()
    with cf.ThreadPoolExecutor(max_workers=int(os.environ.get("WORKERS", "16"))) as ex:
        for name, found, tried in ex.map(run_company, cands):
            for f in found:
                print("FOUND", json.dumps(f), flush=True)
            if not found:
                print("NONE", json.dumps({"company": name, "tried": tried}), flush=True)
    print("done in %ds" % (time.time() - t0))

if __name__ == "__main__":
    main()

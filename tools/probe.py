#!/usr/bin/env python3
"""Debug helper run by the probe workflow: tries ATS endpoints and prints status + a short body sample."""
import json, sys, urllib.request, urllib.error
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
           "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
class NoRedir(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *a, **k):
        return None
NOREDIR = urllib.request.build_opener(NoRedir)

import re
SKEL = {}
def go(label, url, data=None, headers=None, noredirect=False, grep=None):
    h = dict(BROWSER); h.update(headers or {})
    body = json.dumps(data).encode() if data is not None else None
    if body: h["Content-Type"] = "application/json"
    try:
        opener = NOREDIR.open if noredirect else urllib.request.urlopen
        with opener(urllib.request.Request(url, data=body, headers=h), timeout=20) as r:
            b = r.read()
            print("OK ", r.status, label, len(b), b[:300].decode("utf-8", "replace").replace("\n", " "))
            if grep:
                txt = b.decode("utf-8", "replace")
                for m in list(dict.fromkeys(re.findall(grep, txt)))[:40]:
                    m = m if isinstance(m, str) else " | ".join(m)
                    if SKEL.get(label):
                        m = re.sub(r'"(?:[^"\\]|\\.){80,}"', lambda x: '"<%d chars>"' % len(x.group(0)), m)
                        print("   GREP", label, m[:SKEL[label]])
                    else:
                        print("   GREP", label, m[:240])
    except urllib.error.HTTPError as e:
        if e.code in (301, 302, 303, 307, 308):
            print("RED", e.code, label, e.headers.get("Location")); return
        print("ERR", e.code, label, e.read()[:300].decode("utf-8", "replace").replace("\n", " "))
    except Exception as e:
        print("EXC", label, type(e).__name__, e)
tests = json.load(open(sys.argv[1]))
import time
for t in tests:
    if t.get("skel"):
        SKEL[t["label"]] = t["skel"]
    go(t["label"], t["url"], t.get("data"), t.get("headers"), t.get("noredirect", False), t.get("grep"))
    if "myworkdayjobs" in t["url"]:
        time.sleep(1.5)

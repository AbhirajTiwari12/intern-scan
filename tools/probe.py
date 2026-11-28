#!/usr/bin/env python3
"""Debug helper run by the probe workflow: tries ATS endpoints and prints status + a short body sample."""
import json, sys, urllib.request, urllib.error
BROWSER = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/130.0 Safari/537.36",
           "Accept": "application/json, text/plain, */*", "Accept-Language": "en-US,en;q=0.9"}
def go(label, url, data=None, headers=None):
    h = dict(BROWSER); h.update(headers or {})
    body = json.dumps(data).encode() if data is not None else None
    if body: h["Content-Type"] = "application/json"
    try:
        with urllib.request.urlopen(urllib.request.Request(url, data=body, headers=h), timeout=20) as r:
            b = r.read()
            print("OK ", r.status, label, len(b), b[:300].decode("utf-8", "replace").replace("\n", " "))
    except urllib.error.HTTPError as e:
        print("ERR", e.code, label, e.read()[:300].decode("utf-8", "replace").replace("\n", " "))
    except Exception as e:
        print("EXC", label, type(e).__name__, e)
tests = json.load(open(sys.argv[1]))
for t in tests:
    go(t["label"], t["url"], t.get("data"), t.get("headers"))

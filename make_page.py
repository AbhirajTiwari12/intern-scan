#!/usr/bin/env python3
"""Builds site/index.html (the GitHub Pages list) from recent.json after each scan.

Lists every fresh posting (recent.json `items`, no backfill, no skip_reason) posted in the
last 24 hours, newest first, with its apply link. Critical companies go in a section on top.
"""
import html, json, os, re, time

HERE = os.path.dirname(os.path.abspath(__file__))
OUT_DIR = os.path.join(HERE, "site")
now = time.time()

# Whole-name matching: a name must not touch another letter on either side, so
# "San Francisco" never matches Cisco and "Applied" never matches Apple.
CRITICAL = [
    "Microsoft", "Amazon", "AWS", "IBM", "Google", "Alphabet", "Apple", "Meta",
    "NVIDIA", "Intel", "AMD", "Advanced Micro Devices", "Qualcomm", "Texas Instruments", "Micron",
    "Analog Devices", "Marvell", "Broadcom", "Samsung", "Arm", "Synopsys", "Cadence",
    "Applied Materials", "KLA", "Lam Research",
    "Cisco", "Oracle", "Salesforce", "Adobe", "Dell", "HP", "HP Inc", "Hewlett-Packard", "HPE",
    "Hewlett Packard Enterprise",
    "Capital One", "JPMorgan", "JP Morgan", "J.P. Morgan", "JPMorgan Chase",
    "Lockheed Martin", "Lockheed", "RTX", "Raytheon", "Collins Aerospace", "Pratt & Whitney",
    "Northrop Grumman", "Boeing", "GE", "GE Aerospace", "GE Vernova", "GE HealthCare",
    "General Electric", "Honeywell", "SpaceX",
    "GM", "General Motors", "Ford", "Ford Motor", "Tesla", "Siemens", "Bosch", "Robert Bosch",
    "Etched", "Reliable Robotics", "d_model", "d-model", "Figma", "ASML",
]
_short = [n for n in CRITICAL if len(n) <= 4]          # case-sensitive: GE, HP, GM, Arm, Lam, Meta...
_long = [n for n in CRITICAL if len(n) > 4]
CRIT_SHORT = re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(map(re.escape, _short)))
CRIT_LONG = re.compile(r"(?<![A-Za-z])(?:%s)(?![A-Za-z])" % "|".join(map(re.escape, _long)), re.I)

def is_critical(r):
    c = r.get("company") or ""
    return bool(r.get("crucial")) or bool(CRIT_SHORT.search(c) or CRIT_LONG.search(c))

def ts(s):
    try:
        return time.mktime(time.strptime(s[:16], "%Y-%m-%dT%H:%M")) - time.timezone
    except Exception:
        return 0

GROUP_LABELS = {"top": "Top tier (B+ or above)", "1": "Group 1 (B to C tier)", "2": "Group 2 (C- tier)",
                "3": "Group 3 (smaller company)", "4": "Group 4 (big non-tech company)"}

def esc(s):
    return html.escape(str(s or ""), quote=True)

d = json.load(open(os.path.join(HERE, "recent.json")))
rows = []
for r in d.get("items", []):
    if r.get("skip_reason"):
        continue
    posted = ts(r.get("posted_utc") or "") or ts(r.get("first_seen_utc") or "")
    if not posted or now - posted > 24 * 3600:
        continue
    r["_posted"] = posted
    rows.append(r)
rows.sort(key=lambda r: (r["_posted"], r.get("first_seen_utc", "")), reverse=True)
crit = [r for r in rows if is_critical(r)]
other = [r for r in rows if not is_critical(r)]

def row_html(r):
    url = r.get("url") or ""
    title = esc(r.get("title"))
    link = '<a href="%s" target="_blank" rel="noopener noreferrer">%s</a>' % (esc(url), title) if url.startswith("https://") else title
    exact = r.get("posted_precision") == "exact"
    posted = '<time data-utc="%s" data-mode="%s">%s</time>' % (
        esc(r.get("posted_utc") or r.get("first_seen_utc")), "time" if exact else "day",
        esc((r.get("posted_utc") or r.get("first_seen_utc") or "")[:16].replace("T", " ") + " UTC"))
    found = '<time data-utc="%s" data-mode="time">%s</time>' % (esc(r.get("first_seen_utc")), esc((r.get("first_seen_utc") or "").replace("T", " ")))
    comp = esc(r.get("company"))
    if is_critical(r):
        comp = "<strong>%s</strong>" % comp
    note = ""
    if r.get("eligibility") == "us_person":
        note = '<span class="tag">US person</span>'
    elif r.get("eligibility") == "unknown" and r.get("citizen_heavy_company"):
        note = '<span class="tag">check citizenship</span>'
    return ("<tr><td>%s</td><td>%s %s</td><td>%s</td><td>%s%s</td><td>%s</td><td>%s</td></tr>"
            % (comp, link, note, esc(r.get("location"))[:140], posted, "" if exact else ' <span class="muted">(date only)</span>',
               found, esc(r.get("group_label") or GROUP_LABELS.get(str(r.get("group")), ""))))

def table(rs):
    if not rs:
        return '<p class="muted">None right now.</p>'
    return ('<div class="wrap"><table><thead><tr><th>Company</th><th>Role</th><th>Location</th><th>Posted</th>'
            '<th>Found</th><th>Group</th></tr></thead><tbody>%s</tbody></table></div>' % "".join(row_html(r) for r in rs))

lr = d.get("last_run", {})
page = """<!doctype html>
<html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<meta name="robots" content="noindex, nofollow">
<title>Internship postings</title>
<style>
:root { --bg:#fff; --fg:#1b1b1f; --muted:#6b6b76; --line:#e4e4ea; --accent:#0b57d0; --tag:#f1f1f5; }
@media (prefers-color-scheme: dark) { :root { --bg:#141418; --fg:#ececf1; --muted:#9a9aa6; --line:#2c2c34; --accent:#8ab4f8; --tag:#24242c; } }
body { margin:0; background:var(--bg); color:var(--fg); font:15px/1.45 system-ui, -apple-system, Segoe UI, Roboto, sans-serif; }
main { max-width:1200px; margin:0 auto; padding:16px; }
h1 { font-size:22px; margin:8px 0 4px; } h2 { font-size:17px; margin:24px 0 8px; }
.muted { color:var(--muted); } a { color:var(--accent); }
.wrap { overflow-x:auto; } table { border-collapse:collapse; width:100%%; min-width:720px; }
th, td { text-align:left; padding:7px 8px; border-bottom:1px solid var(--line); vertical-align:top; }
th { font-size:13px; color:var(--muted); font-weight:600; }
.tag { font-size:12px; background:var(--tag); border-radius:4px; padding:1px 5px; white-space:nowrap; }
</style></head><body><main>
<h1>Internship postings, last 24 hours</h1>
<p class="muted">Updated <time data-utc="%s" data-mode="time">%s</time> by the scanner (runs every 10 minutes; %s boards checked on the last run). Refresh for the latest.</p>
<h2>Critical (%d)</h2>
%s
<h2>Others (%d)</h2>
%s
<p class="muted">"Date only" means the source gives the posting day but not the hour. Roles that require U.S. citizenship or a clearance are left out.</p>
</main>
<script>
for (const t of document.querySelectorAll("time[data-utc]")) {
  const s = t.dataset.utc; if (!s) continue;
  const d = new Date(s.length === 17 ? s.slice(0, 16) + ":00Z" : s);
  if (isNaN(d)) continue;
  t.textContent = t.dataset.mode === "day"
    ? d.toLocaleDateString([], {month: "short", day: "numeric"})
    : d.toLocaleString([], {month: "short", day: "numeric", hour: "numeric", minute: "2-digit"});
}
</script>
</body></html>
""" % (esc(d.get("generated_utc")), esc(d.get("generated_utc")), esc(lr.get("direct_boards_ok", "?")),
       len(crit), table(crit), len(other), table(other))
os.makedirs(OUT_DIR, exist_ok=True)
open(os.path.join(OUT_DIR, "index.html"), "w").write(page)
open(os.path.join(OUT_DIR, ".nojekyll"), "w").write("")
print("page: %d critical, %d others" % (len(crit), len(other)))

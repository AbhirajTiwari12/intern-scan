#!/usr/bin/env python3
"""Keeps postings.csv (and a postings.xlsx copy) as one growing list of every posting the scanner found.

Runs after make_recent.py on every scan. Rows are added from new_log.jsonl and never dropped, so the
file keeps growing after the log's 30-day trim. One row per posting: a posting already in the file
(same link, or same company + role + location) is not added again; only its link or posting date is
filled in if a better one turns up. Sorted by group (Top tier, then Group 1 to 4), newest first within
each group, where newest is the posting date when the source gives one and first seen otherwise.
Postings that require U.S. citizenship or a clearance are left out, as on the alerts and the page, and so is
anything only Jobright listed (Jobright is not a source: its posting dates are wrong).
"""
import csv, json, os, re, sys, time, zipfile
from datetime import datetime, timedelta, timezone

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from critical import is_critical_name

LOG = os.path.join(HERE, "new_log.jsonl")
CSV_PATH = os.path.join(HERE, "postings.csv")
XLSX_PATH = os.path.join(HERE, "postings.xlsx")
COLS = ["Group", "Company", "Role", "Location", "Posted (ET)", "First seen (ET)", "Link", "Source", "Critical"]
GROUP_LABELS = {"top": "Top tier (B+ or above)", "1": "Group 1 (B to C tier)", "2": "Group 2 (C- tier)",
                "3": "Group 3 (smaller company)", "4": "Group 4 (big non-tech company)"}
GROUP_ORDER = {v: i for i, v in enumerate(GROUP_LABELS.values())}
TRACKER_RE = re.compile(r"^https?://(?:[^/]*\.)?(?:jobright\.ai|zapply\.jobs|simplify\.jobs|intern-list\.com|github\.com|"
                        r"linkedin\.com|indeed\.com|glassdoor\.com)(?:[/?#:]|$)", re.I)

try:
    from zoneinfo import ZoneInfo
    ET = ZoneInfo("America/New_York")
except Exception:
    ET = timezone(timedelta(hours=-5))

def parse_utc(s):
    try:
        return datetime.strptime(s[:16], "%Y-%m-%dT%H:%M").replace(tzinfo=timezone.utc)
    except Exception:
        return None

def et_str(dt, date_only=False):
    d = dt.astimezone(ET)
    return d.strftime("%Y-%m-%d") if date_only else d.strftime("%Y-%m-%d %H:%M")

def parse_et(s):
    s = (s or "").strip()
    for fmt in ("%Y-%m-%d %H:%M", "%Y-%m-%d"):
        try:
            return datetime.strptime(s, fmt).replace(tzinfo=ET), fmt == "%Y-%m-%d"
        except Exception:
            pass
    return None, False

def norm(s):
    return re.sub(r"[^a-z0-9]+", " ", (s or "").lower()).strip()

def url_norm(u):
    u = (u or "").strip()
    if not u.startswith("http"):
        return ""
    u = re.sub(r"[?&]utm_[^&#]*", "", u).rstrip("?&/").lower()
    return re.sub(r"^https?://(www\.)?", "", u)

def keys(row):
    k = {"t:" + norm(row["Company"]) + "|" + norm(row["Role"]) + "|" + norm(row["Location"].split(";")[0])}
    u = url_norm(row["Link"])
    if u:
        k.add("u:" + u)
    return k

def is_tracker(u):
    return bool(TRACKER_RE.search(u or ""))

def source_text(src):
    out = []
    for s in src or []:
        s = str(s)
        out.append(s[7:] + " board" if s.startswith("direct:") else s)
    return ", ".join(dict.fromkeys(out))

def row_from_log(r):
    posted = parse_utc(r.get("posted_utc") or "")
    first = parse_utc(r.get("first_seen_utc") or "")
    exact = r.get("posted_precision") == "exact"
    comp = r.get("company") or ""
    return {
        "Group": r.get("group_label") or GROUP_LABELS.get(str(r.get("group")), "Group " + str(r.get("group"))),
        "Company": comp, "Role": r.get("title") or "", "Location": (r.get("location") or "")[:160],
        "Posted (ET)": et_str(posted, date_only=not exact) if posted else "",
        "First seen (ET)": et_str(first) if first else "",
        "Link": r.get("url") or "", "Source": source_text(r.get("source")),
        "Critical": "yes" if (r.get("crucial") or is_critical_name(comp)) else "",
    }

def sort_time(row):
    first, _ = parse_et(row["First seen (ET)"])
    posted, date_only = parse_et(row["Posted (ET)"])
    if posted and date_only:
        # posted some time that day, and not after it was first seen
        end = posted + timedelta(hours=23, minutes=59)
        posted = first if (first and posted <= first <= end) else end
    t = posted or first
    return t.timestamp() if t else 0

# ---- load what is already in the sheet
rows = []
if os.path.exists(CSV_PATH):
    with open(CSV_PATH, newline="", encoding="utf-8") as f:
        for r in csv.DictReader(f):
            rows.append({c: r.get(c) or "" for c in COLS})
# Jobright is not a source any more (its posting dates are wrong): drop rows only it found
def strip_jr(src):
    return ", ".join(x for x in (y.strip() for y in src.split(",")) if x and not x.startswith("jobright"))
rows = [r for r in rows if strip_jr(r["Source"])]
for r in rows:
    r["Source"] = strip_jr(r["Source"])
    if "jobright.ai" in r["Link"]:
        r["Link"] = ""
index = {}
for row in rows:
    for k in keys(row):
        index.setdefault(k, row)

# ---- add new postings from the scan log
added = updated = 0
if os.path.exists(LOG):
    for line in open(LOG, encoding="utf-8"):
        try:
            r = json.loads(line)
        except Exception:
            continue
        if r.get("skip_reason") or not r.get("title"):
            continue
        new = row_from_log(r)
        ks = keys(new)
        old = next((index[k] for k in ks if k in index), None)
        if old is None:
            rows.append(new)
            added += 1
            for k in ks:
                index[k] = new
            continue
        ch = False
        if new["Link"] and (not old["Link"] or (is_tracker(old["Link"]) and not is_tracker(new["Link"]))):
            old["Link"] = new["Link"]; ch = True
        if not old["Posted (ET)"] and new["Posted (ET)"]:
            old["Posted (ET)"] = new["Posted (ET)"]; ch = True
        for s in new["Source"].split(", "):
            if s and s not in old["Source"].split(", "):
                old["Source"] = (old["Source"] + ", " + s).strip(", "); ch = True
        if ch:
            updated += 1
            for k in keys(old):
                index.setdefault(k, old)

rows.sort(key=lambda r: (GROUP_ORDER.get(r["Group"], 9), -sort_time(r), r["Company"].lower(), r["Role"].lower()))

tmp = CSV_PATH + ".tmp"
with open(tmp, "w", newline="", encoding="utf-8") as f:
    w = csv.DictWriter(f, fieldnames=COLS)
    w.writeheader()
    w.writerows(rows)
os.replace(tmp, CSV_PATH)

# ---- Excel copy (written with the standard library, so the workflow needs no extra package)
BAD = re.compile("[\x00-\x08\x0b\x0c\x0e-\x1f]")
def x(s):
    s = BAD.sub("", str(s))
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;").replace('"', "&quot;")

def col(i):
    s = ""
    i += 1
    while i:
        i, r = divmod(i - 1, 26)
        s = chr(65 + r) + s
    return s

link_col = COLS.index("Link")
cells, links = [], []
def cell(ref, val, style=0):
    st = ' s="%d"' % style if style else ""
    return '<c r="%s" t="inlineStr"%s><is><t xml:space="preserve">%s</t></is></c>' % (ref, st, x(val))
cells.append('<row r="1">' + "".join(cell(col(i) + "1", c, 1) for i, c in enumerate(COLS)) + "</row>")
for n, row in enumerate(rows, start=2):
    out = []
    for i, c in enumerate(COLS):
        v = row[c]
        ref = col(i) + str(n)
        if i == link_col and v.startswith("http") and len(v) < 2000:
            links.append((ref, v))
            out.append(cell(ref, "Apply", 2))
        elif c == "Company" and row["Critical"]:
            out.append(cell(ref, v, 1))
        else:
            out.append(cell(ref, v))
    cells.append('<row r="%d">%s</row>' % (n, "".join(out)))
last = "%s%d" % (col(len(COLS) - 1), len(rows) + 1)
widths = [28, 26, 52, 30, 17, 17, 9, 22, 9]
sheet = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
         '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
         'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
         '<dimension ref="A1:%s"/>' % last +
         '<sheetViews><sheetView workbookViewId="0"><pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
         '</sheetView></sheetViews><sheetFormatPr defaultRowHeight="15"/><cols>' +
         "".join('<col min="%d" max="%d" width="%d" customWidth="1"/>' % (i + 1, i + 1, w) for i, w in enumerate(widths)) +
         '</cols><sheetData>' + "".join(cells) + '</sheetData><autoFilter ref="A1:%s"/>' % last +
         ('<hyperlinks>' + "".join('<hyperlink ref="%s" r:id="rId%d"/>' % (ref, i + 1) for i, (ref, _) in enumerate(links)) +
          '</hyperlinks>' if links else "") + '</worksheet>')
sheet_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
              '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">' +
              "".join('<Relationship Id="rId%d" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/hyperlink" '
                      'Target="%s" TargetMode="External"/>' % (i + 1, x(u)) for i, (_, u) in enumerate(links)) +
              '</Relationships>')
styles = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
          '<fonts count="3"><font><sz val="11"/><name val="Calibri"/></font><font><b/><sz val="11"/><name val="Calibri"/></font>'
          '<font><u/><sz val="11"/><color rgb="FF0563C1"/><name val="Calibri"/></font></fonts>'
          '<fills count="2"><fill><patternFill patternType="none"/></fill><fill><patternFill patternType="gray125"/></fill></fills>'
          '<borders count="1"><border><left/><right/><top/><bottom/><diagonal/></border></borders>'
          '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
          '<cellXfs count="3"><xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
          '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
          '<xf numFmtId="0" fontId="2" fillId="0" borderId="0" xfId="0" applyFont="1"/></cellXfs>'
          '<cellStyles count="1"><cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles></styleSheet>')
workbook = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
            '<sheets><sheet name="Postings" sheetId="1" r:id="rId1"/></sheets>'
            '<definedNames><definedName name="_xlnm._FilterDatabase" localSheetId="0" hidden="1">Postings!$A$1:$%s$%d</definedName>'
            '</definedNames></workbook>' % (col(len(COLS) - 1), len(rows) + 1))
wb_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
           '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
           '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
           '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
           '</Relationships>')
root_rels = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
             '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
             '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
             '</Relationships>')
ctypes = ('<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
          '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
          '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
          '<Default Extension="xml" ContentType="application/xml"/>'
          '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
          '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
          '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
          '</Types>')
tmp = XLSX_PATH + ".tmp"
with zipfile.ZipFile(tmp, "w", zipfile.ZIP_DEFLATED) as z:
    # fixed timestamps so an unchanged sheet gives an identical file (no empty commits)
    for name, data in (("[Content_Types].xml", ctypes), ("_rels/.rels", root_rels), ("xl/workbook.xml", workbook),
                       ("xl/_rels/workbook.xml.rels", wb_rels), ("xl/styles.xml", styles),
                       ("xl/worksheets/sheet1.xml", sheet), ("xl/worksheets/_rels/sheet1.xml.rels", sheet_rels)):
        zi = zipfile.ZipInfo(name, date_time=(2026, 1, 1, 0, 0, 0))
        zi.compress_type = zipfile.ZIP_DEFLATED
        z.writestr(zi, data)
os.replace(tmp, XLSX_PATH)
print("sheet: %d rows (%d added, %d updated)" % (len(rows), added, updated))

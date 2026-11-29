#!/usr/bin/env python3
"""Internship watch scanner (standard library only, Python 3.9+).

Finds brand-new intern / co-op postings that fit the target role types, from:
  1. Simplify's live listings.json (GitHub raw)
  2. Other GitHub trackers that scrape company boards every 10-60 minutes
  3. Company job boards directly (Greenhouse, Lever, Ashby, Workday, SmartRecruiters,
     Oracle HCM, iCIMS/Jibe, Eightfold, Rippling, Workable, Recruitee, BambooHR,
     SuccessFactors, Amazon) listed in companies.json

Direct boards only work on a network that can reach those hosts. The cloud sandbox
the hourly routine runs in only allows GitHub, so there the scanner probes each ATS
family once, reports it as blocked, and still returns everything from sources 1 and 2.

Usage:
  python3 scan.py                      # full scan, prints JSON, updates seen.json
  python3 scan.py --dry-run            # don't write state
  python3 scan.py --lookback-hours 24  # also show matches first seen within 24h even if seen
  python3 scan.py --sources simplify,trackers   # subset
  python3 scan.py --max-seconds 240 --workers 24

Output (stdout): one JSON object {run_utc, elapsed_s, new:[...], sources:{...}, blocked_families:[...]}
Each new item: company, title, location, tier, group, crucial, url, posted_utc, first_seen_utc,
term, source, also_in, eligibility, eligibility_note, dc_area.
"""
import argparse, concurrent.futures as cf, hashlib, html, json, os, random, re, sys, time, threading
import urllib.request, urllib.error, urllib.parse

HERE = os.path.dirname(os.path.abspath(__file__))
UA = "Mozilla/5.0 (compatible; internship-watch/2.0)"
NOW = time.time()

# ----------------------------------------------------------------------------- http
_blocked_lock = threading.Lock()
BLOCKED_HOSTS = set()

class Blocked(Exception):
    pass

# Hosts that share one rate limit per client IP: cap how many requests run at once.
_SEM_LIMITS = {"myworkdayjobs.com": 6, "icims.com": 8, "oraclecloud.com": 8, "successfactors.com": 6}
_sems, _sems_lock = {}, threading.Lock()
_nolimit = threading.BoundedSemaphore(10000)
FAMILY_SECONDS = {}   # summed fetch time per ATS family, for tuning
DEADLINE = None   # set in main(); requests stop soon after it so the run always ends on time

def _host_sem(host):
    for suf, n in _SEM_LIMITS.items():
        if host == suf or host.endswith("." + suf):
            with _sems_lock:
                if suf not in _sems:
                    _sems[suf] = threading.BoundedSemaphore(n)
                return _sems[suf]
    return _nolimit

def _req(url, data=None, headers=None, timeout=20, method=None):
    host = urllib.parse.urlparse(url).netloc
    if host in BLOCKED_HOSTS:
        raise Blocked(host)
    h = {"User-Agent": UA, "Accept": "application/json, text/html;q=0.9, */*;q=0.5"}
    if headers:
        h.update(headers)
    body = None
    if data is not None:
        body = json.dumps(data).encode() if not isinstance(data, (bytes, str)) else (data.encode() if isinstance(data, str) else data)
        h.setdefault("Content-Type", "application/json")
    r = urllib.request.Request(url, data=body, headers=h, method=method)
    sem = _host_sem(host)
    try:
        for attempt in range(4):
            if DEADLINE and time.time() > DEADLINE + 90:
                raise TimeoutError("past run time budget")
            try:
                with sem:
                    with urllib.request.urlopen(r, timeout=timeout) as resp:
                        return resp.read()
            except urllib.error.HTTPError as e:
                # Workday (and some others) rate-limit per client IP across tenants; back off and retry
                if e.code in (429, 503) and attempt < 3 and not (DEADLINE and time.time() > DEADLINE):
                    try:
                        wait = float(e.headers.get("Retry-After") or 0)
                    except Exception:
                        wait = 0
                    time.sleep(min(max(wait, 2 * (attempt + 1) + random.random() * 2), 20))
                    continue
                raise
    except urllib.error.URLError as e:
        msg = str(e)
        if "Tunnel connection failed" in msg and ("403" in msg or "407" in msg):
            with _blocked_lock:
                BLOCKED_HOSTS.add(host)
            raise Blocked(host)
        raise

def get_json(url, **kw):
    return json.loads(_req(url, **kw))

def post_json(url, payload, **kw):
    return json.loads(_req(url, data=payload, method="POST", **kw))

def get_text(url, **kw):
    return _req(url, **kw).decode("utf-8", "replace")

# ----------------------------------------------------------------------------- normalizing
CO_SUFFIX = re.compile(r"\b(inc|llc|ltd|corp|corporation|co|company|plc|gmbh|group|holdings|technologies|technology|systems|networks|labs|laboratories|solutions|international|global|careers page|careers|university|usa|us|america|the|all jobs)\b\.?", re.I)

def norm_company(s):
    s = html.unescape(s or "").lower().replace("&", " and ")
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    s = CO_SUFFIX.sub(" ", s)
    return re.sub(r"\s+", " ", s).strip()

TITLE_NOISE = set("summer fall winter spring autumn intern interns internship internships co op coop program term undergraduate undergrad student students xmlname and of the for in at on to with a an new grad university college early career us usa united states remote hybrid onsite site bs ba ms bachelor bachelors".split())
STATE_TOK = set(x.lower() for x in "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split())

def _stem(w):
    for suf in ("ing", "ers", "er", "s"):
        if len(w) > 5 and w.endswith(suf):
            return w[: -len(suf)] if suf != "ers" else w[:-1]
    return w

def norm_title(s, company="", location=""):
    s = html.unescape(s or "").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    drop = set(TITLE_NOISE) | set(norm_company(company).split())
    loc = set(re.sub(r"[^a-z0-9 ]+", " ", (location or "").lower()).split())
    toks = []
    for w in s.split():
        if w in drop or re.fullmatch(r"(19|20)?\d\d", w) or w in loc or w in STATE_TOK:
            continue
        toks.append(_stem(w))
    toks = sorted(set(toks))
    return " ".join(toks) or s.strip()

def k_key(company, title, location=""):
    return "k:" + hashlib.sha1(f"{norm_company(company).replace(' ', '')}|{norm_title(title, company, location)}".encode()).hexdigest()[:16]

TRACKER_HOST_RE = re.compile(r"^https?://(?:[^/]*\.)?(?:jobright\.ai|zapply\.jobs|simplify\.jobs|intern-list\.com|"
                             r"github\.com|linkedin\.com|indeed\.com|glassdoor\.com|handshake|ziprecruiter|"
                             r"bit\.ly|tinyurl|lnkd\.in)(?:[/?#:]|$)", re.I)

def url_rank(u):
    """2 = company's own posting (ATS or careers site), 1 = other link, 0 = tracker/aggregator or none."""
    if not u or not u.startswith("http"):
        return 0
    if TRACKER_HOST_RE.search(u):
        return 0
    return 2 if url_key(u) or re.search(r"/(?:jobs?|careers?|job-?details?|positions?|requisitions?|opening)s?\b", u, re.I) else 1

def better_url(cand, cur):
    return url_rank(cand) > url_rank(cur)

def url_key(url):
    """Canonical job id from a posting URL, or None."""
    if not url:
        return None
    u = url.strip()
    m = re.search(r"[?&]gh_jid=(\d+)", u) or re.search(r"greenhouse\.io/[^/]+/jobs/(\d+)", u)
    if m:
        return "u:gh:" + m.group(1)
    m = re.search(r"lever\.co/[^/]+/([0-9a-f-]{36})", u)
    if m:
        return "u:lv:" + m.group(1)
    m = re.search(r"ashbyhq\.com/[^/]+/([0-9a-f-]{36})", u)
    if m:
        return "u:ab:" + m.group(1)
    m = re.search(r"https?://([a-z0-9-]+)\.wd\d+\.myworkdayjobs\.com/.*?_([A-Za-z0-9-]+?)(?:-\d{1,2})?(?:[/?#]|$)", u, re.I) or \
        re.search(r"myworkdaysite\.com/(?:[a-zA-Z-]+/)?recruiting/([^/]+)/.*?_([A-Za-z0-9-]+?)(?:-\d{1,2})?(?:[/?#]|$)", u, re.I)
    if m:
        return "u:wd:%s:%s" % (m.group(1).lower(), re.sub(r"[^A-Z0-9]", "", m.group(2).upper()))
    m = re.search(r"zapply\.jobs/l/d/workday-([a-z0-9]+)-.*?-((?:JR|R|J|REQ)-?\d{3,}[A-Za-z0-9-]*)", u, re.I)
    if m:
        return "u:wd:%s:%s" % (m.group(1).lower(), re.sub(r"[^A-Z0-9]", "", m.group(2).upper()))
    m = re.search(r"smartrecruiters\.com/([^/]+)/(\d{6,})", u)
    if m:
        return "u:sr:" + m.group(2)
    m = re.search(r"https?://([^/]+)/hcmUI/CandidateExperience/.*/job/(\d+)", u)
    if m:
        return "u:or:%s:%s" % (m.group(1).split(".")[0], m.group(2))
    m = re.search(r"https?://([^/]+)/jobs/(\d+)", u)
    if m:
        return "u:jb:%s:%s" % (m.group(1).lower(), m.group(2))
    return None

# ----------------------------------------------------------------------------- filters
# Role matching. Errs toward keeping postings: a false positive costs a glance, a miss costs an application.
# Bump FILTER_VERSION whenever these change: the next run baselines postings that only now match
# (except ones posted in the last 14 days, reported once as backfill) instead of flooding.
FILTER_VERSION = 3
INTERN_RE = re.compile(r"(\bintern\b|\binterns\b|internship|\bco-?op\b|\bcoops?\b|\bco-?op/|working student|\bstudent\b|summer (?:analyst|associate|engineer|scholar|program|fellow)|apprentice(?:ship)?|\btrainee\b|fellowship|(?:summer|student|undergrad(?:uate)?) fellows?\b|\bextern(?:ship)?\b|\bfintern\b|residency|\bundergrad(?:uate)? (?:researcher|research|program|engineer))", re.I)
ROLE_RE = re.compile(r"(software|\bswe\b|\bsde\b|developer|develop(?:ment)? (?:intern|co-?op|engineer)|application development|\bapp dev|programm|coding|firmware|embedded|hardware|electrical|electronic|\bece\b|\bee\b|fpga|asic|vlsi|\brtl\b|verification|validation|\bdft\b|physical design|layout|silicon|chip|semiconductor|wafer|\bfab\b|lithograph|deposition|\betch|thin film|tapeout|yield|circuit|analog|mixed.signal|digital|\bpcb\b|board design|\bsoc\b|\bic\b|robot|autonom|controls?\b|mechatronic|avionic|sensor|signal|integrity|optic|photonic|laser|quantum|\brf\b|microwave|wireless|antenna|radar|\bdsp\b|power|energy|battery|grid|machine learning|\bml\b|\bai\b|\bai/|artificial intelligence|deep learning|\bllm|\bnlp\b|generative|data|analytics|computer vision|perception|research|scientist|science|compiler|\bgpu|\bcuda|computing|computer|compute|systems?\b|infrastructure|platform|backend|back-end|frontend|front-end|full.?stack|\bweb\b|mobile|\bios\b|android|cloud|devops|\bsre\b|reliability|security|cyber|network|quant|algorithm|math|simulation|modeling|modelling|automation|technolog|technical|tech\b|\bit\b|information technology|test|product engineer|product development|r&d|vision|learning|optimiz|architect|applications|packaging|engineer|engineering)", re.I)
STRONG_RE = re.compile(r"(software|firmware|embedded|hardware|electrical|electronic|fpga|asic|vlsi|\brtl\b|verification|silicon|chip|semiconductor|wafer|deposition|\betch|lithograph|tapeout|circuit|analog|digital|\bpcb\b|robot|autonom|mechatronic|avionic|sensor|machine learning|\bml\b|\bai\b|computer vision|perception|compiler|\bgpu|data scien|data engineer|signal|integrity|\brf\b|power electronics|controls|automation|developer|programm|computing|cyber|optic|photonic|quantum)", re.I)
# Core technical titles: only CORE_DROP_RE removes these (e.g. "Software Engineer Intern - HR Data").
CORE_RE = re.compile(r"(software|developer|firmware|embedded|hardware|fpga|asic|\brtl\b|machine learning|\bml\b|engineer intern|engineering intern)", re.I)
CORE_DROP_RE = re.compile(r"(product manag|product owner|program manag|project manag|\bmba\b|ph\.?\s?d|doctoral|post.?doc)", re.I)
# Otherwise always dropped, even with a technical word in the title.
HARD_EXCLUDE_RE = re.compile(r"(marketing|surg(ery|ical)|\bortho|physician|\bpatient|dental|veterinar|\bsales\b|account(ing|ant)\b|\bfp&a\b|human resources|\bhr\b|people (ops|operations|partner)|\btalent (acquisition|management|intern)|recruit|\blegal\b|paralegal|counsel\b|public relations|graphic design|ux design|ui/ux|\bux\b|social media|product manag|product owner|program manag|project manag|\bmba\b|ph\.?\s?d|doctoral|post.?doc|master'?s (student|degree|candidate)? ?(only|intern)|\bms intern|nurs(e|ing)|pharmacy|pharmacist|clinical (intern|research|operations)|journalis|copywrit|investment banking|wealth management|insurance agent|actuar|underwriting|\bclaims\b|customer (success|service|support)|real estate|merchandis|\baudit|\btax\b)", re.I)
# Dropped unless the title also has a strong technical word.
EXCLUDE_RE = re.compile(r"(financ(e|ial) (intern|analyst|analysis)|talent|communications intern|content|editor|writer|supply chain|procurement|purchasing|buyer|sourcing|operations (analyst|intern|associate)|business (analyst|development|intern|operations)|strategy|consult(ant|ing)|biolog|chemist|\bhealth\b|art intern|facilities|warehouse|retail|\bstores?\b|logistics|treasury|credit (analyst|risk)|sustainability|\besg\b|environmental|safety intern|\bmarkets\b|trading analyst|economics?|policy|\bgis\b|geographic)", re.I)
OTHER_ENG_RE = re.compile(r"(property|facilit|hvac|building|plumbing|civil|structural|geotechnical|petroleum|mining|biomedical|construction|field service|maintenance|\bestimat(or|ing)\b|\bmep\b|transportation|traffic|roadway|water|wastewater|hydraulic|environmental)", re.I)
OLD_TERM_RE = re.compile(r"\b(?:summer|fall|autumn|winter|spring)\s*'?(?:20)?(2[0-6])\b|\b20(?:2[0-6])\s*(?:summer|fall|winter|spring)\b", re.I)
TERM27_RE = re.compile(r"\b(?:summer|fall|autumn|winter|spring)\s*(?:20)?27\b|\b2027\b", re.I)

US_STATES = "AL AK AZ AR CA CO CT DE FL GA HI ID IL IN IA KS KY LA ME MD MA MI MN MS MO MT NE NV NH NJ NM NY NC ND OH OK OR PA RI SC SD TN TX UT VT VA WA WV WI WY DC".split()
US_RE = re.compile(r"(united states|\busa\b|\bu\.s\.|\bus\b|\bremote\b|,\s*(%s)\b|\b(%s)\s*,?\s*(usa|us|united states)?$|california|texas|virginia|maryland|washington|new york|massachusetts|georgia|colorado|oregon|arizona|florida|illinois|michigan|ohio|north carolina|pennsylvania|santa clara|san jose|san francisco|seattle|austin|boston|atlanta|herndon|reston|mclean|arlington|alexandria|chantilly|tysons|fairfax|bethesda|rockville|columbia|baltimore|annapolis|laurel|huntsville|denver|boulder|pittsburgh|chicago|los angeles|san diego|mountain view|sunnyvale|palo alto|redmond|hillsboro|phoenix|chandler|raleigh|durham|detroit|dallas|houston|new jersey|minneapolis|salt lake|portland|irvine|nashville|charlotte|miami|tampa|orlando|madison|ann arbor|cambridge, ma|princeton)" % ("|".join(US_STATES), "|".join(US_STATES)), re.I)
NONUS_RE = re.compile(r"(frankfurt|hesse|dundee|canada|ontario|quebec|qu[eé]bec|british columbia|alberta|toronto|vancouver|montr[eé]al|ottawa|waterloo|calgary|kanata|markham|\bon\b, ?ca|united kingdom|\buk\b|england|scotland|london(?!,\s*(ky|oh|on))|cambridge, uk|edinburgh|ireland|dublin|cork|germany|munich|m[uü]nchen|berlin|stuttgart|dresden|france|paris|grenoble|netherlands|amsterdam|eindhoven|veldhoven|belgium|leuven|switzerland|z[uü]rich|geneva|basel|sweden|stockholm|norway|denmark|finland|poland|warsaw|krak[oó]w|czech|prague|hungary|budapest|romania|bucharest|iasi|spain|madrid|barcelona|portugal|lisbon|italy|milan|austria|vienna(?!,\s*va)|luxembourg|israel|tel aviv|haifa|india\b|bangalore|bengaluru|hyderabad|pune|chennai|noida|gurgaon|gurugram|mumbai|delhi|china|beijing|shanghai|shenzhen|hangzhou|suzhou|hong kong|taiwan|taipei|hsinchu|japan|tokyo|osaka|korea|seoul|singapore|malaysia|penang|kuala lumpur|vietnam|philippines|manila|thailand|indonesia|australia|sydney|melbourne|new zealand|mexico|guadalajara|brazil|s[aã]o paulo|argentina|chile|colombia|costa rica|uruguay|egypt|cairo|uae|dubai|abu dhabi|saudi|qatar|south africa|nigeria|kenya|turkey|istanbul|greece|serbia|ukraine|bulgaria|croatia|slovakia|estonia|latvia|lithuania|oxford(?!,\s*(ms|oh|ct|al|nc|pa|mi|ga|me|ma))|cramlington|newcastle|manchester(?!,\s*(nh|ct|ma|vt))|bristol(?!,\s*(ct|tn|va|pa|ri))|belfast|glasgow|warrington|reading, uk|guildford|bath, uk|swindon|derby, uk|stevenage|cheltenham|harlow|aberdeen)", re.I)
DC_RE = re.compile(r"(,\s*(va|md|dc)\b|virginia|maryland|washington,?\s*d\.?c|district of columbia|herndon|reston|mclean|arlington|alexandria|chantilly|tysons|fairfax|vienna, va|sterling|ashburn|dulles|manassas|springfield, va|bethesda|rockville|gaithersburg|germantown|columbia, md|baltimore|annapolis|laurel|college park|silver spring|hanover, md|greenbelt|frederick)", re.I)

# ISO country codes Workday and others put in locations ("DUNDEE-GBR", "TWN - Remote"); case-sensitive
ISO_NONUS_RE = re.compile(r"(?<![A-Za-z])(GBR|DEU|IND|CAN|MEX|CHN|JPN|KOR|TWN|SGP|FRA|NLD|IRL|ISR|POL|BRA|ESP|ITA|CHE|SWE|AUS|PHL|MYS|CZE|HUN|ROU|BEL|AUT|DNK|FIN|NOR|PRT|VNM|THA|IDN|ARG|CHL|COL|CRI|HKG|ARE|SAU|TUR|ZAF|EGY|NZL)(?![A-Za-z])")

# US match without bare state codes, so "Bangalore-IN" or "Toronto, ON" don't pass as US
US_STRONG_RE = re.compile(US_RE.pattern.replace(r"|,\s*(%s)\b|\b(%s)\s*,?\s*(usa|us|united states)?$" % ("|".join(US_STATES), "|".join(US_STATES)), "").replace(r"|\bus\b", "").replace(r"|\bremote\b", ""), re.I)

def is_us(loc):
    if not loc:
        return True
    if ISO_NONUS_RE.search(loc) and not re.search(r"(united states|\busa\b|\bUS\b)", loc):
        return False
    if NONUS_RE.search(loc) and not US_STRONG_RE.search(loc):
        return False
    if US_RE.search(loc):
        return True
    return not NONUS_RE.search(loc)

from critical import is_critical_name

# Titles with nothing but intern words, seasons, years and filler ("Summer Intern 2027", "Intern - Multiple Teams")
GENERIC_STRIP_RE = re.compile(r"(\bintern(ship)?s?\b|\bco-?ops?\b|apprentice(ship)?|\bstudent\b|\btrainee\b|\bsummer\b|\bfall\b|\bwinter\b|\bspring\b|\b20\d\d\b|\bprogram\b|\bmultiple\b|\bteams?\b|\bvarious\b|\bgeneral\b|\bopen\b|\bapplication\b|\bfuture\b|\btalent\b|\bearly\b|\bcareers?\b|\bpool\b|\bus\b|\busa\b|\bremote\b|\bhybrid\b|\bonsite\b|\bundergrad(uate)?\b|\bcollege\b|\buniversity\b|\bpaid\b|\bfull.?time\b|\bpart.?time\b|\bof\b|\band\b|\bthe\b|\bfor\b|\bin\b|[^a-z])", re.I)

def is_generic(title):
    return not GENERIC_STRIP_RE.sub("", title or "").strip()

def role_ok_wide(title):
    """At critical, tier B-or-better and pursued companies: every 2027 intern/co-op/apprentice
    posting, whatever the role (their intern roles are nearly all tech). Only old terms and
    grad-only (PhD, MBA, postdoc) postings are dropped."""
    t = title or ""
    if not INTERN_RE.search(t):
        return False, "not intern"
    if OLD_TERM_RE.search(t) and not TERM27_RE.search(t):
        return False, "old term"
    if re.search(r"(ph\.?\s?d|doctoral|post.?doc|\bmba\b)", t, re.I):
        return False, "grad only"
    return True, ""

def role_ok(title):
    t = title or ""
    if not INTERN_RE.search(t):
        return False, "not intern"
    if OLD_TERM_RE.search(t) and not TERM27_RE.search(t):
        return False, "old term"
    if CORE_RE.search(t):
        if CORE_DROP_RE.search(t):
            return False, "excluded role"
    elif HARD_EXCLUDE_RE.search(t):
        return False, "excluded role"
    if EXCLUDE_RE.search(t) and not STRONG_RE.search(t):
        return False, "excluded role"
    if OTHER_ENG_RE.search(t) and not STRONG_RE.search(t):
        return False, "other engineering"
    if not ROLE_RE.search(t):
        return False, "not role type"
    return True, ""

# eligibility from posting text
CIT_RE = re.compile(r"(u\.?\s?s\.?\s?citizen(ship)?|united states citizen(ship)?|american citizen(ship)?|citizen of the united states|must be a citizen)", re.I)
CLEAR_RE = re.compile(r"(security clearance|secret clearance|top secret|\bts/sci\b|\bts\b ?/ ?sci|clearance (is )?required|obtain (and maintain )?(a |an )?(security |government |dod )?clearance|active (secret |dod )?clearance|\bdod clearance|public trust|polygraph|eligible for (a )?(security )?clearance)", re.I)
PR_OK_RE = re.compile(r"(permanent resident|green card|lawful permanent|u\.?\s?s\.?\s?person|protected individual|asylee|refugee)", re.I)
USPERSON_RE = re.compile(r"(u\.?\s?s\.?\s?person|\bitar\b|export control|export administration|\bear\b)", re.I)

def eligibility_from_text(txt):
    """Returns (status, note). status: ok | us_person | citizen_or_clearance | unknown"""
    if not txt:
        return "unknown", ""
    t = re.sub(r"<[^>]+>", " ", html.unescape(txt))
    t = re.sub(r"\s+", " ", t)
    def snip(m):
        a = max(0, m.start() - 90); b = min(len(t), m.end() + 90)
        return t[a:b].strip()
    c = CLEAR_RE.search(t)
    if c:
        return "citizen_or_clearance", snip(c)
    m = CIT_RE.search(t)
    if m:
        window = t[max(0, m.start() - 200): m.end() + 200]
        if PR_OK_RE.search(window):
            return "us_person", snip(m)
        if re.search(r"(require|must|only|eligib|mandatory|necessary)", window, re.I):
            return "citizen_or_clearance", snip(m)
        return "unknown", snip(m)
    u = USPERSON_RE.search(t)
    if u:
        return "us_person", snip(u)
    return "ok", ""

# ----------------------------------------------------------------------------- registry / tiers
GROUP_LABELS = {"top": "Top tier (B+ or above)", "1": "Group 1 (B to C tier)", "2": "Group 2 (C- tier)",
                "3": "Group 3 (smaller company)", "4": "Group 4 (big non-tech company)"}
TIER_RANK = {"A+": 9, "A": 8, "A-": 7, "B+": 6, "B": 5, "B-": 4, "C+": 3, "C": 2, "C-": 1, "G4": 0, "": -1, None: -1}

class Registry:
    def __init__(self, path):
        self.data = json.load(open(path)) if os.path.exists(path) else {"companies": []}
        self.by_norm = {}
        for c in self.data["companies"]:
            for n in [c["name"]] + c.get("aliases", []):
                self.by_norm.setdefault(norm_company(n), c)
        self.pursuing = {norm_company(x) for x in self.data.get("pursuing", [])}

    def lookup(self, company):
        n = norm_company(company)
        c = self.by_norm.get(n)
        if c:
            return c
        # prefix match for "Tesla Motors", "NVIDIA University" etc., only when the extra words are generic
        toks = n.split(" ")
        GENERIC = {"motors", "energy", "ai", "labs", "lab", "robotics", "systems", "semiconductor", "semiconductors", "aerospace",
                   "space", "university", "global", "federal", "services", "defense", "research", "software", "electronics",
                   "industries", "international", "digital", "cloud", "web", "networks", "health", "devices", "mission", "jobs"}
        for i in (1, 2):
            if len(toks) > i and all(t in GENERIC for t in toks[i:]):
                c = self.by_norm.get(" ".join(toks[:i]))
                if c:
                    return c
        return None

    def classify(self, company, title, ats_hint=None):
        c = self.lookup(company)
        tier = c.get("tier") if c else None
        # Apple silicon / Tesla Autopilot nuance
        if c and c["name"] == "Apple" and not re.search(r"(silicon|hardware|asic|rtl|soc|chip|design verification|physical design)", title or "", re.I):
            tier = "B+"
        if c and c["name"] == "Tesla" and not re.search(r"(autopilot|optimus|ai|autonomy|neural)", title or "", re.I):
            tier = "B"
        if c and c["name"] == "Oracle" and not re.search(r"(\boci\b|cloud infrastructure)", title or "", re.I):
            tier = "C"
        if c and c["name"] in ("Goldman Sachs", "Morgan Stanley") and not re.search(r"quant|strat", title or "", re.I):
            tier = "C+"
        if c and c["name"] == "Lockheed Martin" and re.search(r"skunk", title or "", re.I):
            tier = "B-"
        r = TIER_RANK.get(tier, -1)
        if r >= 6:
            group = "top"
        elif r >= 2:
            group = "1"
        elif r == 1:
            group = "2"
        elif tier == "G4":
            group = "4"
        elif c and c.get("group"):
            group = str(c["group"])
        else:
            group = "4" if ats_hint in ("workday", "oracle", "successfactors", "taleo", "icims", "jibe", "eightfold", "phenom") else "3"
        name = c["name"] if c else company
        pursuing = norm_company(name) in self.pursuing or norm_company(company) in self.pursuing
        return {
            "tier": tier or "unrated", "group": group, "canonical": name, "pursuing": pursuing,
            "crucial": pursuing or r >= 5,
            "citizen_heavy": bool(c and c.get("citizen_heavy")),
        }

# ----------------------------------------------------------------------------- posted-time parsing
MONTHS = {m: i for i, m in enumerate("jan feb mar apr may jun jul aug sep oct nov dec".split(), 1)}

def parse_posted(s):
    """Best-effort unix time from strings like '2d', '5h', '12m', 'Nov 27', '2026-11-25', 'Posted Today'."""
    if s is None:
        return None
    if isinstance(s, (int, float)):
        return s / 1000 if s > 1e11 else s
    s = html.unescape(str(s)).replace("\xa0", " ").strip()
    s = re.sub(r"<[^>]+>", " ", s).strip()
    m = re.match(r"^(\d+)\s*(m|min|mins|minutes?)\b", s, re.I)
    if m: return NOW - int(m.group(1)) * 60
    m = re.match(r"^(\d+)\s*(h|hr|hrs|hours?)\b", s, re.I)
    if m: return NOW - int(m.group(1)) * 3600
    m = re.match(r"^(\d+)\s*(d|days?)\b", s, re.I)
    if m: return NOW - int(m.group(1)) * 86400
    m = re.match(r"^(\d+)\s*(w|wk|weeks?)\b", s, re.I)
    if m: return NOW - int(m.group(1)) * 7 * 86400
    m = re.match(r"^(\d+)\s*(mo|months?)\b", s, re.I)
    if m: return NOW - int(m.group(1)) * 30 * 86400
    if re.search(r"posted today|just posted|^today|^new\b", s, re.I): return NOW - 6 * 3600
    if re.search(r"yesterday", s, re.I): return NOW - 30 * 3600
    m = re.search(r"posted (\d+)\+? days? ago", s, re.I)
    if m: return NOW - int(m.group(1)) * 86400
    m = re.match(r"^(\d{4})-(\d\d)-(\d\d)(?:[T ](\d\d):(\d\d)(?::(\d\d))?)?(?:\.\d+)?(Z|[+-]\d\d:?\d\d)?", s)
    if m:
        y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
        hh, mm, ss = int(m.group(4) or 12), int(m.group(5) or 0), int(m.group(6) or 0)
        ts = time.mktime((y, mo, d, hh, mm, ss, 0, 0, 0)) - time.timezone
        tz = m.group(7)
        if tz and tz != "Z":
            sign = 1 if tz[0] == "+" else -1
            tz = tz[1:].replace(":", "")
            ts -= sign * (int(tz[:2]) * 3600 + int(tz[2:]) * 60)
        return ts
    m = re.match(r"^([A-Za-z]{3})[a-z]*\.?\s+(\d{1,2})(?:,?\s*(\d{4}))?", s)
    if m and m.group(1).lower() in MONTHS:
        mo, d = MONTHS[m.group(1).lower()], int(m.group(2))
        y = int(m.group(3)) if m.group(3) else time.gmtime(NOW).tm_year
        ts = time.mktime((y, mo, d, 12, 0, 0, 0, 0, 0)) - time.timezone
        if ts > NOW + 2 * 86400:
            ts = time.mktime((y - 1, mo, d, 12, 0, 0, 0, 0, 0)) - time.timezone
        return ts
    return None

# ----------------------------------------------------------------------------- sources: Simplify
SIMPLIFY_URLS = [
    "https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json",
]

def fetch_simplify():
    out = []
    for u in SIMPLIFY_URLS:
        data = get_json(u, timeout=60)
        for x in data:
            terms = x.get("terms") or []
            out.append({
                "id": x["id"], "company": x.get("company_name", ""), "title": x.get("title", ""),
                "location": "; ".join(x.get("locations") or []), "url": x.get("url", ""),
                "posted": x.get("date_posted"), "terms": terms, "category": x.get("category"),
                "sponsorship": x.get("sponsorship"), "degrees": x.get("degrees") or [],
                "source": "simplify", "inactive": not (x.get("active") and x.get("is_visible", True)),
            })
    return out

# ----------------------------------------------------------------------------- sources: GitHub trackers
# Jobright is not used at all (Nov 29): its posting dates are wrong and its links hide the employer's own page.
TRACKERS = [
    # name, raw URL, format, approx refresh cadence (from the repo's own README)
    ("zapply", "https://raw.githubusercontent.com/zapplyjobs/Internships-2027/main/README.md", "md", "10 min"),
    ("zapply-ml", "https://raw.githubusercontent.com/zapplyjobs/awesome-ml-internships-2027/main/README.md", "md", "10 min"),
    ("applyguy", "https://raw.githubusercontent.com/ApplyGuy/2027-Internships/main/data/internships.json", "applyguy", "15 min"),
    ("swejoblists", "https://raw.githubusercontent.com/TheoXiong7/Summer-2027-SWE-Internships/main/ALL_ROLES.md", "md", "30 min"),
    ("bigtech-apis", "https://raw.githubusercontent.com/Emjumaev/FAANG-2027-Internships-Tracker/main/README.md", "md", "2 h"),
    ("vanshb03", "https://raw.githubusercontent.com/vanshb03/Summer2027-Internships/main/README.md", "md", "manual + bots"),
    ("speedyapply", "https://raw.githubusercontent.com/speedyapply/2027-SWE-College-Jobs/main/README.md", "md", "daily"),
    ("hardware-daily", "https://raw.githubusercontent.com/Khushsj30/hardware-internships-2027/main/README.md", "md", "daily"),
]

LINK_RE = re.compile(r"\]\((https?://[^)\s]+)\)|href=[\"'](https?://[^\"']+)[\"']")

def _cell_text(c):
    c = re.sub(r"<img[^>]*>", " ", c)
    c = re.sub(r"!\[[^\]]*\]\([^)]*\)", " ", c)
    c = re.sub(r"\[((?:[^\[\]]|\[[^\]]*\])*)\]\([^)]*\)", r"\1", c)
    c = re.sub(r"<br\s*/?>", "; ", c, flags=re.I)
    c = re.sub(r"<[^>]+>", " ", c)
    c = html.unescape(c).replace("**", "").replace("\xa0", " ")
    c = re.sub(r"[\U0001F300-\U0001FAFF☀-➿⭐✅❌\U0001F1E6-\U0001F1FF]", " ", c)
    return re.sub(r"\s+", " ", c).strip(" |")

def _links(c):
    return [a or b for a, b in LINK_RE.findall(c)]

def parse_md_tables(text, source):
    out, header, section, last_company = [], None, "", ""
    for line in text.splitlines():
        s = line.strip()
        if s.startswith("#"):
            section = _cell_text(s.lstrip("#")); header = None
            continue
        if not s.startswith("|"):
            header = None if not s else header
            continue
        cells = [c.strip() for c in s.strip("|").split("|")]
        if all(re.fullmatch(r":?-{2,}:?", c.replace(" ", "")) for c in cells if c):
            continue
        low = [_cell_text(c).lower() for c in cells]
        if any(h in ("company", "role", "position", "job title") for h in low) and any(h in ("role", "position", "job title", "title") for h in low):
            header = low
            continue
        if not header or len(cells) < 2:
            continue
        row = dict(zip(header, cells))
        comp_cell = row.get("company")
        title_cell = row.get("role") or row.get("position") or row.get("job title") or row.get("title") or ""
        company = _cell_text(comp_cell) if comp_cell is not None else section
        if company in ("↳", "", "-") and comp_cell is not None:
            company = last_company
        last_company = company
        title = _cell_text(title_cell)
        loc = _cell_text(row.get("location") or row.get("where and pay") or "")
        posted = row.get("posted") or row.get("date posted") or row.get("age") or row.get("date") or ""
        posted = _cell_text(posted)
        links = []
        for k in ("apply", "application/link", "link", "posting", "application"):
            if k in row:
                links += _links(row[k])
        links += _links(title_cell)
        url = max(links, key=url_rank) if links else ""
        if not title or "🔒" in s:
            continue
        out.append({"company": company, "title": title, "location": loc, "url": url, "all_urls": links,
                    "posted": parse_posted(posted), "posted_raw": posted, "source": source})
    return out

def fetch_tracker(name, url, fmt):
    raw = _req(url, timeout=40).decode("utf-8", "replace")
    if fmt == "applyguy":
        d = json.loads(raw)
        return [{"company": j.get("company", ""), "title": j.get("title", ""), "location": j.get("location", ""),
                 "url": j.get("listingUrl") or j.get("url", ""), "posted": parse_posted(j.get("posted")),
                 "posted_raw": j.get("age"), "source": name, "terms": [j.get("season")] if j.get("season") else []}
                for j in d.get("jobs", [])]
    return parse_md_tables(raw, name)

# ----------------------------------------------------------------------------- sources: direct ATS boards
def _iso(s):
    return parse_posted(s) if s else None

def ats_greenhouse(b):
    # EU-hosted boards are served by the main API too (boards-api.eu.greenhouse.io doesn't resolve)
    base = "https://boards-api.greenhouse.io"
    d = get_json(f"{base}/v1/boards/{b['slug']}/jobs")
    for j in d.get("jobs", []):
        yield {"title": j.get("title", ""), "location": (j.get("location") or {}).get("name", ""),
               "url": j.get("absolute_url"), "posted": _iso(j.get("first_published") or j.get("updated_at")),
               "detail": ("gh", base, b["slug"], j.get("id")), "id": f"u:gh:{j.get('id')}"}

def ats_lever(b):
    base = "https://api.eu.lever.co" if b.get("eu") else "https://api.lever.co"
    d = get_json(f"{base}/v0/postings/{b['slug']}?mode=json")
    for j in d:
        cat = j.get("categories") or {}
        txt = " ".join([j.get("descriptionPlain") or "", j.get("additionalPlain") or ""] +
                       [" ".join(re.sub(r"<[^>]+>", " ", l.get("content", "")) for l in j.get("lists", []))])
        yield {"title": j.get("text", ""), "location": cat.get("location") or ", ".join(cat.get("allLocations") or []),
               "url": j.get("hostedUrl"), "posted": (j.get("createdAt") or 0) / 1000 or None, "text": txt,
               "id": f"u:lv:{j.get('id')}"}

def ats_ashby(b):
    d = get_json(f"https://api.ashbyhq.com/posting-api/job-board/{b['slug']}")
    for j in d.get("jobs", []):
        if j.get("isListed") is False:
            continue
        locs = [j.get("location") or ""] + [x.get("location", "") for x in j.get("secondaryLocations") or []]
        yield {"title": j.get("title", ""), "location": "; ".join(l for l in locs if l), "url": j.get("jobUrl"),
               "posted": _iso(j.get("publishedAt")), "text": j.get("descriptionPlain"), "id": f"u:ab:{j.get('id')}"}

def ats_workday(b):
    host, tenant, site = b["host"], b["tenant"], b["site"]
    base = f"https://{host}/wday/cxs/{tenant}/{site}"
    page_root = f"https://{host}/recruiting/{tenant}/{site}" if "myworkdaysite" in host else f"https://{host}/{site}"
    seen = set()
    for q in b.get("queries") or ["internship", "intern", "co-op"]:
        posts, off, total = [], 0, None
        while True:
            d = post_json(f"{base}/jobs", {"appliedFacets": {}, "limit": 20, "offset": off, "searchText": q})
            page = d.get("jobPostings", []) or []
            posts += page
            if total is None:
                total = d.get("total") or 0
            off += 20
            # Workday search is fuzzy and sorted by relevance: stop once a page has no intern-like titles
            if not page or off >= min(total, b.get("max_results", 120)) or not any(INTERN_RE.search(x.get("title", "")) for x in page):
                break
        for j in posts:
            p = j.get("externalPath", "")
            if p in seen:
                continue
            seen.add(p)
            req = (j.get("bulletFields") or [""])[0]
            yield {"title": j.get("title", ""), "location": j.get("locationsText", ""), "url": page_root + p,
                   "posted": parse_posted(j.get("postedOn")), "posted_raw": j.get("postedOn"),
                   "detail": ("wd", base, p), "id": url_key(page_root + p)}

def ats_smartrecruiters(b):
    d = get_json(f"https://api.smartrecruiters.com/v1/companies/{b['slug']}/postings?q=intern&limit=100")
    for j in d.get("content", []):
        loc = j.get("location") or {}
        yield {"title": j.get("name", ""), "location": ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x),
               "country": "" if loc.get("remote") and not loc.get("country") else (loc.get("country") or ""),
               "url": f"https://jobs.smartrecruiters.com/{b['slug']}/{j.get('id')}", "posted": _iso(j.get("releasedDate")),
               "detail": ("sr", b["slug"], j.get("id")), "id": f"u:sr:{j.get('id')}"}

def ats_oracle(b):
    host, site = b["host"], b["site"]
    url = (f"https://{host}/hcmRestApi/resources/latest/recruitingCEJobRequisitions?onlyData=true"
           f"&expand=requisitionList.secondaryLocations&finder=findReqs;siteNumber={site},limit=50,keyword=intern,sortBy=POSTING_DATES_DESC")
    d = get_json(url)
    for it in d.get("items", []):
        for j in it.get("requisitionList", []) or []:
            yield {"title": j.get("Title", ""), "location": j.get("PrimaryLocation", ""),
                   "url": f"https://{host}/hcmUI/CandidateExperience/en/sites/{site}/job/{j.get('Id')}",
                   "posted": _iso(j.get("PostedDate")), "id": f"u:or:{host.split('.')[0]}:{j.get('Id')}"}

def ats_jibe(b):
    d = get_json(f"https://{b['host']}/api/jobs?keywords=intern&sortBy=posted_date&descending=true&page=1&limit=100")
    for w in d.get("jobs", []):
        j = w.get("data", w)
        rid = j.get("req_id") or j.get("slug")
        loc = ", ".join(x for x in [j.get("city"), j.get("state"), j.get("country")] if x)
        yield {"title": j.get("title", ""), "location": loc or j.get("full_location", ""),
               "url": j.get("apply_url") or f"https://{b['host']}/jobs/{rid}", "posted": _iso(j.get("posted_date") or j.get("create_date")),
               "text": (j.get("description") or "") + " " + (j.get("qualifications") or ""), "id": f"u:jb:{b['host']}:{rid}"}

def ats_eightfold(b):
    # /api/apply/v2/jobs now answers 403 "Not authorized for PCSX"; /api/pcsx/search is the live endpoint
    host = b.get("host") or f"{b['slug']}.eightfold.ai"
    dom = b.get("domain") or f"{b['slug']}.com"
    seen = set()
    for q in ("intern", "co-op"):
        for start in (0, 10, 20, 30, 40):
            if b.get("_v2"):
                d = get_json(f"https://{host}/api/apply/v2/jobs?domain={dom}&query={urllib.parse.quote(q)}&start={start}&num=10&sort_by=timestamp")
                pos = d.get("positions") or []
            else:
                try:
                    d = get_json(f"https://{host}/api/pcsx/search?domain={dom}&query={urllib.parse.quote(q)}&location=&start={start}&sort_by=timestamp")
                except urllib.error.HTTPError as e:
                    if e.code != 403:
                        raise
                    b["_v2"] = True   # some tenants (e.g. Netflix) haven't moved to PCSX: use the older endpoint
                    d = get_json(f"https://{host}/api/apply/v2/jobs?domain={dom}&query={urllib.parse.quote(q)}&start={start}&num=10&sort_by=timestamp")
                pos = ((d.get("data") or {}).get("positions")) if "data" in d else d.get("positions")
                pos = pos or []
            for j in pos:
                if j.get("id") in seen:
                    continue
                seen.add(j.get("id"))
                locs = j.get("standardizedLocations") or j.get("locations") or j.get("location") or []
                url = j.get("positionUrl") or j.get("canonicalPositionUrl") or f"/careers/job/{j.get('id')}"
                if url.startswith("/"):
                    url = f"https://{host}{url}"
                ts = j.get("postedTs") or j.get("t_create")
                yield {"title": j.get("name", ""), "location": "; ".join(locs) if isinstance(locs, list) else str(locs),
                       "url": url, "posted": int(ts) if ts else None, "id": f"u:ef:{host}:{j.get('id')}"}
            if len(pos) < 10:
                break

def ats_rippling(b):
    d = get_json(f"https://api.rippling.com/platform/api/ats/v1/board/{b['slug']}/jobs")
    for j in d if isinstance(d, list) else d.get("items", []):
        yield {"title": j.get("name", ""), "location": (j.get("workLocation") or {}).get("label", ""),
               "url": j.get("url"), "posted": None, "id": f"u:rp:{j.get('uuid')}"}

def ats_workable(b):
    d = post_json(f"https://apply.workable.com/api/v3/accounts/{b['slug']}/jobs", {"query": "intern", "location": [], "department": [], "worktype": [], "remote": []})
    for j in d.get("results", []):
        loc = j.get("location") or {}
        yield {"title": j.get("title", ""), "location": ", ".join(x for x in [loc.get("city"), loc.get("region"), loc.get("country")] if x),
               "url": f"https://apply.workable.com/{b['slug']}/j/{j.get('shortcode')}/", "posted": _iso(j.get("published")),
               "id": f"u:wk:{j.get('shortcode')}"}

def ats_recruitee(b):
    d = get_json(f"https://{b['slug']}.recruitee.com/api/offers/")
    for j in d.get("offers", []):
        yield {"title": j.get("title", ""), "location": j.get("location", ""), "url": j.get("careers_url"),
               "posted": _iso(j.get("published_at")), "text": j.get("description"), "id": f"u:rc:{j.get('id')}"}

def ats_bamboohr(b):
    d = get_json(f"https://{b['slug']}.bamboohr.com/careers/list")
    for j in d.get("result", []):
        loc = j.get("location") or {}
        yield {"title": j.get("jobOpeningName", ""), "location": ", ".join(x for x in [loc.get("city"), loc.get("state")] if x),
               "url": f"https://{b['slug']}.bamboohr.com/careers/{j.get('id')}", "posted": None, "id": f"u:bh:{b['slug']}:{j.get('id')}"}

def ats_successfactors(b):
    t = get_text(f"https://{b['host']}/search/?q=intern&sortColumn=referencedate&sortDirection=desc")
    for m in re.finditer(r'<a[^>]+class="jobTitle-link"[^>]+href="([^"]+)"[^>]*>([^<]+)</a>', t):
        href, title = m.group(1), html.unescape(m.group(2)).strip()
        yield {"title": title, "location": "", "url": urllib.parse.urljoin(f"https://{b['host']}/", href), "posted": None,
               "id": "u:sf:%s:%s" % (b["host"], (re.search(r"/(\d{6,})/?", href) or re.search(r"(.*)", href)).group(1))}

def ats_icims(b):
    t = get_text(f"https://{b['host']}/jobs/search?ss=1&searchKeyword=intern&in_iframe=1")
    for m in re.finditer(r'href="(https?://[^"]+/jobs/(\d+)/[^"]*/job[^"]*)"[^>]*>\s*(?:<[^>]+>\s*)*([^<]{4,160})<', t):
        yield {"title": html.unescape(m.group(3)).strip(), "location": "", "url": m.group(1).split("?")[0], "posted": None,
               "id": f"u:jb:{b['host']}:{m.group(2)}"}

def ats_amazon(b):
    d = get_json("https://www.amazon.jobs/en/search.json?base_query=intern&sort=recent&result_limit=100&country=USA")
    for j in d.get("jobs", []):
        yield {"title": j.get("title", ""), "location": j.get("normalized_location") or j.get("location", ""),
               "url": "https://www.amazon.jobs" + (j.get("job_path") or ""), "posted": parse_posted(j.get("posted_date")),
               "text": (j.get("basic_qualifications") or "") + " " + (j.get("description") or ""), "id": f"u:amz:{j.get('id_icims') or j.get('id')}"}

def _gslug(t):
    return "-".join(re.sub(r"[^a-z0-9 ]+", "", (t or "").lower()).split())

def ats_google(b):
    # google.com/about/careers server-renders the newest results as JSON inside the page (ds:1)
    seen = set()
    for q in ("intern", "student researcher"):
        for page in (1, 2, 3):
            raw = _req("https://www.google.com/about/careers/applications/jobs/results/?" + urllib.parse.urlencode(
                {"q": q, "sort_by": "date", "page": page}), timeout=30).decode("utf-8", "replace")
            i = raw.find("key: 'ds:1'")
            j = raw.find("data:", i)
            k = raw.find(", sideChannel", j)
            if i < 0 or j < 0 or k < 0:
                raise ValueError("Google careers page layout changed")
            data = json.loads(raw[j + 5:k])
            recs = (data[0] if data else None) or []
            for r in recs:
                if not r or r[0] in seen:
                    continue
                seen.add(r[0])
                org = r[7] if len(r) > 7 and isinstance(r[7], str) else "Google"
                company = "Google DeepMind" if "deepmind" in org.lower() else ("Google" if org in ("Google", "YouTube") else org)
                locs = "; ".join(l[0] for l in (r[9] or []) if l and isinstance(l[0], str)) if len(r) > 9 else ""
                ts = r[12][0] if len(r) > 12 and isinstance(r[12], list) and r[12] else None
                url = f"https://www.google.com/about/careers/applications/jobs/results/{r[0]}-{_gslug(r[1])}"
                yield {"title": r[1], "location": locs, "url": url, "posted": int(ts) if ts else None,
                       "id": f"u:google:{r[0]}", "company_override": company}
            if len(recs) < 20:
                break

def ats_apple(b):
    # jobs.apple.com's own search API; the Students > Internships team holds every US internship posting
    seen = set()
    for page in (1, 2, 3):
        d = post_json("https://jobs.apple.com/api/v1/search", {
            "query": "", "page": page, "locale": "en-us", "sort": "newest",
            "filters": {"locations": ["postLocation-USA"], "teams": [{"team": "teamsAndSubTeams-STDNT", "subTeam": "subTeam-INTRN"}]},
            "format": {"longDate": "MMMM D, YYYY", "mediumDate": "MMM D, YYYY"}})
        res = ((d.get("res") or {}).get("searchResults")) or []
        for j in res:
            pid = j.get("positionId") or j.get("id")
            if pid in seen:
                continue
            seen.add(pid)
            url = f"https://jobs.apple.com/en-us/details/{pid}/{j.get('transformedPostingTitle') or 'job'}"
            locs = "; ".join(", ".join(x for x in [l.get("name"), l.get("countryName")] if x) for l in (j.get("locations") or []))
            yield {"title": j.get("postingTitle", "").strip(), "location": locs or "United States", "url": url,
                   "posted": _iso(j.get("postDateInGMT")), "id": f"u:apple:{pid}", "text": j.get("jobSummary")}
        if len(res) < 20:
            break


# ----------------------------------------------------------------------------- company career sites (no standard ATS)
def _strip(h):
    return re.sub(r"\s+", " ", html.unescape(re.sub(r"<[^>]+>", " ", h or ""))).strip()

def ats_avature(b):
    """Avature career sites (Synopsys, Bloomberg, EA, Deloitte, Siemens): keyword search page, JobDetail links."""
    base = f"https://{b['host']}/{b.get('path', 'careers')}"
    seen = set()
    for q in b.get("queries") or ["intern", "co-op"]:
        for off in (0, 50, 100):
            t = get_text(f"{base}/SearchJobs/{urllib.parse.quote(q)}?jobRecordsPerPage=50&jobOffset={off}")
            n = 0
            for m in re.finditer(r'<a[^>]+href="((?:https?://[^"/]+)?/[^"]*?JobDetail/([^"/?]+)/(\d+))[^"]*"[^>]*>(.*?)</a>', t, re.S):
                url, slug, jid, inner = m.groups()
                url = urllib.parse.urljoin(base + "/", url)
                if jid in seen:
                    continue
                title = _strip(inner) or slug.replace("-", " ")
                if len(title) < 4:
                    continue
                seen.add(jid); n += 1
                tail = t[m.end():m.end() + 1500]
                loc = re.search(r'(?:location|Location)[^>]*>\s*(?:<[^>]+>\s*)*([^<]{3,80})<', tail)
                yield {"title": title, "location": _strip(loc.group(1)) if loc else "", "url": url, "posted": None,
                       "id": f"u:av:{b['host']}:{jid}"}
            if n < 40:
                break

def ats_talentbrew(b):
    """Radancy TalentBrew sites (jobs.intuit.com and others): /search-jobs/<q> result list."""
    seen = set()
    for q in b.get("queries") or ["intern"]:
        for pg in (1, 2, 3):
            t = get_text(f"https://{b['host']}/search-jobs/{urllib.parse.quote(q)}" + (f"?p={pg}" if pg > 1 else ""))
            n = 0
            for m in re.finditer(r'<a href="(/job/[^"]+/(\d{6,}))"[^>]*>(.*?)</a>', t, re.S):
                path, jid, inner = m.groups()
                if jid in seen:
                    continue
                seen.add(jid); n += 1
                h = re.search(r"<h2[^>]*>(.*?)</h2>", inner, re.S)
                loc = re.search(r'class="job-location"[^>]*>(.*?)<', inner, re.S)
                dt = re.search(r'class="job-date-posted"[^>]*>(.*?)<', inner, re.S)
                yield {"title": _strip(h.group(1) if h else inner), "location": _strip(loc.group(1)) if loc else "",
                       "url": f"https://{b['host']}{path}", "posted": parse_posted(_strip(dt.group(1))) if dt else None,
                       "id": f"u:tb:{b['host']}:{jid}"}
            if n < 10:
                break

def ats_janestreet(b):
    for j in get_json("https://www.janestreet.com/jobs/main.json"):
        av = j.get("availability") or ""
        if not re.search(r"intern", av + " " + (j.get("position") or ""), re.I):
            continue
        yield {"title": j.get("position", ""), "location": j.get("city", ""), "posted": None,
               "url": f"https://www.janestreet.com/join-jane-street/position/{j['id']}/", "id": f"u:js:{j['id']}"}

IBM_BODY = {"appId": "careers", "scopes": ["careers2"], "lang": "zz", "localeSelector": {}, "p": 1,
            "_source": ["_id", "title", "url", "dcdate", "field_keyword_18", "field_keyword_19"],
            "sort": [{"dcdate": "desc"}, {"_score": "desc"}]}
def ats_ibm(b):
    seen = set()
    for q in ("intern", "co-op"):
        body = dict(IBM_BODY, size=100, sm={"query": q, "lang": "zz"},
                    query={"bool": {"must": [{"simple_query_string": {"query": q, "fields": ["title^3", "keywords^1", "body^1", "field_text_01"]}}]}})
        for h in (post_json("https://www-api.ibm.com/search/api/v2", body).get("hits") or {}).get("hits") or []:
            s = h.get("_source") or {}
            url = s.get("url") or ""
            jid = (re.search(r"jobId=(\d+)", url) or re.search(r"(.*)", url)).group(1)
            if not url or jid in seen:
                continue
            seen.add(jid)
            yield {"title": s.get("title", ""), "location": s.get("field_keyword_19", ""), "url": url,
                   "posted": parse_posted(s.get("dcdate")), "id": f"u:ibm:{jid}"}

def ats_tiktok(b):
    """TikTok's careers API (lifeattiktok.com); b may set website_path for ByteDance-family sites."""
    wp = b.get("website_path", "tiktok")
    hdr = {"website-path": wp, "Origin": "https://lifeattiktok.com", "Referer": "https://lifeattiktok.com/"}
    seen = set()
    for q in ("intern", "co-op"):
        for off in (0, 100, 200):
            d = post_json("https://api.lifeattiktok.com/api/v1/public/supplier/search/job/posts",
                          {"recruitment_id_list": [], "job_category_id_list": [], "subject_id_list": [], "location_code_list": [],
                           "keyword": q, "limit": 100, "offset": off}, headers=hdr)
            posts = ((d.get("data") or {}).get("job_post_list")) or []
            for j in posts:
                if j.get("id") in seen:
                    continue
                seen.add(j.get("id"))
                c = j.get("city_info") or {}
                parts, x = [], c
                while x:
                    parts.append(x.get("en_name") or x.get("i18n_name") or "")
                    x = x.get("parent")
                ts = j.get("publish_time") or j.get("create_time")
                yield {"title": j.get("title", ""), "location": ", ".join(p for p in parts if p),
                       "url": f"https://lifeattiktok.com/search/{j['id']}", "posted": parse_posted(int(ts)) if ts else None,
                       "id": f"u:tt:{j['id']}"}
            if len(posts) < 100:
                break

def ats_jobvite(b):
    t = get_text(f"https://jobs.jobvite.com/{b['slug']}/search?q=intern")
    for m in re.finditer(r'<a href="(/%s/job/([A-Za-z0-9]+))"[^>]*>(.*?)</a>(.{0,600})' % re.escape(b["slug"]), t, re.S):
        path, jid, inner, tail = m.groups()
        loc = re.search(r'jv-job-list-location[^>]*>(.*?)</', tail, re.S)
        yield {"title": _strip(inner), "location": _strip(loc.group(1)) if loc else "", "url": "https://jobs.jobvite.com" + path,
               "posted": None, "id": f"u:jv:{b['slug']}:{jid}"}

def ats_deshaw(b):
    seen = set()
    for page in ("internships", "choose-your-path"):
        t = get_text(f"https://www.deshaw.com/careers/{page}")
        for m in re.finditer(r'href="(/careers/([a-z0-9-]+)-(\d{3,}))"[^>]*>(.*?)</a>', t, re.S):
            path, slug, jid, inner = m.groups()
            if jid in seen:
                continue
            seen.add(jid)
            title = re.sub(r"^icon\s+", "", _strip(inner)).split(" : ")[0].strip() or slug.replace("-", " ").title()
            loc = re.search(r"\(([^)]+)\)", title)
            yield {"title": title, "location": loc.group(1) if loc else "", "url": "https://www.deshaw.com" + path, "posted": None, "id": f"u:des:{jid}"}

ATS = {"greenhouse": ats_greenhouse, "lever": ats_lever, "ashby": ats_ashby, "workday": ats_workday,
       "smartrecruiters": ats_smartrecruiters, "oracle": ats_oracle, "jibe": ats_jibe, "eightfold": ats_eightfold,
       "rippling": ats_rippling, "workable": ats_workable, "recruitee": ats_recruitee, "bamboohr": ats_bamboohr,
       "successfactors": ats_successfactors, "icims": ats_icims, "amazon": ats_amazon, "apple": ats_apple, "google": ats_google,
       "avature": ats_avature, "talentbrew": ats_talentbrew, "janestreet": ats_janestreet, "ibm": ats_ibm,
       "tiktok": ats_tiktok, "jobvite": ats_jobvite, "deshaw": ats_deshaw}

PROBES = {  # one cheap request per ATS family to learn if this network can reach it at all
    "greenhouse": "https://boards-api.greenhouse.io/v1/boards/anthropic/jobs",
    "lever": "https://api.lever.co/v0/postings/palantir?mode=json&limit=1",
    "ashby": "https://api.ashbyhq.com/posting-api/job-board/ramp",
    "workday": "https://nvidia.wd5.myworkdayjobs.com/wday/cxs/nvidia/NVIDIAExternalCareerSite/jobs",
    "smartrecruiters": "https://api.smartrecruiters.com/v1/companies/BoschGroup/postings?limit=1",
    "rippling": "https://api.rippling.com/platform/api/ats/v1/board/omnis-corporation/jobs",
    "amazon": "https://www.amazon.jobs/en/search.json?base_query=intern&result_limit=1",
}

def probe_family(fam):
    url = PROBES.get(fam)
    if not url:
        return True
    try:
        if fam == "workday":
            post_json(url, {"appliedFacets": {}, "limit": 1, "offset": 0, "searchText": "intern"}, timeout=12)
        else:
            _req(url, timeout=12)
        return True
    except Blocked:
        return False
    except Exception:
        return True  # reachable but errored; let per-board handling deal with it

def fetch_detail_text(item):
    d = item.get("detail")
    try:
        if not d:
            return item.get("text")
        if d[0] == "gh":
            j = get_json(f"{d[1]}/v1/boards/{d[2]}/jobs/{d[3]}", timeout=15)
            return j.get("content")
        if d[0] == "wd":
            j = get_json(f"{d[1]}{d[2]}", timeout=15)
            return (j.get("jobPostingInfo") or {}).get("jobDescription")
        if d[0] == "sr":
            j = get_json(f"https://api.smartrecruiters.com/v1/companies/{d[1]}/postings/{d[2]}", timeout=15)
            return json.dumps(j.get("jobAd", {}))
    except Exception:
        return item.get("text")
    return item.get("text")

# ----------------------------------------------------------------------------- state
def load_json(path, default):
    try:
        with open(path) as f:
            return json.load(f)
    except Exception:
        return default

def atomic_write(path, obj):
    tmp = path + ".tmp%d" % os.getpid()
    with open(tmp, "w") as f:
        json.dump(obj, f, separators=(",", ":"))
    os.replace(tmp, path)

# ----------------------------------------------------------------------------- main
def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--state-dir", default=HERE)
    ap.add_argument("--registry", default=os.path.join(HERE, "companies.json"))
    ap.add_argument("--sources", default="simplify,trackers,direct")
    ap.add_argument("--workers", type=int, default=24)
    ap.add_argument("--max-seconds", type=float, default=300)
    ap.add_argument("--lookback-hours", type=float, default=0, help="also list matches first seen within this many hours")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--all-companies", action="store_true", help="scan every board, not only rated ones + DC area + recent posters")
    ap.add_argument("--no-detail", action="store_true", help="skip per-posting citizenship check")
    args = ap.parse_args()
    t0 = time.time()
    global DEADLINE
    DEADLINE = t0 + args.max_seconds
    sd = args.state_dir
    seen_path, fs_path, bs_path = (os.path.join(sd, n) for n in ("seen.json", "firstseen.json", "board_state.json"))
    err_log = os.path.join(sd, "errors.log")
    seen = load_json(seen_path, {"last_check_utc": 0, "seen_ids": []})
    seen_set = set(seen.get("seen_ids", []))
    filter_changed = seen.get("filter_version", 1) != FILTER_VERSION
    firstseen = load_json(fs_path, {})          # key -> {"t": first ts, "src": {source: ts}}
    board_state = load_json(bs_path, {})        # board_key -> {"first": ts, "ok": ts, "err": str, "n": int}
    reg = Registry(args.registry)
    srcs = set(args.sources.split(","))
    errors, stats = [], {}
    items = []   # normalized postings from all sources

    def add_items(lst, source, ats=None, board_key=None):
        stats.setdefault(source, {"ok": 0, "items": 0, "errors": 0})
        stats[source]["ok"] += 1
        stats[source]["items"] += len(lst)
        for it in lst:
            it.setdefault("source", source)
            it["ats"] = ats
            it["board_key"] = board_key
            items.append(it)

    jobs = []
    pool = cf.ThreadPoolExecutor(max_workers=args.workers)
    # Rate-limited hosts get their own small pools, so their queue can't tie up the workers
    # that serve every other ATS (they'd otherwise sit blocked on the host semaphore).
    side_pools = {}
    def fam_pool(b):
        host = b.get("host") or ""
        for suf, n in _SEM_LIMITS.items():
            if b["ats"] == "workday" and suf == "myworkdayjobs.com" or host.endswith(suf):
                if suf not in side_pools:
                    side_pools[suf] = cf.ThreadPoolExecutor(max_workers=n)
                return side_pools[suf]
        return pool
    if "simplify" in srcs:
        jobs.append(("simplify", None, None, pool.submit(fetch_simplify)))
    if "trackers" in srcs:
        for name, url, fmt, _ in TRACKERS:
            jobs.append((name, None, None, pool.submit(fetch_tracker, name, url, fmt)))
    blocked_fams = []
    if "direct" in srcs:
        boards = []
        for c in reg.data["companies"]:
            if not args.all_companies and not c.get("scan", True):
                continue
            for b in c.get("boards", []):
                if b.get("disabled") or b.get("ats") not in ATS:
                    continue
                boards.append((c, b))
        # Rated (tier list, incl. G4), pursued and DC-area companies first, every run. The rest go
        # stalest-first, so if a run runs out of time the boards it skipped are first next run.
        pursuing = {norm_company(n) for n in reg.data.get("pursuing", [])}
        def _bkey(b):
            return b.get("key") or json.dumps({k: v for k, v in b.items() if k in ("ats", "slug", "host", "tenant", "site")}, sort_keys=True)
        def _prio(cb):
            c, b = cb
            top = TIER_RANK.get(c.get("tier"), -1) >= 0 or c.get("dc_area") or norm_company(c["name"]) in pursuing
            st = board_state.get(_bkey(b), {})
            return (0, -TIER_RANK.get(c.get("tier"), -1), 0) if top else (1, 0, max(st.get("ok") or 0, st.get("err_t") or 0))
        boards.sort(key=_prio)
        fams = sorted({b["ats"] for _, b in boards})
        probe = dict(zip(fams, pool.map(probe_family, fams)))
        blocked_fams = [f for f, ok in probe.items() if not ok]
        for c, b in boards:
            if not probe.get(b["ats"], True):
                continue
            bk = b.get("key") or json.dumps({k: v for k, v in b.items() if k in ("ats", "slug", "host", "tenant", "site")}, sort_keys=True)
            def run(b=b, c=c):
                t1 = time.time()
                try:
                    return [dict(x, company=x.pop("company_override", None) or c["name"]) for x in ATS[b["ats"]](b)]
                finally:
                    with _blocked_lock:
                        FAMILY_SECONDS[b["ats"]] = FAMILY_SECONDS.get(b["ats"], 0) + time.time() - t1
            jobs.append(("direct:" + b["ats"], b["ats"], bk, fam_pool(b).submit(run)))
    deadline = t0 + args.max_seconds
    skipped = 0
    for name, ats, bk, fut in jobs:
        if time.time() > deadline and not fut.done():
            skipped += 1   # out of time this run: try again next run, don't count as a board error
            continue
        try:
            res = fut.result(timeout=max(0, deadline - time.time()))
            add_items(res, name, ats, bk)
            if bk:
                st = board_state.setdefault(bk, {"first": NOW})
                if not st.get("first"):
                    st["first"] = NOW   # first successful fetch: baseline it
                st.update(ok=NOW, n=len(res), err="")
        except Blocked as e:
            stats.setdefault(name, {"ok": 0, "items": 0, "errors": 0, "blocked": 0})
            stats[name]["blocked"] = stats[name].get("blocked", 0) + 1
            continue
        except Exception as e:
            stats.setdefault(name, {"ok": 0, "items": 0, "errors": 0})
            stats[name]["errors"] += 1
            msg = "%s %s: %s" % (name, bk or "", (type(e).__name__ + " " + str(e))[:200])
            errors.append(msg)
            if bk:
                st = board_state.setdefault(bk, {"first": None})
                st.update(err=msg[:200], err_t=NOW)
    for p in [pool] + list(side_pools.values()):
        p.shutdown(wait=False, cancel_futures=True)

    # ---- classify, filter, dedupe
    known_sources = set(load_json(os.path.join(sd, "sources_seen.json"), []))
    new_sources = {s for s in stats if stats[s]["ok"] and s not in known_sources and s != "simplify"}
    new_boards = {it["board_key"] for it in items if it.get("board_key") and board_state.get(it["board_key"], {}).get("first") == NOW}
    groups = {}   # k_key -> merged record
    for it in items:
        title, company = it.get("title", ""), it.get("company", "")
        if not title:
            continue
        rc0 = reg.lookup(company)
        rank0 = TIER_RANK.get((rc0 or {}).get("tier"), -1)
        wide = (rank0 >= 5 or is_critical_name(company) or (rc0 and is_critical_name(rc0["name"]))
                or norm_company(company) in reg.pursuing or (rc0 and norm_company(rc0["name"]) in reg.pursuing))
        ok, why = role_ok_wide(title) if wide else role_ok(title)
        if not ok and why == "not role type" and (rank0 >= 0 or is_generic(title)):
            # "Intern", "Summer Intern 2027" etc.: at any rated company, or anywhere when the title says nothing else
            ok, why = True, ""
        terms = it.get("terms") or []
        if it["source"] == "simplify":
            if terms and not any(("2027" in t) or t == "N/A" for t in terms):
                # Simplify sometimes labels brand-new postings "Summer 2026"; trust the post date instead
                if not (any("Summer 2026" in t for t in terms) and (it.get("posted") or 0) > 1788220800):  # 2026-09-01
                    ok, why = False, "old term"
            if it.get("category") in ("Product", "Product Management") and ok and not wide:
                ok, why = False, "excluded role"
            if set(it.get("degrees") or []) and not ({"Bachelor's", "Associate's", "Bachelors"} & set(it.get("degrees") or [])):
                ok, why = False, "grad only"
        if not ok:
            continue
        cc = (it.get("country") or "").strip().upper()
        if cc and cc not in ("US", "USA", "UNITED STATES", "UNITED STATES OF AMERICA") or not is_us(it.get("location", "")):
            continue
        rc = reg.lookup(company)
        if rc:
            company = rc["name"]
        kk = k_key(company, title, it.get("location", ""))
        keys = {kk}
        if it["source"] == "simplify":
            keys.add(it["id"])
        for u in [it.get("url")] + (it.get("all_urls") or []):
            uk = url_key(u)
            if uk:
                keys.add(uk)
        if it.get("id"):
            keys.add(it["id"])
        # posting dates only from the company's own board or Simplify; other trackers' dates are often wrong
        it_posted = it.get("posted") if (it["source"].startswith("direct:") or it["source"] == "simplify") else None
        g = groups.get(kk)
        if not g:
            g = groups[kk] = {"company": company, "title": title.strip(), "location": it.get("location", ""), "url": it.get("url", ""),
                              "posted": it_posted, "terms": terms, "sources": {}, "keys": set(), "ats": it.get("ats"),
                              "text": it.get("text"), "detail": it.get("detail"), "sponsorship": it.get("sponsorship"),
                              "baseline": False, "item": it, "kk": kk}
        g["keys"] |= keys
        g["sources"].setdefault(it["source"], it.get("url"))
        if it_posted and (not g["posted"] or it_posted < g["posted"]):
            g["posted"] = it_posted
        # prefer the company's own posting URL over tracker links (jobright, zapply, simplify...)
        for u in [it.get("url")] + (it.get("all_urls") or []):
            if better_url(u, g["url"]):
                g["url"] = u
        if it.get("location") and it["location"] not in g["location"] and len(g["location"]) < 120:
            g["location"] = (g["location"] + "; " + it["location"]).strip("; ")
        if it["source"] in new_sources:
            g["baseline"] = True
        elif it.get("board_key") in new_boards:
            g["baseline"] = True
            g["new_board"] = True
        if it.get("board_key"):
            g.setdefault("boards", set()).add(it["board_key"])
        if it.get("inactive"):
            g["inactive_hit"] = True
        if it.get("text") and not g.get("text"):
            g["text"] = it["text"]
        if it.get("detail") and not g.get("detail"):
            g["detail"] = it["detail"]

    def groups_src_inactive(g):
        # True for every source when the only thing we know is a closed Simplify listing
        return [g.get("inactive_hit") and list(g["sources"]) == ["simplify"]]
    # One-time recovery: boards added on Nov 29 were baselined silently, so their older postings were never
    # reported. Report those once as backfill (posted in the last 14 days, or undated), then mark it done.
    RECOVER_TAG, RECOVER_SINCE = "boards-2026-11-29", 1795982400   # 2026-11-29T20:00Z
    recover_boards = set() if seen.get("rebackfill_done") == RECOVER_TAG else \
        {bk for bk, st in board_state.items() if (st.get("first") or 0) >= RECOVER_SINCE}
    reported = set()
    if recover_boards:
        rj = load_json(os.path.join(sd, "recent.json"), {})
        for r in (rj.get("items") or []) + (rj.get("backfill") or []):
            reported.add(r.get("url"))
            reported.add(((r.get("company") or "").lower(), (r.get("title") or "").lower()))
    def recent_or_undated(g):
        return not g["posted"] or NOW - g["posted"] < 14 * 86400
    out_new = []
    for kk, g in groups.items():
        is_seen = bool(g["keys"] & seen_set)
        if all(groups_src_inactive(g)):
            continue
        fs = firstseen.get(kk)
        known_before = bool(fs)
        if not fs:
            fs = firstseen[kk] = {"t": NOW, "src": {}}
        for s in g["sources"]:
            fs["src"].setdefault(s, NOW)
        fresh_posted = g["posted"] and NOW - g["posted"] < 6 * 3600
        report = (not is_seen) and (not g["baseline"] or fresh_posted)
        if not report and not is_seen and g.get("new_board") and recent_or_undated(g):
            # a board added to the registry: its older postings go out once, in the backfill digest
            report = True
            g["backfill"] = True
        if (not report and is_seen and recover_boards and (g.get("boards") or set()) & recover_boards
                and fs["t"] >= RECOVER_SINCE and recent_or_undated(g) and g["url"] not in reported
                and (g["company"].lower(), g["title"].strip().lower()) not in reported):
            report = True
            g["backfill"] = True
        if report and filter_changed and not (g["posted"] and NOW - g["posted"] < 24 * 3600):
            # matches only because the filter got looser: posted in the last 24 h is a normal alert;
            # older, report once as backfill if posted in the last 14 days
            report = bool(g["posted"] and NOW - g["posted"] < 14 * 86400)
            g["backfill"] = True
        if not report and args.lookback_hours and known_before and NOW - fs["t"] < args.lookback_hours * 3600:
            report = True
        if not report and args.lookback_hours and g["posted"] and NOW - g["posted"] < args.lookback_hours * 3600:
            report = True
        if report:
            out_new.append(g)

    # ---- citizenship / US-person check for what we are about to report
    def elig(g):
        if g.get("sponsorship") == "U.S. Citizenship is Required":
            return "citizen_or_clearance", "Simplify marks this as U.S. citizenship required"
        # backfill isn't urgent, and the run must end on time: skip the detail fetch for those
        skip = args.no_detail or g.get("backfill") or time.time() > deadline + 60
        txt = None if skip else fetch_detail_text(g)
        return eligibility_from_text(txt or g.get("text"))
    with cf.ThreadPoolExecutor(max_workers=8) as p2:
        eligs = list(p2.map(elig, out_new)) if out_new else []
    results = []
    for g, (st, note) in zip(out_new, eligs):
        cls = reg.classify(g["company"], g["title"], g.get("ats"))
        if st == "citizen_or_clearance":
            cls["crucial"] = False
        posted = g["posted"]
        rec = {
            "company": cls["canonical"] if cls["tier"] != "unrated" else g["company"], "title": g["title"],
            "location": g["location"][:160], "tier": cls["tier"], "group": cls["group"], "crucial": cls["crucial"] and st != "citizen_or_clearance",
            "group_label": GROUP_LABELS.get(cls["group"], "Group " + cls["group"]),
            "pursuing": cls["pursuing"], "url": g["url"],
            "posted_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(posted)) if posted else None,
            "posted_hours_ago": round((NOW - posted) / 3600, 1) if posted else None,
            "posted_precision": "none" if not posted else "exact" if (g["item"].get("source") in ("simplify",) or str(g["item"].get("posted_raw") or "").endswith("m") or g.get("ats") in ("greenhouse", "ashby", "lever", "oracle", "smartrecruiters")) else "approx (day)",
            "first_seen_utc": time.strftime("%Y-%m-%dT%H:%MZ", time.gmtime(firstseen[g["kk"]]["t"])),
            "terms": g["terms"], "source": sorted(g["sources"]),
            "eligibility": st, "eligibility_note": note[:240],
            "citizen_heavy_company": cls["citizen_heavy"], "dc_area": bool(DC_RE.search(g["location"] or "")),
        }
        if st == "citizen_or_clearance":
            rec["skip_reason"] = "posting requires U.S. citizenship or a clearance"
        if g.get("backfill"):
            rec["backfill"] = True
        results.append(rec)
    order = {"top": 0, "1": 1, "2": 2, "3": 3, "4": 4}
    results.sort(key=lambda r: (r.get("skip_reason") is not None, not r["crucial"], order.get(r["group"], 5), -TIER_RANK.get(r["tier"], -1), r["posted_utc"] or ""))

    # ---- write state (re-read and merge to avoid clobbering a concurrent writer)
    if not args.dry_run:
        cur = load_json(seen_path, {"last_check_utc": 0, "seen_ids": []})
        merged = list(dict.fromkeys(cur.get("seen_ids", []) + [k for g in groups.values() for k in sorted(g["keys"])]))
        if len(merged) > 120000:
            merged = merged[-120000:]
        cur["seen_ids"] = merged
        cur["filter_version"] = FILTER_VERSION
        if recover_boards:
            cur["rebackfill_done"] = RECOVER_TAG
        cur["last_check_utc"] = int(NOW)
        cur["schema"] = 2
        atomic_write(seen_path, cur)
        # keep firstseen for 45 days
        firstseen = {k: v for k, v in firstseen.items() if NOW - v["t"] < 45 * 86400}
        atomic_write(fs_path, firstseen)
        atomic_write(bs_path, board_state)
        atomic_write(os.path.join(sd, "sources_seen.json"), sorted(known_sources | {s for s in stats if stats[s]["ok"]}))
        if errors:
            with open(err_log, "a") as f:
                for e in errors:
                    f.write(time.strftime("%Y-%m-%dT%H:%M:%SZ ", time.gmtime(NOW)) + e + "\n")
        if results:
            with open(os.path.join(sd, "new_log.jsonl"), "a") as f:
                for r in results:
                    f.write(json.dumps(r) + "\n")
    out = {"run_utc": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(NOW)), "elapsed_s": round(time.time() - t0, 1),
           "new_count": len([r for r in results if not r.get("skip_reason")]), "new": results,
           "sources": stats, "blocked_families": sorted(set(blocked_fams) | {n.split(":")[1] for n, v in stats.items() if n.startswith("direct:") and v.get("blocked") and not v["ok"]}), "errors": len(errors),
           "baseline_sources": sorted(new_sources), "baseline_boards": len(new_boards), "skipped_out_of_time": skipped,
           "family_seconds": {k: round(v) for k, v in sorted(FAMILY_SECONDS.items(), key=lambda kv: -kv[1])}}
    json.dump(out, sys.stdout, indent=1)
    print()

if __name__ == "__main__":
    main()
    sys.stdout.flush()
    os._exit(0)   # don't wait on worker threads still stuck in slow requests

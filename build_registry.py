#!/usr/bin/env python3
"""Rebuild companies.json: tier list (tiers.py) + every job board seen in real posting URLs.

Board identifiers (Greenhouse/Lever/Ashby slugs, Workday tenant+site, Oracle site, etc.) are taken
from the employer URLs in Simplify's full listings history and the GitHub trackers, so each board is
backed by a real posting that was live on it. scan.py records last_ok per board when a direct request
returns jobs (on a network that can reach the job-board hosts).
Run: python3 build_registry.py        (weekly is plenty; slugs rarely change)
"""
import json, os, re, sys, time, collections
from urllib.parse import urlparse, parse_qs
HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import scan, tiers

PATS = [
 ('greenhouse', re.compile(r'https?://(?:job-boards|boards)\.(eu\.)?greenhouse\.io/(?:embed/job_app\?for=)?([A-Za-z0-9_-]+)')),
 ('lever', re.compile(r'https?://jobs\.(eu\.)?lever\.co/([^/?#]+)')),
 ('ashby', re.compile(r'https?://jobs\.ashbyhq\.com/([^/?#]+)')),
 ('workday', re.compile(r'https?://([a-z0-9-]+)\.(wd\d+)\.myworkdayjobs\.com/(?:[a-zA-Z]{2}-[a-zA-Z]{2}/)?([^/?#]+)/', re.I)),
 ('workdaysite', re.compile(r'https?://(wd\d+)\.myworkdaysite\.com/(?:[a-zA-Z]{2}-[a-zA-Z]{2}/)?recruiting/([^/]+)/([^/?#]+)', re.I)),
 ('smartrecruiters', re.compile(r'https?://(?:jobs|careers)\.smartrecruiters\.com/([^/?#]+)')),
 ('oracle', re.compile(r'https?://([a-z0-9-]+\.fa(?:\.[a-z0-9-]+)*\.oraclecloud\.com)/hcmUI/CandidateExperience/[A-Za-z-]+/sites/([^/?#]+)')),
 ('rippling', re.compile(r'https?://ats\.rippling\.com/([^/?#]+)')),
 ('workable', re.compile(r'https?://apply\.workable\.com/([^/?#]+)')),
 ('recruitee', re.compile(r'https?://([a-z0-9-]+)\.recruitee\.com')),
 ('bamboohr', re.compile(r'https?://([a-z0-9-]+)\.bamboohr\.com')),
 ('eightfold', re.compile(r'https?://([a-z0-9-]+)\.eightfold\.ai')),
 ('icims', re.compile(r'https?://([a-z0-9-]+\.icims\.com)')),
]
def classify(url):
    if not url: return None
    for name, p in PATS:
        m = p.search(url)
        if not m: continue
        g = m.groups()
        if name == 'greenhouse':
            if g[1].lower() in ('embed', 'v1'): return None
            return {'ats': 'greenhouse', 'slug': g[1].lower(), 'eu': bool(g[0])}
        if name == 'lever': return {'ats': 'lever', 'slug': g[1], 'eu': bool(g[0])}
        if name == 'ashby': return {'ats': 'ashby', 'slug': g[0]}
        if name == 'workday':
            if g[2].lower() in ('job', 'details', 'wday'): return None
            return {'ats': 'workday', 'host': f'{g[0].lower()}.{g[1].lower()}.myworkdayjobs.com', 'tenant': g[0].lower(), 'site': g[2]}
        if name == 'workdaysite': return {'ats': 'workday', 'host': f'{g[0].lower()}.myworkdaysite.com', 'tenant': g[1].lower(), 'site': g[2]}
        if name == 'smartrecruiters': return {'ats': 'smartrecruiters', 'slug': g[0]}
        if name == 'oracle': return {'ats': 'oracle', 'host': g[0], 'site': g[1]}
        if name in ('rippling', 'workable'): return {'ats': name, 'slug': g[0]}
        if name in ('recruitee', 'bamboohr', 'eightfold'):
            if g[0] in ('www', 'app', 'careers', 'jobs'): return None
            return {'ats': name, 'slug': g[0]}
        if name == 'icims': return {'ats': 'icims', 'host': g[0]}
    u = urlparse(url); q = parse_qs(u.query)
    if 'icims' in q: return {'ats': 'jibe', 'host': u.netloc.lower()}
    if q.get('ats') == ['successfactors']: return {'ats': 'successfactors', 'host': u.netloc.lower()}
    if 'amazon.jobs' in u.netloc: return {'ats': 'amazon', 'slug': 'amazon'}
    return None

def bkey(b): return json.dumps({k: str(b[k]).lower() for k in ('ats', 'slug', 'host', 'tenant', 'site') if k in b}, sort_keys=True)

def main():
    simp = scan.get_json('https://raw.githubusercontent.com/SimplifyJobs/Summer2027-Internships/dev/.github/scripts/listings.json', timeout=60)
    rows = [{'company': x['company_name'], 'url': x['url'], 'title': x['title'], 'posted': x.get('date_posted') or 0,
             'cat': x.get('category'), 'loc': '; '.join(x.get('locations') or []), 'src': 'simplify'} for x in simp]
    for name, url, fmt, _ in scan.TRACKERS:
        try:
            for it in scan.fetch_tracker(name, url, fmt):
                for u in [it.get('url')] + (it.get('all_urls') or []):
                    rows.append({'company': it['company'], 'url': u, 'title': it['title'], 'posted': it.get('posted') or 0,
                                 'cat': None, 'loc': it.get('location', ''), 'src': name})
        except Exception as e:
            print('tracker failed', name, e, file=sys.stderr)
    # tier lookup
    tier_of, canon, aliases = {}, {}, collections.defaultdict(list)
    for line in tiers.TIERS.strip().splitlines():
        t, rest = line.split('|', 1)
        for ent in rest.split(';'):
            names = [n.strip() for n in ent.split('|') if n.strip()]
            if not names: continue
            for n in names:
                tier_of.setdefault(scan.norm_company(n), t); canon.setdefault(scan.norm_company(n), names[0])
            aliases[names[0]] += names[1:]
    dc = {scan.norm_company(n) for n in tiers.DC_AREA}
    cit = {scan.norm_company(n) for n in tiers.CITIZEN_HEAVY}
    comps = {}
    REL = {'Software', 'Hardware', 'AI/ML/Data', 'Quant', 'Software Engineering', 'Data Science, AI & Machine Learning', None}
    for r in rows:
        b = classify(r['url'])
        if not b: continue
        n = scan.norm_company(r['company'])
        if not n: continue
        cname = canon.get(n) or r['company']
        c = comps.setdefault(cname, {'name': cname, 'tier': tier_of.get(scan.norm_company(cname)), 'aliases': set(aliases.get(cname, [])), 'boards': {}, 'n_rel': 0, 'last': 0, 'dc_hits': 0})
        if r['company'] != cname: c['aliases'].add(r['company'])
        k = bkey(b)
        e = c['boards'].setdefault(k, dict(b, evidence={'postings': 0, 'last_posting_utc': 0, 'sources': set()}))
        e['evidence']['postings'] += 1
        e['evidence']['last_posting_utc'] = max(e['evidence']['last_posting_utc'], int(r['posted'] or 0))
        e['evidence']['sources'].add(r['src'])
        ok, _ = scan.role_ok(r['title'])
        if r['cat'] in REL and ok: c['n_rel'] += 1
        c['last'] = max(c['last'], int(r['posted'] or 0))
        if scan.DC_RE.search(r['loc'] or ''): c['dc_hits'] += 1
    # manual boards for tier-list companies whose boards the URLs don't reveal
    manual = json.load(open(os.path.join(HERE, 'manual_boards.json'))) if os.path.exists(os.path.join(HERE, 'manual_boards.json')) else {}
    for cname, blist in manual.items():
        if cname.startswith('_'): continue
        c = comps.setdefault(cname, {'name': cname, 'tier': tier_of.get(scan.norm_company(cname)), 'aliases': set(aliases.get(cname, [])), 'boards': {}, 'n_rel': 0, 'last': 0, 'dc_hits': 0})
        for b in blist:
            k = bkey(b)
            if k in c['boards']:
                c['boards'][k].update({x: v for x, v in b.items() if x not in ('ats', 'slug', 'host', 'tenant', 'site')})   # e.g. "disabled": true for a dead board
            else:
                c['boards'][k] = dict(b, evidence={'postings': 0, 'last_posting_utc': 0, 'sources': {'manual'}})
    # tier companies with no board at all
    for t_norm, t in tier_of.items():
        cn = canon[t_norm]
        if cn not in comps:
            comps[cn] = {'name': cn, 'tier': t, 'aliases': set(aliases.get(cn, [])), 'boards': {}, 'n_rel': 0, 'last': 0, 'dc_hits': 0}
    out = []
    now = time.time()
    for c in comps.values():
        nn = scan.norm_company(c['name'])
        rated = c['tier'] is not None
        is_dc = nn in dc or c['dc_hits'] > 0
        recent_rel = c['n_rel'] > 0 and now - c['last'] < 400 * 86400
        boards = []
        for b in c['boards'].values():
            b['evidence']['sources'] = sorted(b['evidence']['sources'])
            if b['ats'] == 'workday':
                # Workday search stems 'internship' to match Intern titles too; bare 'intern' is fuzzy (also hits Internal, International), so it goes second and stops early
                b['queries'] = ['internship', 'intern', 'co-op'] if rated else ['internship']
            b['verified'] = 'live posting URL' if b['evidence']['postings'] else 'manual, unverified'
            boards.append(b)
        # drop stale duplicate Workday sites: keep sites with a posting in the last 400 days, or the newest one
        out.append({'name': c['name'], 'tier': c['tier'], 'aliases': sorted(a for a in c['aliases'] if a != c['name'])[:12],
                    'dc_area': is_dc, 'citizen_heavy': nn in cit, 'relevant_postings': c['n_rel'],
                    'last_posting_utc': c['last'], 'scan': any(not b.get('disabled') for b in boards) and (rated or is_dc or recent_rel), 'boards': boards})
    out.sort(key=lambda c: (-scan.TIER_RANK.get(c['tier'], -1), c['name'].lower()))
    reg = {'generated_utc': time.strftime('%Y-%m-%dT%H:%MZ', time.gmtime()), 'pursuing': tiers.PURSUING, 'companies': out}
    scan.atomic_write(os.path.join(HERE, 'companies.json'), reg)
    cnt = collections.Counter(); tiered = collections.Counter(); scanb = collections.Counter()
    for c in out:
        tiered[c['tier'] or 'unrated'] += 1
        for b in c['boards']:
            cnt[b['ats']] += 1
            if c['scan']: scanb[b['ats']] += 1
    print(json.dumps({'companies': len(out), 'scanned_companies': sum(c['scan'] for c in out),
                      'boards_by_ats': cnt, 'scanned_boards_by_ats': scanb, 'companies_by_tier': tiered,
                      'rated_without_board': [c['name'] for c in out if c['tier'] and not c['boards']]}, indent=1, default=dict))

if __name__ == '__main__':
    main()

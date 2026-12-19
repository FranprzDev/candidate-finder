#!/usr/bin/env python3
"""
candidate_finder.py - find people for a search profile, then check if they are real.

  1. discovery    : public LinkedIn profile pages that show up in search results
                    (site:linkedin.com/in + the profile's terms). No session, no scraping.
  2. verification : for every candidate, independent searches outside LinkedIn:
                    press, company website, public registries (SEC EDGAR), and a
                    red-flag pass (fraud / lawsuit / denuncia).
  3. output       : table + CSV: name, profile, company, country, evidence with links,
                    red flags with links, confidence score and the reason for it.

"no evidence" and "no problems" are different outcomes and are reported as such.
A red flag is only counted when the full name matches; same-name hits that do not
mention the person's company are reported as "possible namesake", not as a flag.

Backends:
  --search-backend ddg | cli | custom      (default ddg = DuckDuckGo HTML, no setup needed;
                                            cli = the local `tools` CLI, this environment only)
  --fetch-backend  urllib | cli            (default urllib)
  --search-cmd 'provider-command {q}'      custom backend, must print JSON [{title,url,snippet}]
"""

import argparse
import csv
import gzip
import html
import json
import re
import shlex
import shutil
import subprocess
import sys
import time
import unicodedata
import urllib.parse
import urllib.request

UA = ('Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 (KHTML, like Gecko) '
      'Chrome/124.0 Safari/537.36')

SOCIAL = ('linkedin.com', 'facebook.com', 'x.com', 'twitter.com', 'instagram.com',
          'youtube.com', 'tiktok.com')
# contact-data brokers: they repeat whatever the profile says, so they are not
# independent evidence and are ignored entirely
BROKERS = ('contactout.com', 'rocketreach.co', 'zoominfo.com', 'signalhire.com',
           'lusha.com', 'apollo.io', 'theorg.com', 'b2db.com', 'lead411.com',
           'datanyze.com', 'hunter.io', 'clearbit.com', 'peopledatalabs.com',
           'spokeo.com', 'whitepages.com', 'beenverified.com')

NEGATIVE = re.compile(
    r'\b(fraude|estafa|estafador|denunciado|denuncia penal|demandado|demanda judicial|'
    r'imputado|condenado|detenido|procesado|lavado de dinero|evasi[oó]n fiscal|'
    r'inhabilitado|quiebra fraudulenta|'
    r'fraud|fraudulent|lawsuit|sued|charged|indicted|convicted|sentenced|'
    r'ponzi|scam|misappropriation|sanctioned|ofac|sec charges|arrested)\b', re.I)

SENIOR = re.compile(r'\b(chief|head of|managing director|partner|chair|president|'
                    r'vice[- ]?president|director|convenor|convener|treasurer|'
                    r'principal|founder)\b', re.I)

GROUPS = {
    'compute': ['data center', 'data centres', 'datacenter', 'digital infrastructure',
                'hyperscale', 'colocation', 'compute', 'gpu', 'neocloud', 'ai infrastructure'],
    'finance': ['securitization', 'securitisation', 'structured finance', 'capital markets',
                'abs', 'spv', 'project finance', 'infrastructure debt', 'private credit',
                'fundraising', 'capital raising', 'debt', 'equity'],
    'energy': ['power transformer', 'transformer', 'transmission', 'hvdc', 'substation',
               'overhead line', 'grid', 'high voltage', 'reactor', 'switchgear'],
    'standards': ['cigre', 'iec', 'ieee', 'working group', 'convenor', 'convener',
                  'study committee'],
    'role': ['head of', 'managing director', 'partner', 'chief', 'director', 'vp',
             'vice president', 'president', 'founder', 'principal'],
}


def native_get(url, timeout=30, data=None, headers=None):
    h = {'User-Agent': UA, 'Accept': 'text/html,application/xhtml+xml',
         'Accept-Language': 'en-US,en;q=0.9,es;q=0.8',
         'Accept-Encoding': 'gzip, deflate'}
    if headers:
        h.update(headers)
    with urllib.request.urlopen(urllib.request.Request(url, data=data, headers=h),
                                timeout=timeout) as r:
        d = r.read()
        if r.headers.get('Content-Encoding') == 'gzip':
            d = gzip.decompress(d)
        return d.decode('utf-8', 'ignore')


def strip_tags(h):
    h = re.sub(r'(?is)<(script|style).*?</\1>', ' ', h)
    h = re.sub(r'(?i)<br\s*/?>', '\n', h)
    h = re.sub(r'(?i)</(p|div|tr|h[1-6]|li|td)>', '\n', h)
    t = html.unescape(re.sub(r'<[^>]+>', ' ', h))
    return re.sub(r'\s+', ' ', t).strip()


class Search:
    def __init__(self, backend, cmd=None, pause=1.0):
        self.backend, self.cmd, self.pause, self.calls = backend, cmd, pause, 0

    def __call__(self, query, limit=10, site=None):
        self.calls += 1
        if self.calls > 1 and self.pause:
            time.sleep(self.pause)
        if self.backend == 'cli':
            return self._cli(query, limit, site)
        if self.backend == 'custom':
            return self._custom(query)
        return self._ddg(query, site)

    def _cli(self, query, limit, site):
        if shutil.which('tools') is None:
            raise RuntimeError(
                'the "cli" search backend needs the local `tools` CLI, which is not installed '
                'here. Drop --search-backend cli to use the default DuckDuckGo backend, or pass '
                '--search-backend custom with your own --search-cmd.')
        cmd = ['tools', 'web_search', '--query', query, '--limit', str(limit), '--json']
        if site:
            cmd += ['--include-domain', site]
        out = subprocess.run(cmd, capture_output=True, text=True, timeout=180)
        if out.returncode != 0:
            raise RuntimeError('search failed: %s' % out.stderr[:200])
        raw = json.loads(out.stdout)
        return [{'title': r.get('title', ''), 'url': r.get('url', ''),
                 'snippet': ' '.join(r.get('highlights') or [])[:1500],
                 'domain': r.get('domain', '')} for r in raw]

    def _custom(self, query):
        out = subprocess.run(self.cmd.replace('{q}', shlex.quote(query)), shell=True,
                             capture_output=True, text=True, timeout=180)
        if out.returncode != 0:
            raise RuntimeError('custom search failed: %s' % out.stderr[:200])
        raw = json.loads(out.stdout)
        return [{'title': r.get('title', ''), 'url': r.get('url', ''),
                 'snippet': r.get('snippet', ''), 'domain': urllib.parse.urlparse(
                     r.get('url', '')).netloc.replace('www.', '')} for r in raw]

    def _ddg(self, query, site):
        q = ('site:%s ' % site if site else '') + query
        data = urllib.parse.urlencode({'q': q, 'b': '', 'kl': 'us-en'}).encode()
        body = native_get('https://html.duckduckgo.com/html/', data=data, headers={
            'Content-Type': 'application/x-www-form-urlencoded',
            'Referer': 'https://duckduckgo.com/'})
        if 'result__a' not in body:
            raise RuntimeError('DuckDuckGo returned a challenge page (datacenter IPs are '
                               'often blocked). Use --search-backend custom with your own '
                               'provider, or run from a normal connection.')
        out = []
        for blk in re.findall(r'(?is)<div class="result results_links.*?</div>\s*</div>', body):
            m = re.search(r'(?is)<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', blk)
            if not m:
                continue
            url = html.unescape(m.group(1))
            if 'uddg=' in url:
                url = urllib.parse.unquote(re.search(r'uddg=([^&]+)', url).group(1))
            sn = re.search(r'(?is)class="result__snippet"[^>]*>(.*?)</a>', blk)
            out.append({'title': html.unescape(re.sub(r'<[^>]+>', '', m.group(2))).strip(),
                        'url': url, 'snippet': strip_tags(sn.group(1)) if sn else '',
                        'domain': urllib.parse.urlparse(url).netloc.replace('www.', '')})
        return out


class Fetcher:
    def __init__(self, backend):
        self.backend = backend

    def __call__(self, url, limit=8000):
        if self.backend == 'cli':
            if shutil.which('tools') is None:
                raise RuntimeError(
                    'the "cli" fetch backend needs the local `tools` CLI, which is not installed '
                    'here. Drop --fetch-backend cli to fetch pages over plain HTTP.')
            out = subprocess.run(['tools', 'web_fetch', '--url', url, '--json'],
                                 capture_output=True, text=True, timeout=180)
            if out.returncode != 0:
                return ''
            try:
                return (json.loads(out.stdout)[0].get('text') or '')[:limit]
            except Exception:
                return ''
        try:
            return strip_tags(native_get(url, timeout=25))[:limit]
        except Exception:
            return ''


def norm(s):
    s = unicodedata.normalize('NFKD', s or '').encode('ascii', 'ignore').decode()
    return re.sub(r'[^a-z0-9 ]', ' ', s.lower()).strip()


def name_tokens(name):
    return [t for t in norm(name).split() if len(t) > 1]


def full_name(name):
    """First + last token, in order, as one normalized phrase."""
    toks = name_tokens(name)
    return ' '.join(toks) if len(toks) >= 2 else ''


def mentions(text, name):
    toks = name_tokens(name)
    if not toks:
        return False
    n = norm(text)
    need = [toks[0], toks[-1]] if len(toks) > 1 else toks
    return all(re.search(r'\b%s' % re.escape(t), n) for t in need)


def groups_in(text):
    t = text.lower()
    return {g: [p for p in ps if p in t] for g, ps in GROUPS.items()}


LOC = re.compile(r'([A-Z][^()\n]{2,60})\(([A-Z]{2})\)')


def parse_linkedin(result):
    title = result['title'].replace('| LinkedIn', '').strip()
    name = title.split(' - ')[0].strip() if ' - ' in title else title
    name = re.sub(r'\s*\(.*?\)\s*$', '', name).strip()
    name = re.sub(r'(?:,\s*(?:CFA|CAIA|FRM|CPA|MBA|MSRE|CRE|PhD|PE|PMP|JD|Esq\.?))+\s*$',
                  '', name).strip()
    name = re.sub(r'[\u00ae\u2122]', '', name)
    name = re.sub(r'\s+,', ',', name)
    name = re.sub(r'\s{2,}', ' ', name).strip(' ,')
    blob = result['snippet']
    lines = [l.strip() for l in blob.split('\n') if l.strip()]
    headline = ''
    for l in lines[1:4]:
        if l and not l.startswith('#') and len(l) > 6:
            headline = l
            break
    loc = country = ''
    m = LOC.search(blob)
    if m:
        loc, country = m.group(1).strip(' ,'), m.group(2)
    company = ''
    if ' at ' in headline:                       # "Role at Company" = current employer
        company = headline.split(' at ')[-1].strip()
    if not company:
        m = re.search(r'###\s*\[([^\]]+)\]', blob)
        if m:
            company = m.group(1).strip()
    if not company:
        m = re.search(r'\bat\s+([A-Z][A-Za-z0-9&.\'\- ]{2,50})', headline)
        company = m.group(1).strip() if m else ''
    company = re.sub(r'\s*[|•].*$', '', company).strip()
    toks = name_tokens(name)
    incomplete = (len(toks) < 2) or (len(toks[-1]) <= 2)
    return {'name': name, 'headline': headline, 'company': company, 'location': loc,
            'country': country, 'url': result['url'], 'profile_text': blob[:1500],
            'name_incomplete': incomplete}


STOP = set('''the and for with from that this your you our are was were will have has
experto experiencia con para una como sobre debe tiene busca perfil senior strong
proven track record years role based infrastructure'''.split())


def profile_keywords(profile):
    words = re.findall(r'[A-Za-z][A-Za-z0-9/+&.\-]{2,}', profile)
    keep, seen = [], set()
    for w in words:
        k = w.lower().strip('.-')
        if k in STOP or k in seen or len(k) < 3:
            continue
        seen.add(k)
        keep.append(w)
    return keep[:12]


ORGISH = re.compile(r'\b(capital|bank|banks|securities|news|global|partners|llc|inc|'
                        r'group|research|markets|market|advisors|advisory|asset|fund|'
                        r'management|investments|financial|consulting|services|ltd|corp|'
                        r'associates|law|rating|ratings|intelligence|insider|media|press|'
                        r'review|journal|times|post|daily|weekly|magazine|report)\b', re.I)


def author_of(result):
    """Name of the person who wrote a LinkedIn post/pulse result, if it looks like one."""
    title = re.sub(r'\s*\|\s*LinkedIn\s*$', '', result['title']).strip()
    cand = ''
    if '|' in title:
        cand = title.rsplit('|', 1)[-1].strip()
    elif ' - ' in title:
        cand = title.rsplit(' - ', 1)[-1].strip()
    cand = re.sub(r'\s*,?\s*(CFA|CAIA|FRM|CPA|MBA|MSRE|CRE|PhD|PE|PMP)\b.*$', '', cand).strip()
    toks = cand.split()
    if not (2 <= len(toks) <= 3):
        return ''
    if not all(re.match(r"^[A-Z][A-Za-z.'\-]+$", t) for t in toks):
        return ''
    if ORGISH.search(cand):
        return ''
    return cand


def resolve_profile(search, name, terms):
    """Find the /in/ profile URL for a name found in a post."""
    try:
        results = search('"%s" %s' % (name, ' '.join(terms[:2])), limit=8, site='linkedin.com')
    except Exception:
        return None
    for r in results:
        if '/in/' not in r['url']:
            continue
        if mentions(r['title'], name):
            return r
    return None


def discover(search, profile, want=8, extra_queries=None):
    extra_queries = extra_queries or []
    g = groups_in(profile)
    primary = [x for k in ('compute', 'finance', 'energy') for x in g.get(k, [])]
    secondary = [x for k in ('finance', 'energy', 'standards', 'role') for x in g.get(k, [])]
    primary = list(dict.fromkeys(primary))
    secondary = list(dict.fromkeys(secondary))
    qs = []
    if primary and secondary:
        qs.append(' '.join(primary[:2] + secondary[:2]))
        qs.append(' '.join(primary[1:3] + secondary[2:4]))
        qs.append(' '.join(primary[:1] + secondary[:3]))
        qs.append(' '.join(primary[:2] + secondary[1:2] + ['head']))
        qs.append(' '.join(primary[:2] + secondary[2:3] + ['director']))
    # standards bodies in the profile are strong search anchors (CIGRE, IEC, IEEE)
    for std in g.get('standards', [])[:3]:
        if std in ('cigre', 'iec', 'ieee'):
            for ph in (primary or secondary)[:2]:
                qs.append('%s %s' % (std.upper(), ph))
    if not qs:
        qs.append(' '.join((primary or secondary or profile_keywords(profile))[:5]))
    qs.extend(extra_queries)

    needed = [k for k in ('compute', 'finance', 'energy') if g.get(k)]
    cands, seen, skipped, ok, errors = [], set(), 0, 0, []
    for q in [x for x in qs if x.strip()]:
        try:
            results = search(q, limit=10, site='linkedin.com')
            ok += 1
        except Exception as e:
            errors.append(str(e))
            print('  ! discovery query failed (%s): %s' % (q, e), file=sys.stderr)
            continue
        for r in results:
            url = r['url']
            if '/in/' in url:
                slug = re.sub(r'[?#].*$', '', url).rstrip('/')
                if slug in seen:
                    continue
                seen.add(slug)
                c = parse_linkedin(r)
                if not c['name'] or len(c['name']) < 4:
                    continue
                cg = groups_in(c['profile_text'] + ' ' + c['headline'])
                if needed and not all(cg.get(k) for k in needed):
                    skipped += 1
                    continue
                c['url'] = slug
                c['matched'] = sorted({p for k in needed for p in cg.get(k, [])})[:5]
                c['found_via'] = 'perfil'
                cands.append(c)
                continue
            # a post by someone in the field: take the author, then look for the profile
            if not re.search(r'linkedin\.com/(posts|pulse|feed)', url):
                continue
            name = author_of(r)
            if not name or norm(name) in seen:
                continue
            slug_prefix = re.sub(r'[^a-z0-9]+', '-', norm(name)).strip('-')
            post_slug = url.split('/posts/')[-1].split('/pulse/')[-1].split('_')[0]
            if post_slug and post_slug == slug_prefix:
                continue   # company page posting, not a person
            seen.add(norm(name))
            terms = list(dict.fromkeys([p for k in needed for p in g.get(k, [])]))
            prof = resolve_profile(search, name, terms or primary or secondary)
            if prof:
                slug = re.sub(r'[?#].*$', '', prof['url']).rstrip('/')
                if slug in seen:
                    continue
                seen.add(slug)
                c = parse_linkedin(prof)
                c['url'] = slug
                c['found_via'] = 'post -> perfil'
            else:
                skipped += 1
                continue   # person named in a post but no public profile found
            c['matched'] = [p for k in needed for p in groups_in(
                c['profile_text'] + ' ' + c['headline']).get(k, [])][:5]
            cands.append(c)
    if not ok and errors:
        raise RuntimeError(errors[-1])
    if skipped:
        print('  (%d profiles discarded: did not match the search terms)' % skipped)
    # rank: domain coverage, standards work, seniority in the headline, named employer
    def fit(c):
        cg = groups_in(c['profile_text'] + ' ' + c['headline'])
        f = sum(1 for k in needed if cg.get(k))
        if cg.get('standards'):
            f += 1
        if SENIOR.search(c.get('headline', '')):
            f += 1
        if c.get('company'):
            f += 0.5
        return f
    cands.sort(key=lambda c: -fit(c))
    return cands[:want]


def sec_edgar_check(fetch, name):
    """Public registry check: does the name appear in SEC filings (free-text search)?"""
    if not full_name(name):
        return None
    q = urllib.parse.quote('"%s"' % name)
    url = ('https://efts.sec.gov/LATEST/search-index?q=%s&forms=424B4,424B5,424H,'
           'S-1,10-K' % q)
    body = fetch(url, limit=4000)
    if not body:
        return None
    m = re.search(r'"total"\s*:\s*\{\s*"value"\s*:\s*(\d+)', body)
    if not m:
        return None
    n = int(m.group(1))
    return {'count': n, 'url': 'https://efts.sec.gov/LATEST/search-index?q=%s' % q}


def verify(search, fetch, cand, profile, max_indep=6):
    name, company = cand['name'], cand['company']
    g = groups_in(profile)
    terms = list(dict.fromkeys([p for k in ('compute', 'finance', 'energy', 'standards')
                                for p in g.get(k, [])]))[:3]
    queries = [
        ('corroboracion', '"%s" %s' % (name, company) if company else
         '"%s" %s' % (name, ' '.join(terms))),
        ('prensa', '"%s" %s' % (name, ' '.join(terms[:2]))),
        ('banderas', '"%s" fraude OR estafa OR denuncia OR demanda OR lawsuit OR fraud' % name),
    ]
    evidence, flags, namesakes, domains = [], [], [], set()
    fn = full_name(name)
    for kind, q in queries:
        try:
            results = search(q, limit=8)
        except Exception as e:
            print('  ! verify query failed (%s): %s' % (q, e), file=sys.stderr)
            continue
        for r in results:
            dom = r['domain'] or urllib.parse.urlparse(r['url']).netloc.replace('www.', '')
            if dom in SOCIAL or any(b in dom for b in BROKERS):
                continue
            blob = r['title'] + ' ' + r['snippet']
            if not mentions(blob, name):
                continue
            entry = {'title': r['title'][:120], 'url': r['url'], 'domain': dom,
                     'snippet': re.sub(r'\s+', ' ', r['snippet'])[:260]}
            if kind == 'banderas':
                if not NEGATIVE.search(blob):
                    continue
                if not fn or fn not in norm(blob):
                    namesakes.append(entry)
                    continue
                same_context = bool(company and company.lower() in blob.lower())
                entry['confirmed'] = same_context
                (flags if same_context else namesakes).append(entry)
                continue
            strong = bool((company and company.lower() in blob.lower()) or SENIOR.search(blob))
            entry['strong'] = strong
            if len(evidence) < max_indep and dom not in domains:
                domains.add(dom)
                evidence.append(entry)

    company_ok, company_note = None, ''
    if company:
        try:
            res = search('%s official site' % company, limit=6)
        except Exception:
            res = []
        site = None
        for r in res:
            dom = r['domain'] or urllib.parse.urlparse(r['url']).netloc.replace('www.', '')
            if dom in SOCIAL or not dom or any(b in dom for b in BROKERS):
                continue
            site = r['url']
            break
        if site:
            page = fetch(site)
            if page:
                company_ok = company.split()[0].lower() in page.lower()
                company_note = '%s responds%s' % (
                    urllib.parse.urlparse(site).netloc,
                    ' and mentions the company' if company_ok else ' but does not mention the company')
            else:
                company_note = '%s did not respond' % urllib.parse.urlparse(site).netloc
        else:
            company_note = 'no company website found'

    registry = sec_edgar_check(fetch, name) if not cand['name_incomplete'] else None

    role_note = ''
    if re.search(r'\b(journalist|reporter|editor|correspondent|columnist|news)\b',
                 cand.get('headline', ''), re.I):
        role_note = 'press: looks like a journalist source, not a candidate'

    cand.update({'role_note': role_note,
                 'evidence': evidence, 'flags': flags, 'namesakes': namesakes,
                 'company_ok': company_ok, 'company_note': company_note,
                 'registry': registry})
    return cand


def confidence(cand):
    ev = cand['evidence']
    strong = [e for e in ev if e.get('strong')]
    weak = [e for e in ev if not e.get('strong')]
    s = 1.5 * min(len(strong), 4) + 0.5 * min(len(weak), 3)
    s += min(len({e['domain'] for e in ev}), 3) * 0.5
    if cand.get('company_ok'):
        s += 1.0
    if cand.get('registry') and cand['registry'].get('count'):
        s += 1.5
    s -= min(len(cand['flags']), 3) * 4.0
    s = round(max(s, -5.0), 1)
    if cand['flags']:
        label = 'FLAGS'
    elif not strong:
        label = 'no evidence' if not weak else 'low'
    elif s >= 6:
        label = 'high'
    elif s >= 3:
        label = 'medium'
    else:
        label = 'low'
    return s, label


def reason(cand):
    ev, flags = cand['evidence'], cand['flags']
    if flags:
        return '%d red flag(s) with full name and company: %s' % (
            len(flags), ', '.join(sorted({f['domain'] for f in flags}))[:60])
    if not ev:
        extra = '; %d same-name mention(s) discarded' % len(cand['namesakes']) \
            if cand['namesakes'] else ''
        return ('LinkedIn only: no independent source mentions this person '
                '(no evidence is not the same as no problems)%s' % extra)
    doms = sorted({e['domain'] for e in ev})
    strong = sum(1 for e in ev if e.get('strong'))
    if not strong:
        return ('name mentions without the company: not attributable, possible namesake'
                ' (%s)' % ', '.join(doms)[:50])
    bits = ['%d independent source(s), %d with company or title: %s'
            % (len(ev), strong, ', '.join(doms)[:60])]
    if cand.get('company_ok'):
        bits.append('company website verified')
    elif cand.get('company_note'):
        bits.append(cand['company_note'])
    if cand.get('registry') and cand['registry'].get('count'):
        bits.append('%d SEC filing(s) with the name' % cand['registry']['count'])
    if cand.get('role_note'):
        bits.append(cand['role_note'])
    return '; '.join(bits)


def print_table(rows, limit):
    print('%-3s %-24s %-28s %-24s %-5s %-16s %s' % (
        '#', 'NAME', 'COMPANY', 'PROFILE', 'CTRY', 'CONFIDENCE', 'SCORE'))
    print('-' * 128)
    for i, r in enumerate(rows[:limit], 1):
        prof = re.sub(r'^https?://(www\.)?linkedin\.com/in/', '', r['url'])
        print('%-3s %-24s %-28s %-24s %-5s %-16s %s' % (
            i, r['name'][:24], (r['company'] or '-')[:28], prof[:24],
            (r['country'] or '-')[:5], '%s (%s)' % (r['label'], r['score']),
            r['reason'][:50]))


def write_csv(rows, path):
    with open(path, 'w', newline='', encoding='utf-8') as f:
        w = csv.writer(f)
        w.writerow(['name', 'linkedin_profile', 'company', 'headline', 'location', 'country',
                    'evidence', 'evidence_links', 'red_flags', 'red_flag_links',
                    'possible_namesakes', 'company_check', 'sec_filings', 'role_note',
                    'score', 'confidence', 'reason'])
        for r in rows:
            w.writerow([
                r['name'], r['url'], r['company'], r['headline'], r['location'], r['country'],
                ' || '.join('%s%s (%s): %s' % ('[fuerte] ' if e.get('strong') else '[débil] ',
                                               e['title'], e['domain'], e['snippet'][:160])
                            for e in r['evidence']),
                ' | '.join(e['url'] for e in r['evidence']),
                ' || '.join('%s (%s): %s' % (f['title'], f['domain'], f['snippet'][:160])
                            for f in r['flags']),
                ' | '.join(f['url'] for f in r['flags']),
                ' || '.join('%s (%s): %s' % (n['title'], n['domain'], n['snippet'][:120])
                            for n in r['namesakes']),
                r.get('company_note', ''),
                (r['registry'] or {}).get('count', ''), r.get('role_note', ''),
                r['score'], r['label'], r['reason'],
            ])


def main():
    ap = argparse.ArgumentParser(description='Candidate finder with outside-LinkedIn checks')
    ap.add_argument('--profile', action='append', default=[])
    ap.add_argument('--profile-file', action='append', default=[])
    ap.add_argument('--search-backend', default='ddg', choices=['ddg', 'cli', 'custom'])
    ap.add_argument('--search-cmd', help='command template for --search-backend custom ({q})')
    ap.add_argument('--fetch-backend', default='urllib', choices=['urllib', 'cli'])
    ap.add_argument('--candidates', type=int, default=6)
    ap.add_argument('--limit', type=int, default=25)
    ap.add_argument('--csv')
    ap.add_argument('--json')
    ap.add_argument('--pause', type=float, default=1.0)
    ap.add_argument('--query', action='append', default=[],
                    help='extra discovery query, repeatable')
    a = ap.parse_args()

    profile = ' '.join(a.profile)
    for p in a.profile_file:
        profile += ' ' + open(p, encoding='utf-8').read()
    if not profile.strip() and a.query:
        # A plain --query is enough to start: it describes the search just as
        # well as --profile does, and it keeps the first run flag-free.
        profile = ' '.join(a.query)
    if not profile.strip():
        ap.error('give --profile, --profile-file or --query')

    search = Search(a.search_backend, a.search_cmd, a.pause)
    fetch = Fetcher(a.fetch_backend)

    g = groups_in(profile)
    print('Profile: %s' % profile[:170])
    print('Terms: %s' % ', '.join(p for k in ('compute', 'finance', 'energy', 'standards')
                                  for p in g.get(k, [])[:3]))
    print('\n[1/2] discovering LinkedIn profiles ...')
    try:
        cands = discover(search, profile, want=a.candidates, extra_queries=a.query)
    except RuntimeError as e:
        print('search backend failed: %s' % e)
        return 2
    print('  %d profiles found' % len(cands))
    if not cands:
        print('no profiles found - check the search backend')
        return 1

    print('\n[2/2] verifying each profile outside LinkedIn ...')
    rows = []
    for c in cands[:a.candidates]:
        try:
            verify(search, fetch, c, profile)
        except Exception as e:
            print('  ! %s: %s' % (c['name'], e), file=sys.stderr)
            c.setdefault('evidence', [])
            c.setdefault('flags', [])
            c.setdefault('namesakes', [])
        c['score'], c['label'] = confidence(c)
        c['reason'] = reason(c)
        rows.append(c)
        print('  %-26s %-14s %s' % (c['name'][:26], c['label'], c['reason'][:72]))

    rows.sort(key=lambda r: -r['score'])
    print('\n[table]')
    print_table(rows, a.limit)
    if a.csv:
        write_csv(rows, a.csv)
        print('\nCSV: %s' % a.csv)
    if a.json:
        json.dump(rows, open(a.json, 'w', encoding='utf-8'), ensure_ascii=False, indent=1)
        print('JSON: %s' % a.json)
    return 0


if __name__ == '__main__':
    sys.exit(main())

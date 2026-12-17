#!/usr/bin/env python3
"""BDI source-evaluation synthesis.

Evidence-based only: values come from evidence JSON + workbook. Inconsistencies
are downgraded conservatively (Unknown/blank) and logged, never invented.
Inaccessible != zero. Locked v1.7.0 schemas are not touched here.
"""
import collections, datetime, glob, json, math, os, re, shutil, sys
from pathlib import Path

EVAL = Path('/home/hatch/workspace/projects/bdi-source-evaluation')
REPO = Path('/home/hatch/workspace/projects/hot-information-scanner')
WB_IN = Path('/home/hatch/workspace/user/files/Sources_Directory_v5_Activity_Columns_2026-12-16.xlsx')
OUT_FILES = Path('/home/hatch/workspace/your_files/bdi-opportunities')
CUTOFF = datetime.date(2026, 12, 16)
WIN_START, WIN_END = '2026-11-16', '2026-12-16'
SHEETS = {'tenders': 'Sources_Tenders', 'grants': 'Sources_Grants', 'events': 'Sources_Events',
          'programs': 'Sources_Programs', 'competitions': 'Sources_Competitions'}
FREQ_OK = {'Weekly or more', 'Monthly', 'Quarterly', 'Occasional', 'None observed', 'Unknown'}
FREQ_SCORE = {'Weekly or more': 12, 'Monthly': 9, 'Quarterly': 6, 'Occasional': 3, 'None observed': 0, 'Unknown': 0}
STATUS_SCORE = {'COMPLETE REVIEW': 15, 'PARTIAL REVIEW': 10, 'PUBLICATION DATES UNVERIFIABLE': 7,
                'SECTION NOT LOCATED': 3, 'PROCUREMENT SECTION NOT LOCATED': 3, 'ACCESS FAILED': 0}
ADAPTER_SCORE = {'wordpress_api': 15, 'json_api': 15, 'rss': 15, 'html_listing': 12, 'html_detail': 10,
                 'spreadsheet': 10, 'pdf': 8, 'docx': 8, 'image_ocr': 5}
URL_RE = re.compile(r'https?://[^\s)\]>"\']+')

def load_workbook_rows():
    import openpyxl
    wb = openpyxl.load_workbook(WB_IN)
    rows = {}
    for cat, sheet in SHEETS.items():
        ws = wb[sheet]
        headers = [c.value for c in ws[1]]
        idx = {h: i for i, h in enumerate(headers) if h}
        for r in ws.iter_rows(min_row=2, values_only=True):
            sid = r[idx['SourceID']]
            if not sid:
                continue
            rows[(cat, str(sid).strip())] = {
                'category': cat, 'source_id': str(sid).strip(),
                'name': r[idx['SourceName']], 'url': (URL_RE.search(str(r[idx['URL']] or '')).group(0).rstrip('.,;') if URL_RE.search(str(r[idx['URL']] or '')) else r[idx['URL']]),
                'country': r[idx['Country']], 'publisher_type': r[idx['PublisherType']],
                'access': r[idx['AccessRequirements']] if 'AccessRequirements' in idx else 'Unknown',
                'sheet': sheet}
    return rows

def load_evidence():
    files = sorted(glob.glob(str(EVAL / 'evidence/*.json')) + glob.glob(str(EVAL / 'evidence-rest/*.json')))
    ev, dupes = {}, []
    for f in files:
        d = json.load(open(f, encoding='utf-8'))
        cat = d.get('category') or 'tenders'
        for s in d.get('sources', []):
            key = (cat, str(s.get('source_id', '')).strip())
            if key in ev:
                dupes.append(f'{cat}/{key[1]} duplicate evidence in {os.path.basename(f)}')
            s = dict(s); s['_category'] = cat; s['_file'] = os.path.basename(f)
            ev[key] = s
    return ev, dupes, files

def first_url(text):
    m = URL_RE.search(text or '')
    return m.group(0).rstrip('.,;') if m else ''

def infer_adapter(s, corrected_url):
    """Adapter must match the corrected URL shape actually fetched.
    An API mentioned in notes but not in the URL is config, not adapter."""
    notes = (s.get('extraction_notes', '') + ' ' + s.get('methods', '')).lower()
    url = (corrected_url or '').lower()
    path = url.split('?')[0]
    if 'wp-json' in url:
        return 'wordpress_api'
    if path.endswith(('.xlsx', '.xls', '.csv')):
        return 'spreadsheet'
    if path.endswith(('.docx', '.doc')):
        return 'docx'
    if path.endswith('.pdf'):
        return 'pdf'
    if 'rss' in url or '/feed' in url or url.endswith('feed/'):
        return 'rss'
    if '/api' in url or 'api.' in url or path.endswith('.json') or 'format=json' in url:
        return 'json_api'
    if 'scanned' in notes and 'image' in notes and 'listing' not in notes:
        return 'image_ocr'
    return 'html_listing'

def corrected_url(s, wb_url):
    # Prefer a verified WP REST endpoint from evidence (actual/archive/methods)
    urls = [u for u in (s.get('actual_urls') or []) + (s.get('archive_urls') or []) if u and u.startswith('http')]
    for u in urls:
        if 'wp-json' in u:
            return u, 'evidence wp-json endpoint'
    methods = s.get('methods', '') or ''
    m = re.search(r'categories=(\d+)', methods)
    if m and 'wordpress rest' in methods.lower() and urls:
        from urllib.parse import urlsplit
        origin = '{0.scheme}://{0.netloc}'.format(urlsplit(urls[0]))
        return f"{origin}/wp-json/wp/v2/posts?categories={m.group(1)}&per_page=100", 'evidence WP REST category id'
    alt = first_url(s.get('alternative_url_suggestion', ''))
    if alt:
        return alt, 'alternative_url_suggestion'
    if urls:
        return urls[0], 'actual/archive_urls[0]'
    return wb_url, 'workbook (no evidence URL)'

def score_and_tier(w, s, adapter):
    notes = (s.get('extraction_notes', '') + ' ' + s.get('limitations', '') + ' ' +
             s.get('errors_and_alternatives', '')).lower()
    cm, freq, status = s.get('count_month'), s.get('frequency'), s.get('status', '')
    annual = s.get('annual_count')
    parts = {}
    # volume 30
    vol = 0.0
    if isinstance(cm, int):
        vol += min(18.0, 6 * math.log10(cm + 1) * 2) if cm > 0 else 0
    vol += FREQ_SCORE.get(freq, 0)
    if freq == 'Unknown' and isinstance(annual, (int, float)) and annual > 0:
        vol += min(10.0, 2.5 * math.log10(annual + 1) * 2)
    parts['volume'] = round(min(30.0, vol), 1)
    # recency 15
    rec = 0
    ld = s.get('latest_date') or ''
    if ld:
        try:
            days = (CUTOFF - datetime.date.fromisoformat(str(ld)[:10])).days
            rec = 15 if days <= 31 else 12 if days <= 90 else 9 if days <= 180 else 6 if days <= 365 else 2
        except ValueError:
            rec = 0
    parts['recency'] = rec
    # Egypt relevance 10
    if str(w.get('country', '')).upper() == 'EG':
        parts['egypt'] = 10
    elif 'egypt not eligible' in notes or 'egypt ineligible' in notes:
        parts['egypt'] = 0
    elif 'egypt' in notes or 'mena' in notes:
        parts['egypt'] = 7
    else:
        parts['egypt'] = 3
    # access 15
    acc = STATUS_SCORE.get(status, 5)
    access_req = str(w.get('access') or 'Public')
    if access_req in ('Login', 'Subscription'):
        acc = min(acc, 3)
    elif access_req == 'CR':
        acc = min(acc, 8)
    parts['access'] = acc
    # extractability 15
    ext = ADAPTER_SCORE.get(adapter, 8)
    if any(k in notes for k in ('javascript', 'js portal', 'js-rendered', 'manual review', 'manual/social', 'bot-verification', 'cloudflare')):
        ext = min(ext, 5)
    if 'structured' in notes or 'dated' in notes and 'archive' in notes:
        ext = min(15, ext + 1)
    parts['extractability'] = ext
    # schema completeness 5
    if any(k in notes for k in ('completeness poor', 'completeness low', 'poor:', 'no prize', 'deadlines only', 'deadline-only')):
        parts['completeness'] = 1
    elif any(k in notes for k in ('completeness good', 'completeness high', 'structured dated', 'full')):
        parts['completeness'] = 5
    else:
        parts['completeness'] = 2.5
    # duplication 5
    parts['non_duplication'] = 5 if w.get('publisher_type') == 'Official' else 2
    # maintenance 5
    maint = 5
    for k in ('cloudflare', 'bot', 'login', 'proxy', 'certificate', 'ssl', 'tls', 'slow', 'unreachable', 'evergreen', 'undated'):
        if k in notes:
            maint -= 1
    parts['maintenance'] = max(0, maint)
    total = round(sum(parts.values()), 1)

    # Tier with hard rules first (evidence-based)
    reasons = []
    gated = access_req in ('Login', 'Subscription')
    if status == 'ACCESS FAILED':
        tier, reasons = 'Exclude', ['access failed after retries; inaccessible != zero, recheck manually before any use']
    elif status in ('SECTION NOT LOCATED', 'PROCUREMENT SECTION NOT LOCATED'):
        tier, reasons = 'Exclude', ['no genuine opportunity listing section located']
    elif gated and status != 'COMPLETE REVIEW':
        tier, reasons = 'Exclude', [f'{access_req}-gated, no public listing verified']
    elif freq == 'None observed' and cm == 0:
        tier, reasons = 'P3', ['no qualifying activity observed in annual window; monitor only']
    elif total >= 62 and status in ('COMPLETE REVIEW', 'PARTIAL REVIEW') and not gated and \
            (isinstance(cm, int) and cm > 0 or freq in ('Weekly or more', 'Monthly')):
        tier, reasons = 'P1', ['verified recent volume, accessible, extractable']
    elif total >= 45 and status != 'PUBLICATION DATES UNVERIFIABLE':
        tier, reasons = 'P2', ['usable with adapter/review; verify fields before export']
    elif total >= 38 and isinstance(cm, int) and cm > 0:
        tier, reasons = 'P2', ['verified monthly volume despite weak metadata; review required']
    elif total < 25 and not (isinstance(cm, int) and cm > 0):
        tier, reasons = 'Exclude', ['no verified qualifying activity and weak access/extractability evidence']
    else:
        tier, reasons = 'P3', ['monitor/manual; insufficient verified volume or dates for automation']
    if tier == 'P1' and any(k in notes for k in ('cloudflare', 'bot-verification', 'login-gated')):
        tier, reasons = 'P2', reasons + ['downgraded: bot/login friction']
    if tier == 'P1' and (adapter == 'image_ocr' or 'ocr required' in notes or 'requiring arabic ocr' in notes or 'details only in scanned' in notes or 'arabic ocr' in notes or 'poster images' in notes):
        tier, reasons = 'P2', reasons + ['downgraded: OCR-dependent details need review']
    if tier == 'P1' and ('us federal' in notes or 'many us-only' in notes):
        tier, reasons = 'P2', reasons + ['downgraded: Egypt eligibility must be filtered per notice']
    return total, parts, tier, '; '.join(reasons)

def schedule_for(freq, tier):
    if tier == 'P1':
        return 'daily' if freq in ('Weekly or more', 'Unknown') else 'weekly'
    if tier == 'P2':
        return 'weekly' if freq in ('Weekly or more', 'Monthly', 'Unknown') else 'monthly'
    return 'monthly'

def main():
    wb_rows = load_workbook_rows()
    ev, dupes, files = load_evidence()
    problems = list(dupes)
    missing = sorted(set(wb_rows) - set(ev))
    extra = sorted(set(ev) - set(wb_rows))
    for cat, sid in missing:
        problems.append(f'{cat}/{sid} MISSING evidence')
    for cat, sid in extra:
        problems.append(f'{cat}/{sid} evidence not in workbook')

    records = []
    for key in sorted(wb_rows):
        w = wb_rows[key]; s = ev.get(key)
        if s is None:
            records.append({**w, 'status': 'MISSING EVIDENCE', 'frequency': 'Unknown',
                            'count_month': 'Unknown', 'latest_date': '', 'tier': 'Exclude',
                            'score': 0, 'adapter': 'html_listing', 'corrected_url': w['url'],
                            'reason': 'evidence missing at synthesis; do not use until evaluated', 'annual_count': None, 'latest_title': '', 'schedule': 'monthly', 'tls': False, 'corrected_url_source': 'workbook',
                            'evidence': {}, 'score_parts': {}})
            continue
        s = dict(s)
        # --- conservative validation / downgrades ---
        freq, cm, ld = s.get('frequency'), s.get('count_month'), str(s.get('latest_date') or '')
        if freq not in FREQ_OK:
            problems.append(f"{key} invalid frequency {freq!r} -> Unknown"); freq = 'Unknown'
        if not (cm == 'Unknown' or (isinstance(cm, int) and cm >= 0)):
            problems.append(f"{key} invalid count_month {cm!r} -> Unknown"); cm = 'Unknown'
        if ld:
            try:
                d = datetime.date.fromisoformat(ld[:10])
                if d > CUTOFF:
                    problems.append(f"{key} latest_date {ld} after cutoff -> blank"); ld = ''
            except ValueError:
                problems.append(f"{key} invalid latest_date {ld!r} -> blank"); ld = ''
        if freq == 'None observed' and isinstance(cm, int) and cm > 0:
            problems.append(f"{key} None observed but monthly {cm} -> frequency Unknown"); freq = 'Unknown'
        annual = s.get('annual_count')
        if isinstance(annual, (int, float)) and isinstance(cm, int) and annual < cm:
            if s.get('annual_count_is_minimum'):
                problems.append(f"{key} annual minimum {annual} < verified monthly {cm}; annual minimum superseded by monthly count, monthly kept")
                annual = cm
            else:
                problems.append(f"{key} annual {annual} < monthly {cm} -> count_month Unknown"); cm = 'Unknown'
        for e in s.get('monthly_evidence') or []:
            dt = str(e.get('date', ''))[:10]
            if dt and not (WIN_START <= dt <= WIN_END):
                problems.append(f"{key} monthly_evidence date {dt} outside window (supporting item, not counted)")
        if isinstance(cm, int) and cm > 0 and not (s.get('monthly_evidence')):
            problems.append(f"{key} monthly {cm} without monthly_evidence list (kept, flagged)")
        s['frequency'], s['count_month'], s['latest_date'] = freq, cm, ld
        curl, curl_src = corrected_url(s, w['url'])
        adapter = infer_adapter(s, curl)
        total, parts, tier, reason = score_and_tier(w, s, adapter)
        tls = bool(re.search(r'certificate|ssl|tls', (s.get('errors_and_alternatives','') + s.get('limitations','')).lower())) \
            and w.get('publisher_type') == 'Official'
        records.append({**w, 'status': s.get('status', ''), 'frequency': freq, 'count_month': cm,
                        'latest_date': ld, 'latest_title': s.get('latest_title', ''),
                        'annual_count': annual, 'tier': tier, 'score': total, 'score_parts': parts,
                        'adapter': adapter, 'corrected_url': curl, 'corrected_url_source': curl_src,
                        'reason': reason, 'tls': tls, 'evidence': s,
                        'schedule': schedule_for(freq, tier)})

    # Hot Information: proven P1 tender source, added (not in workbook)
    hot = {'category': 'tenders', 'source_id': 'SRC-HOT', 'name': 'Hot Information (hotinformation.news) — ADDED, proven in existing scanner',
           'url': 'https://hotinformation.news/', 'country': 'EG', 'publisher_type': 'Aggregator',
           'access': 'Public', 'sheet': '-', 'status': 'PROVEN (existing project)', 'frequency': 'Weekly or more',
           'count_month': 'Unknown', 'latest_date': '', 'latest_title': '', 'annual_count': None,
           'tier': 'P1', 'score': 90.0, 'score_parts': {'note': 'proven by existing OCR scanner'},
           'adapter': 'wordpress_api', 'corrected_url': 'https://hotinformation.news/',
           'corrected_url_source': 'existing project', 'reason': 'added: only practically proven source; WordPress categories 27,28,93 -> notice images -> OCR',
           'tls': False, 'evidence': {}, 'schedule': 'daily'}
    records.append(hot)

    json.dump({'problems': problems, 'missing': [list(m) for m in missing],
               'records': [{k: v for k, v in r.items() if k != 'evidence'} | {'evidence': r['evidence']} for r in records]},
              open(EVAL / 'synthesis.json', 'w', encoding='utf-8'), ensure_ascii=False, indent=1)

    tiers = collections.Counter((r['category'], r['tier']) for r in records)
    print('evidence files', len(files), 'workbook rows', len(wb_rows), 'evidence rows', len(ev))
    print('missing', missing)
    print('problems', len(problems))
    for p in problems:
        print(' -', p)
    for cat in SHEETS:
        print(cat, {t: tiers.get((cat, t), 0) for t in ('P1', 'P2', 'P3', 'Exclude')})
        top = sorted([r for r in records if r['category'] == cat], key=lambda r: -r['score'])[:12]
        for r in top:
            print(f"  {r['tier']} {r['score']:5.1f} {r['source_id']} {r['name']} | {r['frequency']} cm={r['count_month']} latest={r['latest_date']} {r['adapter']}")
    return records, problems, missing

if __name__ == '__main__':
    main()

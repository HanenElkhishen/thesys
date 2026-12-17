#!/usr/bin/env python3
"""Generate workbook copy, sources.json registry, TXT report, README tables
from synthesis.json (produced by synthesize.py)."""
import collections, json, shutil
from pathlib import Path

EVAL = Path('/home/hatch/workspace/projects/bdi-source-evaluation')
REPO = Path('/home/hatch/workspace/projects/hot-information-scanner')
WB_IN = Path('/home/hatch/workspace/user/files/Sources_Directory_v5_Activity_Columns_2026-12-16.xlsx')
OUT = Path('/home/hatch/workspace/your_files/bdi-opportunities')
SHEETS = {'tenders': 'Sources_Tenders', 'grants': 'Sources_Grants', 'events': 'Sources_Events',
          'programs': 'Sources_Programs', 'competitions': 'Sources_Competitions'}
LASTCOL = {'tenders': 'Last Tender Publish Date', 'grants': 'Last Grant Publish Date',
           'events': 'Last Event Publish Date', 'programs': 'Last Program Publish Date',
           'competitions': 'Last Competition Publish Date'}
ACCESS_OK = ('Public', 'Login', 'CR', 'Subscription', 'Unknown')

def main():
    data = json.load(open(EVAL / 'synthesis.json', encoding='utf-8'))
    records, problems = data['records'], data['problems']
    by_key = {(r['category'], r['source_id']): r for r in records}
    OUT.mkdir(parents=True, exist_ok=True)

    # ---------- workbook ----------
    import openpyxl
    from openpyxl.styles import Font, PatternFill
    wb = openpyxl.load_workbook(WB_IN)
    for cat, sheet in SHEETS.items():
        ws = wb[sheet]
        headers = [c.value for c in ws[1]]
        idx = {h: i + 1 for i, h in enumerate(headers) if h}
        audit_col = max(idx.values()) + 1
        ws.cell(row=1, column=audit_col, value='Original URL (audit)')
        ws.cell(row=1, column=audit_col + 1, value='URL corrected?')
        for row in range(2, ws.max_row + 1):
            sid = ws.cell(row=row, column=idx['SourceID']).value
            if not sid:
                continue
            r = by_key.get((cat, str(sid).strip()))
            if not r:
                continue
            orig = ws.cell(row=row, column=idx['URL']).value
            ws.cell(row=row, column=audit_col, value=orig)
            corrected = r['corrected_url'] and r['corrected_url'] != orig
            ws.cell(row=row, column=audit_col + 1, value='Yes' if corrected else 'No')
            if corrected:
                ws.cell(row=row, column=idx['URL'], value=r['corrected_url'])
            ws.cell(row=row, column=idx['Frequency'], value=r['frequency'])
            ws.cell(row=row, column=idx[LASTCOL[cat]], value=r['latest_date'] or None)
            ws.cell(row=row, column=idx['Count/Month'], value=r['count_month'])
    if 'Selection' in wb.sheetnames:
        del wb['Selection']
    ws = wb.create_sheet('Selection')
    cols = ['Category', 'SourceID', 'SourceName', 'Tier', 'Score', 'Adapter', 'Schedule', 'Status',
            'Frequency', 'Count/Month', 'Last Publish Date', 'Corrected URL', 'Original URL',
            'Country', 'PublisherType', 'Access', 'Reason']
    ws.append(cols)
    for c in ws[1]:
        c.font = Font(bold=True); c.fill = PatternFill('solid', fgColor='D9E2F3')
    for r in sorted(records, key=lambda x: (x['category'], {'P1':0,'P2':1,'P3':2,'Exclude':3}[x['tier']], -x['score'])):
        ws.append([r['category'], r['source_id'], r['name'], r['tier'], r['score'], r['adapter'],
                   r.get('schedule', ''), r['status'], r['frequency'], r['count_month'],
                   r['latest_date'], r['corrected_url'], r['url'], r['country'],
                   r['publisher_type'], r['access'], r['reason']])
    ws.freeze_panes = 'A2'; ws.auto_filter.ref = ws.dimensions
    for col, w in zip('ABCDEFGHIJKLMNOPQ', [13,11,42,9,8,15,10,26,15,12,14,50,50,9,13,11,60]):
        ws.column_dimensions[col].width = w
    wb_path = EVAL / 'Sources_Directory_Evaluated_2026-12-17.xlsx'
    wb.save(wb_path)
    shutil.copy(wb_path, OUT / wb_path.name)

    # ---------- registry ----------
    entries = []
    for r in records:
        if r['tier'] == 'Exclude':
            continue
        access = r['access'] if r['access'] in ACCESS_OK else 'Unknown'
        config = {}
        notes = (r['evidence'].get('extraction_notes') or '')
        if 'ocr' in notes.lower():
            config['ocr_detail'] = True
        if r['country'] != 'EG':
            config['egypt_filter_at_import'] = True
        if 'api' in notes.lower() and r['adapter'] == 'html_listing':
            config['api_available_needs_endpoint_config'] = True
        # Verified per-source adapter config (live-checked 2026-12-17)
        if r['source_id'] == 'SRC-119':
            config.update({'items_path': 'procnotices',
                           'field_map': {'title': 'bid_description', 'published_at': 'noticedate',
                                         'reference': 'id', 'notice_type': 'notice_type'}})
        if r['source_id'] == 'SRC-HOT':
            config.update({'wordpress_categories': [27, 28, 93], 'ocr_detail': True})
        entries.append({
            'id': r['source_id'], 'name': r['name'], 'category': r['category'],
            'url': r['corrected_url'], 'adapter': r['adapter'], 'access': access,
            'publisher_type': r['publisher_type'] if r['publisher_type'] in ('Official', 'Aggregator') else 'Official',
            'priority': {'P1': 1, 'P2': 2, 'P3': 3}[r['tier']],
            'schedule': r.get('schedule', 'monthly'), 'enabled': r['tier'] in ('P1', 'P2'),
            'tls_warning_verified': bool(r.get('tls')), 'config': config,
            'notes': f"tier={r['tier']} score={r['score']} freq={r['frequency']} count_month={r['count_month']} "
                     f"latest={r['latest_date'] or 'unknown'} status={r['status']}; {r['reason']}"})
    entries.sort(key=lambda e: (e['category'], e['priority'], e['id']))
    (REPO / 'sources.json').write_text(json.dumps({'sources': entries}, ensure_ascii=False, indent=1), encoding='utf-8')

    # ---------- report ----------
    tiers = collections.Counter((r['category'], r['tier']) for r in records)
    lines = ['BDI OPPORTUNITIES — SOURCE EVALUATION & SELECTION REPORT',
             'Generated 2026-12-17. Windows: Frequency 2025-12-17..2026-12-16; '
             'Count/Month exact 2026-11-16..2026-12-16; latest publish date <=2026-12-16.',
             'Evidence-based only: Unknown rather than guessed; inaccessible != zero; '
             'publication date never substituted by deadline/event/program dates.',
             '', 'VALIDATION PROBLEMS / CONSERVATIVE RESOLUTIONS:']
    lines += [f' - {p}' for p in problems] or [' - none']
    lines += ['', 'TIER COUNTS (P1 use now / P2 adapter+review / P3 monitor-manual / Exclude):']
    for cat in SHEETS:
        lines.append(f" {cat}: " + ' '.join(f"{t}={tiers.get((cat,t),0)}" for t in ('P1','P2','P3','Exclude')))
    lines += ['', 'SCORING (0-100, reproducible in synthesize.py): volume30 recency15 egypt10 '
              'access15 extractability15 completeness5 non-duplication5 maintenance5; '
              'hard rules: access-failed/section-not-located/gated => Exclude; '
              'None observed+0 => P3 monitor; OCR/bot/US-eligibility caps at P2.']
    for cat in SHEETS:
        lines += ['', f'===== {cat.upper()} — STRONGEST FIRST =====']
        for r in sorted([x for x in records if x['category'] == cat],
                        key=lambda x: ({'P1':0,'P2':1,'P3':2,'Exclude':3}[x['tier']], -x['score'])):
            e = r['evidence']
            lines.append(f"[{r['tier']} {r['score']}] {r['source_id']} {r['name']} ({r['country']}/{r['publisher_type']}/{r['access']})")
            lines.append(f"  status={r['status']} frequency={r['frequency']} count_month={r['count_month']} "
                         f"annual={r['annual_count']} latest={r['latest_date'] or 'unknown'} adapter={r['adapter']} schedule={r.get('schedule','')}")
            lines.append(f"  url={r['corrected_url']} (original={r['url']})")
            lines.append(f"  reason={r['reason']}")
            if e.get('latest_title'):
                lines.append(f"  latest_title={e['latest_title']}")
            if e.get('extraction_notes'):
                lines.append(f"  extraction_notes={e['extraction_notes']}")
            if e.get('limitations'):
                lines.append(f"  limitations={e['limitations']}")
    report = OUT / 'BDI_Source_Evaluation_Report_2026-12-17.txt'
    report.write_text('\n'.join(lines) + '\n', encoding='utf-8')
    shutil.copy(report, EVAL / report.name)
    print('workbook', wb_path)
    print('registry entries', len(entries), collections.Counter(e['priority'] for e in entries))
    print('report', report, 'lines', len(lines))

if __name__ == '__main__':
    main()

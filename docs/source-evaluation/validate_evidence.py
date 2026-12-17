import json, glob, collections, re, sys
files=sorted(glob.glob('/home/hatch/workspace/projects/bdi-source-evaluation/evidence/*.json')+glob.glob('/home/hatch/workspace/projects/bdi-source-evaluation/evidence-rest/*.json'))
rows=[]; problems=[]
freq_ok={'Weekly or more','Monthly','Quarterly','Occasional','None observed','Unknown'}
for f in files:
    d=json.load(open(f)); cat=d.get('category') or 'tenders'
    for s in d.get('sources',[]):
        s=dict(s); s['_category']=cat; s['_file']=f; rows.append(s)
        sid=s.get('source_id')
        if s.get('frequency') not in freq_ok: problems.append((sid,cat,'bad frequency',s.get('frequency')))
        cm=s.get('count_month')
        if not (cm=='Unknown' or (isinstance(cm,int) and cm>=0)): problems.append((sid,cat,'bad count_month',cm))
        ld=s.get('latest_date') or ''
        if ld and not re.fullmatch(r'202\d-\d\d-\d\d',str(ld)): problems.append((sid,cat,'bad latest_date',ld))
        if ld and str(ld)>'2026-12-16': problems.append((sid,cat,'latest after cutoff',ld))
        if s.get('frequency')=='None observed' and isinstance(cm,int) and cm>0: problems.append((sid,cat,'none observed but monthly>0',cm))
        ev=s.get('monthly_evidence') or []
        if isinstance(cm,int) and cm>0 and len(ev)<min(cm,1): problems.append((sid,cat,'monthly>0 no evidence',cm))
        if isinstance(cm,int) and len(ev)>cm and cm>0: problems.append((sid,cat,'evidence more than count',f'{len(ev)}>{cm}'))
        for e in ev:
            dt=str(e.get('date',''))
            if dt and not ('2026-11-16'<=dt<='2026-12-16'): problems.append((sid,cat,'evidence date outside window',dt))
print('rows',len(rows),'bycat',dict(collections.Counter(r['_category'] for r in rows)))
print('status',dict(collections.Counter(r.get('status') for r in rows)))
print('frequency by cat')
for cat in sorted(set(r['_category'] for r in rows)):
    print(cat,dict(collections.Counter(r.get('frequency') for r in rows if r['_category']==cat)),
          'monthly known',sum(1 for r in rows if r['_category']==cat and isinstance(r.get('count_month'),int)),
          'monthly sum known',sum(r['count_month'] for r in rows if r['_category']==cat and isinstance(r.get('count_month'),int)))
print('problems',len(problems))
for p in problems[:60]: print(p)
json.dump(rows,open('/home/hatch/workspace/projects/bdi-source-evaluation/all_evidence.json','w'),ensure_ascii=False,indent=1)

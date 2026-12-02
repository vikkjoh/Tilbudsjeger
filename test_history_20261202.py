import json, sqlite3, sys, tempfile, re
from pathlib import Path
from decimal import Decimal
from collections import Counter
from test_quality_rules_20261202 import quality
from test_categories_20261202 import build
from test_merge_20261202 import name,size

def identity(r):
    d=r['details']; s=size(d.get('package'))
    if r['section'] not in ('FAKTISKE TILBUD','PRISHISTORIKK') or r['review_required'] or r['source']!='vision' or not s or r['price_basis']!='package' or not r['price_ore'] or not d.get('brand'): return None
    # Unknown conditions are not assumed equivalent to ordinary prices.
    if d.get('conditions') or r['member_only']: return None
    return json.dumps([r['store'],name(r['name']),name(d['brand']),s,'package','ordinary'],ensure_ascii=False)

def record(db,key,period,p):
    db.execute('INSERT OR IGNORE INTO observations VALUES (?,?,?)',(key,period,p))

def compare(db,key,period,p):
    vals=[x[0] for x in db.execute('SELECT price FROM observations WHERE identity=? AND period<?',(key,period))]
    if not vals:return None
    avg=Decimal(sum(vals))/len(vals)
    return float(((avg-p)*100/avg).quantize(Decimal('.01')))

def main():
    rows=quality(build(json.loads(Path(sys.argv[1]).read_text())))['rows']; groups={}
    for r in rows:
        k=identity(r)
        if k:groups.setdefault(k,[]).append(r)
    eligible={k:g[0]['price_ore'] for k,g in groups.items() if len({r['price_ore'] for r in g})==1}
    with tempfile.TemporaryDirectory() as tmp:
        db=sqlite3.connect(Path(tmp)/'history_test.sqlite3');db.execute('CREATE TABLE observations(identity TEXT,period TEXT,price INTEGER CHECK(price>0),PRIMARY KEY(identity,period))')
        for k,p in eligible.items():record(db,k,'2026-W49',p);record(db,k,'2026-W49',p)
        assert db.execute('SELECT count(*) FROM observations').fetchone()[0]==len(eligible)
        assert all(compare(db,k,'2026-W49',p) is None for k,p in eligible.items())
        # Synthetic next week: exact 20% reduction on a separate test identity.
        record(db,'synthetic','2026-W49',10000);assert compare(db,'synthetic','2026-W50',8000)==20
        assert compare(db,'other','2026-W50',8000) is None
        db.commit();db.close()
    report=dict(input=len(rows),eligible_rows=sum(map(len,groups.values())),unique_observations=len(eligible),conflicting_groups=len(groups)-len(eligible),excluded=len(rows)-sum(map(len,groups.values())),synthetic_discount_test='PASS',duplicate_period_test='PASS',same_period_excluded='PASS',old_database='not inspected or modified')
    print(json.dumps(report,ensure_ascii=False));Path('history_test_report_20261202.json').write_text(json.dumps(report,indent=2))
if __name__=='__main__':main()

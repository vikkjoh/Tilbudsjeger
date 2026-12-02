import sqlite3, json
from pathlib import Path
from urllib.parse import quote
p=Path('offers.sqlite3').resolve()
report={'exists':p.is_file(),'tables':[]}
if p.is_file():
    with sqlite3.connect(p.as_uri()+'?mode=ro',uri=True) as db:
        db.execute('PRAGMA query_only=ON')
        def ident(s): return '"'+s.replace('"','""')+'"'
        report['integrity']=db.execute('PRAGMA quick_check').fetchall()
        for (name,) in db.execute("SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"):
            t=ident(name)
            cols=db.execute(f'PRAGMA table_info({t})').fetchall()
            entry={'name':name,'columns':cols,'rows':db.execute(f'SELECT count(*) FROM {t}').fetchone()[0],'ranges':{},'distinct':{}}
            for _,c,*_ in cols:
                q=ident(c); low=c.lower()
                if any(x in low for x in ('date','time','seen','created','valid','run_from','run_till')):
                    entry['ranges'][c]=db.execute(f'SELECT min({q}),max({q}) FROM {t}').fetchone()
                if any(x in low for x in ('product','name','heading','key','brand','size','unit','store','dealer','price','package')):
                    entry['distinct'][c]=db.execute(f'SELECT count(distinct {q}),count({q}) FROM {t}').fetchone()
            report['tables'].append(entry)
else:
    report['note']='Database not present in checkout; inspect existing workflow persistence before migration.'
Path('legacy_history_report_20261202.json').write_text(json.dumps(report,ensure_ascii=False,indent=2,default=str))
print(json.dumps(report,ensure_ascii=False,indent=2,default=str))

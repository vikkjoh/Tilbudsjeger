import json, re, unicodedata, sys
from decimal import Decimal
from pathlib import Path

def price(v):
    if v is None or isinstance(v,bool): return None
    s=str(v).strip().replace(',', '.')
    s=re.sub(r'(?<=\d)([⁰¹²³⁴⁵⁶⁷⁸⁹]{2})$',lambda m:'.'+unicodedata.normalize('NFKC',m[1]),s)
    if not re.fullmatch(r'\d+(?:\.\d{1,2})?',s): return None
    return int(Decimal(s)*100)

def size(v):
    m=re.fullmatch(r'\s*(\d+(?:[,.]\d+)?)\s*(kg|g|ml|cl|dl|l)\.?\s*',str(v).lower())
    if not m:return None
    n=Decimal(m[1].replace(',','.')); u=m[2]
    return (str(n*{'kg':1000,'g':1,'ml':1,'cl':10,'dl':100,'l':1000}[u]).split('.')[0] if n*{'kg':1000,'g':1,'ml':1,'cl':10,'dl':100,'l':1000}[u] % 1 == 0 else str(n), 'g' if u in ('kg','g') else 'ml')

def name(v):return ' '.join(unicodedata.normalize('NFKC',str(v)).casefold().split())

def api_size(a):
    q=a.get('quantity') or {}; s=q.get('size') or {}; p=q.get('pieces') or {}; u=(q.get('unit') or {}).get('symbol')
    if s.get('from') is None or s.get('from')!=s.get('to') or p.get('from')!=1 or p.get('to')!=1:return None
    return size(f"{s['from']} {u}")

def run(data):
    output=[]
    for c in data['catalogs']:
        rows=[]; api=c['api_offers']; used=set(); review=[]
        for p in c['pages']:
            for v in p['unique_candidates']:
                vp=price(v.get('price')); vs=size(v.get('package')); vb=price(v.get('before_price'))
                matches=[]
                if v.get('type')=='product' and not v.get('uncertain') and vp is not None and vs and v.get('price_basis')=='package':
                    for i,a in enumerate(api):
                        pr=a.get('pricing') or {}; ab=price(pr.get('pre_price'))
                        if str(a.get('catalog_page'))==str(p['page']) and name(a['heading'])==name(v['name']) and api_size(a)==vs and price(pr.get('price'))==vp and pr.get('currency')=='NOK' and (ab is None or vb is None or ab==vb) and not re.search(r'\b(medlem|pant|for|app|bonus)\b',a.get('description',''),re.I) and not v.get('conditions'):
                            matches.append(i)
                rows.append({'page':p['page'],'vision':v,'price_ore':vp,'before_price_ore':vb,'size':vs,'candidates':matches})
        counts={i:sum(i in r['candidates'] for r in rows) for i in range(len(api))}
        for r in rows:
            m=r.pop('candidates'); r['api']=None
            if len(m)==1 and counts[m[0]]==1:
                r['api']=api[m[0]];used.add(m[0])
            elif m:review.append({'page':r['page'],'name':r['vision']['name'],'reason':'ambiguous match'})
        # Nonmatches remain visible; same-page/same-price candidates are review only.
        for i,a in enumerate(api):
            if i in used:continue
            ap=price((a.get('pricing') or {}).get('price'))
            candidates=[r['vision']['name'] for r in rows if r['api'] is None and r['vision'].get('type')=='product' and ap is not None and r['price_ore']==ap and str(r['page'])==str(a.get('catalog_page'))]
            if candidates:review.append({'api':a['heading'],'page':a.get('catalog_page'),'possible':candidates})
        output.append({'store':c['store'],'catalog':c['catalog'],'rows':rows,'api_unmatched':[a for i,a in enumerate(api) if i not in used],'review':review,'unclear':[{'page':p['page'],'items':p['raw'].get('unclear',[])} for p in c['pages'] if p['raw'].get('unclear')]})
    return output

if __name__=='__main__':
    assert price('43⁹⁰')==4390 and price('2 for 30') is None and price('19,90')==1990
    assert size('3 dl')==size('300 ml') and size('250 g')!=size('500 g') and size('2 x 250 g') is None
    data=json.loads(Path(sys.argv[1]).read_text()); result=run(data)
    for c in result:
        print(c['store'], 'vision',len(c['rows']),'merged',sum(r['api'] is not None for r in c['rows']),'api_unmatched',len(c['api_unmatched']),'review',len(c['review']))
    Path('merge_report_20261202.json').write_text(json.dumps(result,ensure_ascii=False,indent=2))

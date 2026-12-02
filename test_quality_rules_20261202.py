"""Offline quality rules; preserves provenance and ambiguous duplicates."""
import json,re,sys,unicodedata
from pathlib import Path
from collections import Counter
from decimal import Decimal
from test_categories_20261202 import build, ORDER, SECTIONS
from test_merge_20261202 import price,size,name

def quality(rows):
    out=[]; seen={}; duplicates=[]
    for r in rows:
        d=r['details']; n=r['name']; ev=str(d.get('evidence') or ''); conditions=str(d.get('conditions') or ''); combined=' '.join([n,ev,conditions,str(d.get('discount') or '')]); basis=d.get('price_basis') or 'unknown'
        if re.search(r'marsipan',n,re.I): r['category']='Snacks og godteri'
        elif re.search(r'b[ée]arnaise',n,re.I): r['category']='Middag og tørrvarer'
        elif re.search(r'stekepanner|gryter/kjeler',n,re.I): r['category']='Husholdning og rengjøring'
        r['member_only']=bool(re.search(r'medlemsrabatt|ikke.medlem|coop.medlem|medlemsapp|medlemspris',combined,re.I))
        r['price_basis']=basis
        r['review_required']=bool(d.get('uncertain') or r['source']=='api_unverified' or (basis=='unknown' and r['section']!='KAMPANJER'))
        if r['section']=='KAMPANJER':
            if re.search(r'bonus',n+' '+str(d.get('discount') or ''),re.I):
                r['section']='MEDLEMSFORDELER';r['discount_pct']=None
            elif not d.get('uncertain'):
                # Require explicit single price, not a range or alternative prices.
                e=re.sub(r'(?<=\d)([⁰¹²³⁴⁵⁶⁷⁸⁹]{2})',lambda m:','+unicodedata.normalize('NFKC',m[1]),ev)
                m=re.search(r'\b([2-9])\s+for\s+(\d+(?:[,.]\d{2})?)(?![\d,.])',e,re.I)
                s=re.search(r'\b1\s*(?:stk|pk)\s+(\d+[,.]\d{2})(?![\d,.]|\s*[-–/])',e,re.I)
                if m and s:
                    q=int(m[1]); total=price(m[2]); single=price(s[1]); normal=q*single
                    if 0<total<normal:
                        r['discount_pct']=float((Decimal(normal-total)*100/Decimal(normal)).quantize(Decimal('.01')));r['multibuy']={'quantity':q,'total_ore':total,'single_ore':single}
                if re.search(r'inntil|opptil|billigste',combined,re.I) and not r.get('multibuy'):r['discount_pct']=None
        # Only exact equivalent records on same page, including conditions and evidence.
        key=json.dumps([r['store'],r['page'],r['source'],r['section'],name(n),name(d.get('brand')),size(d.get('package')) or name(d.get('package')),basis,r['price_ore'],r['before_price_ore'],d.get('discount'),d.get('conditions'),ev,d.get('uncertain'),(r.get('matched_api') or {}).get('id')],ensure_ascii=False,sort_keys=True)
        if key in seen:
            duplicates.append(r);continue
        seen[key]=r;out.append(r)
    # Flag possible duplicates, never delete on name/price alone.
    groups={}
    for r in out:
        if r['price_ore'] is not None:
            k=(r['store'],name(r['name']),r['price_ore']);groups.setdefault(k,[]).append(r)
    review=[g for g in groups.values() if len(g)>1]
    sections=SECTIONS+['MEDLEMSFORDELER']
    out.sort(key=lambda r:(sections.index(r['section']),ORDER.index(r['category']),r['discount_pct'] is None,-(r['discount_pct'] or 0),r['name'].casefold()))
    assert len(out)+len(duplicates)==len(rows)
    return dict(rows=out,exact_duplicates=duplicates,possible_duplicates=review)

if __name__=='__main__':
    rows=build(json.loads(Path(sys.argv[1]).read_text())); result=quality(rows)
    print('INPUT',len(rows),'OUTPUT',len(result['rows']),'EXACT DUPLICATES',len(result['exact_duplicates']),'REVIEW GROUPS',len(result['possible_duplicates']))
    print(Counter(r['section'] for r in result['rows']))
    for r in result['rows']:
        if r.get('multibuy'):print('MULTIBUY',r['name'],r['discount_pct'],r['multibuy'])
    Path('quality_rules_report_20261202.json').write_text(json.dumps(result,ensure_ascii=False,indent=2),encoding='utf-8')

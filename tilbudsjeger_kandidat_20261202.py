import os, json, hashlib, io, base64, re
from pathlib import Path
from datetime import datetime, timezone
import requests
from PIL import Image

API='https://api.etilbudsavis.dk/v2'
CAT='https://squid-api.tjek.com/v2/catalogs'
MODEL='gpt-6.2-sol'
CACHE=Path('.vision-candidate-cache')
OUT=Path('candidate_report.json')
REGION='Les regionmerkingen nederst på denne norske Extra-kundeavissiden. Returner JSON med region, evidence og uncertain (boolean). Ikke gjett.'
PROMPT='''Les hele kundeavissiden. Returner kun JSON med offers (liste) og unclear (liste). Hver oppføring: name, brand, package, type (product eller campaign), price, before_price, price_basis (package/kg/l/stk/unknown), unit_price, discount, conditions, evidence, uncertain (boolean). Behold synlige priser og vilkår ordrett. Bruk null for ukjent. Skill varianter med ulik størrelse, skill kilopris fra pakkepris, behold avrent vekt, pant, medlemskrav og flerpakning. Gruppekampanjer uten enkeltpris skal ikke gi oppdiktede produktpriser. Ikke beregn rabatt.'''
report={'mode':'dry-run','region_assumption':'ØST, butikkdekning ikke bekreftet','catalogs':[],'usage':{},'hits':0,'calls':0,'errors':[]}

def get(url, **kw):
    r=requests.get(url,timeout=60,**kw); r.raise_for_status(); return r

def offers(dealer):
    result=[]; seen=set()
    for offset in range(0,5000,100):
        batch=get(API+'/offers',params={'dealer_id':dealer,'limit':100,'offset':offset}).json()
        if not isinstance(batch,list): raise ValueError('Unexpected offers payload')
        sig=json.dumps(batch,sort_keys=True)
        if sig in seen: raise ValueError('Repeated pagination')
        seen.add(sig); result.extend(batch)
        if len(batch)<100: return result
    raise ValueError('Pagination cap')

def image(page):
    im=Image.open(io.BytesIO(get(page.get('zoom') or page.get('view')).content)).convert('RGB')
    im.thumbnail((2400,2400)); buf=io.BytesIO(); im.save(buf,format='JPEG',quality=94); return buf.getvalue()

def valid(data,kind):
    if not isinstance(data,dict): return False
    if kind=='region': return isinstance(data.get('uncertain'),bool) and isinstance(data.get('region'),str) and bool(data.get('evidence')) and not data['uncertain']
    return isinstance(data.get('offers'),list) and isinstance(data.get('unclear'),list) and all(isinstance(x,dict) and isinstance(x.get('name'),str) and x.get('type') in ('product','campaign') and isinstance(x.get('uncertain'),bool) for x in data['offers'])

def analyze(data,prompt,kind):
    key=hashlib.sha256(data+json.dumps([MODEL,prompt,kind,'v1']).encode()).hexdigest()
    CACHE.mkdir(exist_ok=True); path=CACHE/(key+'.json')
    if path.exists():
        try:
            result=json.loads(path.read_text());
            if valid(result,kind): report['hits']+=1; return result
        except (ValueError,OSError): pass
    if report['calls']>=70: raise ValueError('AI call cap reached')
    report['calls']+=1
    r=requests.post('https://api.openai.com/v1/responses',headers={'Authorization':'Bearer '+os.environ['OPENAI_API_KEY']},json={'model':MODEL,'input':[{'role':'user','content':[{'type':'input_text','text':prompt},{'type':'input_image','image_url':'data:image/jpeg;base64,'+base64.b64encode(data).decode(),'detail':'high'}]}],'max_output_tokens':1500 if kind=='region' else 6000},timeout=240)
    r.raise_for_status(); result=r.json()
    for k,v in result.get('usage',{}).items():
        if isinstance(v,int): report['usage'][k]=report['usage'].get(k,0)+v
    if result.get('status')!='completed': raise ValueError('Incomplete response')
    raw=''.join(c.get('text','') for o in result.get('output',[]) for c in o.get('content',[]) if c.get('type')=='output_text').strip()
    parsed=json.loads(re.sub(r'^```(?:json)?\s*|\s*```$','',raw))
    if not valid(parsed,kind): raise ValueError('Invalid or uncertain '+kind+' response')
    tmp=path.with_suffix('.tmp'); tmp.write_text(json.dumps(parsed,ensure_ascii=False)); tmp.replace(path); return parsed

def save(): OUT.write_text(json.dumps(report,ensure_ascii=False,indent=2))

def main():
    now=datetime.now(timezone.utc); selected=[]
    for store,dealer in [('Extra','80742m'),('REMA 1000','faa0Ym')]:
        rows=offers(dealer); ids=sorted({o['catalog_id'] for o in rows if o.get('catalog_id')})
        if not ids or len(ids)>10: raise ValueError('Unexpected catalog count')
        matches=[]
        for cid in ids:
            meta=get(f'{CAT}/{cid}').json()
            if not datetime.fromisoformat(meta['run_from'])<=now<=datetime.fromisoformat(meta['run_till']): continue
            pages=get(f'{CAT}/{cid}/pages').json()
            if isinstance(pages,dict): pages=pages.get('pages') or pages.get('items')
            if not pages or len(pages)!=meta['page_count'] or len(pages)>40: raise ValueError('Page count mismatch')
            if store=='Extra':
                region=analyze(image(pages[-1]),REGION,'region'); print(cid,region,flush=True)
                if region['region'].strip().upper()!='ØST': continue
            elif meta.get('all_stores') is not True: continue
            matches.append((store,cid,pages,[o for o in rows if o.get('catalog_id')==cid]))
        if len(matches)!=1: raise ValueError(f'{store}: expected one matching catalog, got {len(matches)}')
        selected.extend(matches)
    if sum(len(x[2]) for x in selected)>64: raise ValueError('Page cap exceeded')
    for store,cid,pages,rows in selected:
        entry={'store':store,'catalog':cid,'api_offers':rows,'pages':[],'exact_duplicates':[]}; report['catalogs'].append(entry); seen=set()
        for n,page in enumerate(pages,1):
            result=analyze(image(page),PROMPT,'offers'); unique=[]
            for item in result['offers']:
                # Only identical records are flagged; no fuzzy merge or deletion of source data.
                key=json.dumps(item,sort_keys=True,ensure_ascii=False)
                if key in seen: entry['exact_duplicates'].append({'page':n,'offer':item})
                else: seen.add(key); unique.append(item)
            entry['pages'].append({'page':n,'raw':result,'unique_candidates':unique}); save(); print(store,n,'hits',report['hits'],'calls',report['calls'],flush=True)

if __name__=='__main__':
    try: main()
    except Exception as e: report['errors'].append(str(e)); raise
    finally:
        save(); print(json.dumps({k:report[k] for k in ('hits','calls','usage','errors')},ensure_ascii=False),flush=True)

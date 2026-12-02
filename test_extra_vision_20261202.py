import os, json, base64, io, re
from collections import Counter
import requests
from PIL import Image

MODEL = os.getenv('VISION_MODEL', 'gpt-6.2-sol')
S = requests.Session()
S.headers['User-Agent'] = 'Tilbudsjeger-vision-test/1.0'

def get(url, **kwargs):
    r = S.get(url, timeout=60, **kwargs); r.raise_for_status(); return r

def main():
    key = os.environ['OPENAI_API_KEY']
    offers = []
    seen = set()
    for offset in range(0, 5000, 100):
        batch = get('https://api.etilbudsavis.dk/v2/offers', params={'dealer_id':'80742m','limit':100,'offset':offset}).json()
        if not isinstance(batch,list): raise RuntimeError('Unexpected offers payload')
        fingerprint = json.dumps(batch, sort_keys=True)
        if fingerprint in seen: raise RuntimeError('Pagination repeats')
        seen.add(fingerprint); offers.extend(batch)
        if len(batch)<100: break
    else: raise RuntimeError('Pagination limit reached')
    counts = Counter(o['catalog_id'] for o in offers if o.get('catalog_id'))
    print('Catalogs:', counts, flush=True)
    catalog = os.getenv('CATALOG_ID') or counts.most_common(1)[0][0]
    pages = get(f'https://squid-api.tjek.com/v2/catalogs/{catalog}/pages').json()
    if isinstance(pages,dict): pages = pages.get('pages') or pages.get('items')
    if not isinstance(pages,list) or not pages: raise RuntimeError('No pages')
    if len(pages)>40: raise RuntimeError('Safety limit: more than 40 pages')
    report={'catalog':catalog,'model':MODEL,'page_count':len(pages),'pages':[],'usage':{},'errors':[]}
    prompt = '''Les hele denne norske kundeavissiden visuelt. Finn alle annonserte produkter og gruppekampanjer, også prosentkampanjer uten enkeltpris. Ikke gjett. Behold ordrett pris, førpris, enhetspris, pakningsstørrelse, rabatt, medlemsvilkår og bevistekst når synlig. Bruk null for ukjent. Ikke beregn rabatter. Returner kun JSON: {"offers":[{"name":"...","type":"product eller campaign","price":null,"before_price":null,"unit_price":null,"package":null,"discount":null,"conditions":null,"evidence":"...","location":"...","uncertain":false}],"unclear":[]}'''
    for n,page in enumerate(pages,1):
        try:
            url = page.get('zoom') or page.get('view') or page.get('thumb')
            im = Image.open(io.BytesIO(get(url).content)).convert('RGB')
            im.thumbnail((2400,2400)); buf=io.BytesIO(); im.save(buf,format='JPEG',quality=94)
            data='data:image/jpeg;base64,'+base64.b64encode(buf.getvalue()).decode()
            r=requests.post('https://api.openai.com/v1/responses',headers={'Authorization':'Bearer '+key},json={'model':MODEL,'input':[{'role':'user','content':[{'type':'input_text','text':prompt},{'type':'input_image','image_url':data,'detail':'high'}]}],'max_output_tokens':6000},timeout=240)
            if not r.ok: raise RuntimeError(f'OpenAI HTTP {r.status_code}: {r.text[:500]}')
            result=r.json()
            for k,v in result.get('usage',{}).items():
                if isinstance(v,int): report['usage'][k]=report['usage'].get(k,0)+v
            if result.get('status')!='completed': raise RuntimeError('Incomplete response')
            raw=''.join(c.get('text','') for o in result.get('output',[]) for c in o.get('content',[]) if c.get('type')=='output_text')
            raw=re.sub(r'^```(?:json)?\s*|\s*```$','',raw.strip())
            parsed=json.loads(raw)
            if not isinstance(parsed.get('offers'),list): raise RuntimeError('Invalid offers list')
            api=[{k:o.get(k) for k in ('heading','description','price','pre_price','catalog_page')} for o in offers if o.get('catalog_id')==catalog and str(o.get('catalog_page'))==str(n)]
            entry={'page':n,'vision':parsed,'api':api}
            report['pages'].append(entry)
            print(json.dumps(entry,ensure_ascii=False),flush=True)
        except Exception as e:
            report['errors'].append({'page':n,'error':str(e)}); print('ERROR',n,str(e),flush=True)
            if 'OpenAI HTTP' in str(e): break
        finally:
            with open('extra_vision_report_20261202.json','w') as f: json.dump(report,f,ensure_ascii=False,indent=2)
    print('SUMMARY',json.dumps({'pages_total':len(pages),'pages_completed':len(report['pages']),'usage':report['usage'],'errors':report['errors']},ensure_ascii=False),flush=True)
    if report['errors']: raise SystemExit(1)

if __name__=='__main__': main()

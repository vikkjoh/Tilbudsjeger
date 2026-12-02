import os, json, base64, io
from datetime import datetime, timezone
import requests
from PIL import Image

API='https://api.etilbudsavis.dk/v2'
CAT='https://squid-api.tjek.com/v2/catalogs'
MODEL='gpt-6.2-sol'
def get(url, **kw):
    r=requests.get(url,timeout=60,**kw); r.raise_for_status(); return r

def main():
    ids=set(); seen=set()
    for offset in range(0,5000,100):
        batch=get(API+'/offers',params={'dealer_id':'80742m','limit':100,'offset':offset}).json()
        if not isinstance(batch,list): raise ValueError('Unexpected offers')
        fingerprint=json.dumps(batch,sort_keys=True)
        if fingerprint in seen: raise ValueError('Repeated pagination')
        seen.add(fingerprint)
        ids.update(o['catalog_id'] for o in batch if o.get('catalog_id'))
        if len(batch)<100: break
    else: raise ValueError('Pagination cap')
    if not ids or len(ids)>10: raise ValueError('Unexpected catalog count; no AI calls')
    report={'results':[],'errors':[],'usage':{}}
    now=datetime.now(timezone.utc)
    os.makedirs('extra_region_report',exist_ok=True)
    for cid in sorted(ids):
        try:
            meta=get(f'{CAT}/{cid}').json()
            if not datetime.fromisoformat(meta['run_from'])<=now<=datetime.fromisoformat(meta['run_till']): continue
            pages=get(f'{CAT}/{cid}/pages').json()
            if isinstance(pages,dict): pages=pages.get('pages') or pages.get('items')
            if not pages or len(pages)!=meta['page_count']: raise ValueError('Page count mismatch')
            p=pages[-1]; im=Image.open(io.BytesIO(get(p.get('zoom') or p.get('view')).content)).convert('RGB')
            im.thumbnail((2400,2400)); buf=io.BytesIO(); im.save(buf,format='JPEG',quality=95)
            image=buf.getvalue(); open(f'extra_region_report/{cid}.jpg','wb').write(image)
            prompt='Les kun geografisk regionmerking på denne siste siden av en norsk Extra-kundeavis. Se særlig langs kantene og nederst. Gjengi regionnavnet ordrett, ikke gjett ut fra produkter eller stedsnavn i annonser. Returner JSON med region (null hvis ukjent), evidence (ordrett synlig tekst), location (plassering på siden), uncertain (boolean). Ikke avgjør om regionen dekker Oslo.'
            r=requests.post('https://api.openai.com/v1/responses',headers={'Authorization':'Bearer '+os.environ['OPENAI_API_KEY']},json={'model':MODEL,'input':[{'role':'user','content':[{'type':'input_text','text':prompt},{'type':'input_image','image_url':'data:image/jpeg;base64,'+base64.b64encode(image).decode(),'detail':'high'}]}],'max_output_tokens':1500},timeout=240)
            r.raise_for_status(); result=r.json()
            for k,v in result.get('usage',{}).items():
                if isinstance(v,int): report['usage'][k]=report['usage'].get(k,0)+v
            if result.get('status')!='completed': raise ValueError('Incomplete response')
            raw=''.join(c.get('text','') for o in result.get('output',[]) for c in o.get('content',[]) if c.get('type')=='output_text').strip()
            if raw.startswith('```'): raw=raw.split('\n',1)[1].rsplit('```',1)[0]
            parsed=json.loads(raw)
            entry={'catalog':cid,'page':len(pages),'region_reading':parsed}; report['results'].append(entry); print(json.dumps(entry,ensure_ascii=False),flush=True)
        except Exception as e:
            report['errors'].append({'catalog':cid,'error':str(e)}); print('ERROR',cid,str(e),flush=True)
        finally:
            with open('extra_region_report/report.json','w') as f: json.dump(report,f,ensure_ascii=False,indent=2)
    print(json.dumps(report,ensure_ascii=False)); print('No automatic geographic selection made.')
    if report['errors'] or not report['results']: raise SystemExit(1)
if __name__=='__main__': main()

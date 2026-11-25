#!/usr/bin/env python3
"""Token-free, read-only comparison of Extra's six active weekly catalogues.
Fetches catalogue pages metadata and offer records; never downloads images/PDFs.
No OpenAI, database, email, or production-script usage.
"""
import argparse, hashlib, json, time
from urllib.parse import urlsplit, urlunsplit
from collections import defaultdict
from datetime import datetime, timezone
import requests

BASE = 'https://api.etilbudsavis.dk/v2'
DEALER_ID = '80742m'
EXPECTED_IDS = ['5wNnOfE9','TtcI_sy5','SrdiGgOU','byR1nMHk','wtLDqxZy','hlun_s7A']
HEADERS = {'User-Agent': 'Tilbudsjeger-readonly-catalog-compare/1.0', 'Accept': 'application/json'}

def get_json(session, url, params=None):
    r = session.get(url, params=params, headers=HEADERS, timeout=40)
    r.raise_for_status()
    return r.json()

def scrub_and_signature(obj):
    """Hash page metadata while ignoring volatile query strings on media URLs."""
    media = []
    media_keys = {'url', 'src', 'image', 'zoom', 'view', 'thumbnail', 'preview'}

    def clean(x, path=''):
        if isinstance(x, dict):
            out = {}
            for k, v in sorted(x.items()):
                p = f'{path}.{k}' if path else k
                is_media = k.lower() in media_keys or 'image' in k.lower()
                if is_media and isinstance(v, str):
                    parts = urlsplit(v)
                    normalized = urlunsplit((parts.scheme, parts.netloc, parts.path, '', '')) if parts.scheme else v
                    media.append({'field': p, 'value': normalized})
                    out[k] = normalized
                else:
                    out[k] = clean(v, p)
            return out
        if isinstance(x, list):
            return [clean(v, f'{path}[{i}]') for i, v in enumerate(x)]
        return x

    normalized_obj = clean(obj)
    canonical = json.dumps(normalized_obj, sort_keys=True, ensure_ascii=False, separators=(',', ':'))
    return hashlib.sha256(canonical.encode()).hexdigest(), media

def main():
    ap=argparse.ArgumentParser()
    ap.add_argument('--pause', type=float, default=0.5)
    ap.add_argument('--output', default='extra_catalog_comparison.json')
    args=ap.parse_args()
    s=requests.Session()
    report={'created_at':datetime.now(timezone.utc).isoformat(),'purpose':'Compare six concurrent Extra catalogue variants without AI/tokens or media downloads',
      'safety':{'openai_called':False,'tokens_used':False,'images_downloaded':False,'pdfs_downloaded':False,'database_modified':False,'email_sent':False,'production_script_imported':False},'dealer_id':DEALER_ID,'catalogues':[]}
    catalogues=get_json(s, f'{BASE}/catalogs', {'dealer_id':DEALER_ID})
    if isinstance(catalogues,dict): catalogues=catalogues.get('items', catalogues.get('results', []))
    selected=[c for c in catalogues if c.get('id') in EXPECTED_IDS]
    report['catalogue_list_count']=len(catalogues)
    report['selected_count']=len(selected)
    for c in selected:
        cid=c['id']
        item={'catalog_id':cid,'label':c.get('label'),'page_count':c.get('page_count'),'offer_count_metadata':c.get('offer_count')}
        try:
            pages=get_json(s, f'{BASE}/catalogs/{cid}/pages')
            if isinstance(pages,dict): pages=pages.get('items', pages.get('pages', []))
            page_rows=[]
            for i,p in enumerate(pages):
                sig,media=scrub_and_signature(p)
                page_no=p.get('page') or p.get('number') or p.get('page_number') or (i+1)
                page_rows.append({'page':page_no,'signature':sig,'media_references':media,'field_names':sorted(p.keys()) if isinstance(p,dict) else []})
            item['pages_http_status']=200
            item['pages_returned']=len(pages)
            item['pages']=page_rows
        except Exception as e:
            item['pages_error']=str(e)
        time.sleep(args.pause)
        report['catalogues'].append(item)
    # Fetch all offer pages, then group offers by catalogue.
    grouped=defaultdict(list); seen=set(); offset=0; batches=[]
    while offset < 1000:
        try: data=get_json(s, f'{BASE}/offers', {'dealer_id':DEALER_ID,'limit':100,'offset':offset})
        except Exception as e:
            report['offers_error']=str(e); break
        offers=data if isinstance(data,list) else data.get('items', data.get('offers', []))
        new=0
        for o in offers:
            oid=o.get('id')
            key=oid or hashlib.sha256(json.dumps(o,sort_keys=True,ensure_ascii=False).encode()).hexdigest()
            if key in seen: continue
            seen.add(key); new+=1
            cid=o.get('catalog_id') or o.get('catalog',{}).get('id') if isinstance(o.get('catalog'),dict) else o.get('catalog_id')
            if cid: grouped[cid].append({k:o.get(k) for k in ('id','heading','description','price','pre_price','catalog_page','run_from','run_till')})
        batches.append({'offset':offset,'returned':len(offers),'new_unique':new})
        if len(offers)<100 or new==0: break
        offset+=100; time.sleep(args.pause)
    report['offer_api_batches']=batches
    report['unique_offer_count']=len(seen)
    for c in report['catalogues']:
        c['api_offer_count']=len(grouped.get(c['catalog_id'],[]))
        c['api_offers']=grouped.get(c['catalog_id'],[])
    # Compare corresponding page signatures across catalogues.
    page_index={}
    for c in report['catalogues']:
        for p in c.get('pages',[]):
            page_index.setdefault(str(p['page']),{})[c['catalog_id']]=p['signature']
    comparisons=[]
    for page, sigs in sorted(page_index.items(), key=lambda x: int(x[0]) if x[0].isdigit() else 9999):
        comparisons.append({'page':page,'catalogues_with_page':len(sigs),'identical_across_all_selected':len(set(sigs.values()))==1 and len(sigs)==len(report['catalogues']),'distinct_signatures':len(set(sigs.values())),'signatures_by_catalogue':sigs})
    report['page_comparison']=comparisons
    report['summary']={'catalogues_compared':len(report['catalogues']),'pages_compared':len(comparisons),'pages_identical_across_all':sum(x['identical_across_all_selected'] for x in comparisons),'pages_with_differences':sum(not x['identical_across_all_selected'] for x in comparisons)}
    with open(args.output,'w',encoding='utf-8') as f: json.dump(report,f,ensure_ascii=False,indent=2)
    print(json.dumps(report['summary'],ensure_ascii=False,indent=2))
    print(f"Saved {args.output}; OpenAI/tokens/images/DB/email: not used.")
if __name__=='__main__': main()

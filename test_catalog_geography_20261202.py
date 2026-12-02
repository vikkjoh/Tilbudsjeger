#!/usr/bin/env python3
"""Read-only discovery of catalog geography; no AI, mail or database."""
import json
from collections import defaultdict
from pathlib import Path
from urllib.parse import quote
import requests

API = 'https://api.etilbudsavis.dk/v2'
SQUID = 'https://squid-api.tjek.com/v2'
STORES = {'Extra': '80742m', 'REMA 1000': 'faa0Ym'}
OUT = Path('catalog_geography_20261202')
S = requests.Session()
S.headers.update({'User-Agent': 'Tilbudsjeger-geography-test/1.0', 'Accept': 'application/json'})

def get(url, params=None):
    r = S.get(url, params=params, timeout=30)
    r.raise_for_status()
    return r.json()

def items(data, key):
    if isinstance(data, list): return data
    if isinstance(data, dict):
        for k in (key, 'items', 'results', 'data'):
            if isinstance(data.get(k), list): return data[k]
    raise ValueError('Unexpected response structure')

def probe(url, params=None):
    try: return {'ok': True, 'data': get(url, params)}
    except Exception as e: return {'ok': False, 'error': str(e)}

def main():
    OUT.mkdir(exist_ok=True)
    report = {}
    for store, dealer in STORES.items():
        groups = defaultdict(list)
        seen = set()
        complete = False
        for offset in range(0, 5000, 100):
            batch = items(get(API+'/offers', {'dealer_id': dealer, 'limit':100,'offset':offset}), 'offers')
            fingerprint = json.dumps(batch, sort_keys=True)
            if fingerprint in seen:
                print(store, 'Repeated page; pagination not verified'); break
            seen.add(fingerprint)
            for o in batch:
                if o.get('catalog_id'): groups[str(o['catalog_id'])].append(o)
            if len(batch)<100: complete=True; break
        print(store, 'catalog IDs from offers:', list(groups), 'pagination complete:', complete)
        # These additional endpoints are exploratory, not established contracts.
        probes = {}
        for base in (API, SQUID):
            for endpoint in ('catalogs','stores'):
                key = base+'/'+endpoint
                probes[key] = probe(key, {'dealer_id':dealer,'limit':100})
                print('PROBE', key, 'ok:', probes[key]['ok'])
        catalogs = {}
        for cid in groups:
            url = SQUID+'/catalogs/'+quote(cid,safe='')
            metadata = probe(url)
            pages = probe(url+'/pages')
            catalogs[cid] = {'offer_count':len(groups[cid]), 'metadata':metadata, 'pages':pages,
                'offer_example':groups[cid][0]}
            print('CATALOG', store, cid, 'offers:',len(groups[cid]))
            print('METADATA', json.dumps(metadata,ensure_ascii=False))
            if pages['ok']:
                pp=items(pages['data'],'pages')
                print('PAGES',len(pp))
                for label,p in [('first',pp[0]),('last',pp[-1])] if pp else []:
                    for field in ('zoom','view'):
                        u=p.get(field)
                        if not isinstance(u,str): continue
                        try:
                            r=S.get(u,headers={'Accept':'image/*'},timeout=30); r.raise_for_status()
                            if not r.headers.get('Content-Type','').startswith('image/'): continue
                            (OUT/f'{dealer}_{quote(cid,safe="")}_{label}.img').write_bytes(r.content)
                            break
                        except requests.RequestException as e: print('Image unavailable',type(e).__name__)
        report[store]={'pagination_complete':complete,'catalogs':catalogs,'exploratory_probes':probes}
        (OUT/'report.json').write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print('No geographic selection made: verify store/catalog relationship and validity first.')

if __name__=='__main__': main()

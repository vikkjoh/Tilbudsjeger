"""Compare public offers only. Data by Open Food Facts contributors, ODbL 1.0."""
import concurrent.futures, json, re, sys, unicodedata, urllib.parse, urllib.request
from pathlib import Path

def norm(value):
    return ' '.join(unicodedata.normalize('NFC',value or '').lower().split())

def pack(s):
    return norm(s).replace(' ','').replace('gram','g').replace(',','.')

def name(s,b):
    return norm(s).removeprefix(norm(b)+' ').removesuffix(' '+norm(b))

def eligible(o):
    return (o.get('store') in ('REMA 1000','KIWI') and o.get('basis') in ('piece','package')
            and not o.get('bundleLabel') and not o.get('variant')
            and re.fullmatch(r'[\w &.-]{2,45}',o.get('brand') or '')
            and re.fullmatch(r'\d+(?:\.\d+)?(?:g|kg|ml|cl|l)',pack(o.get('package')))
            and not re.search(r'[/+&]|\b(?:og|eller|utvalgte?|diverse|flere|alle|varianter)\b',norm(o.get('name')))
            and name(o.get('name'),o['brand']))

def match(o,rows):
    if not eligible(o):
        return None
    hits={}
    for r in rows:
        if norm(r.get('brands'))!=norm(o['brand']) or pack(o['package'])!=pack(r.get('quantity')):
            continue
        if 'en:norway' not in (r.get('countries_tags') or []):
            continue
        names={name(t['text'],o['brand']) for t in r.get('product_name') or [] if t['lang'] in ('main','nb','no','nn') and t.get('text')}
        if names!={name(o['name'],o['brand'])} or not re.fullmatch(r'\d{13}',r.get('code') or ''):
            continue
        images={i['key']:i for i in r.get('images') or []}
        front=images.get('front_nb') or images.get('front_no')
        hits[r['code']]=None
        if not front or not front.get('rev'):continue
        uploader=images.get(str(front.get('imgid')),{}).get('uploader')
        if not uploader or len(uploader)>80:continue
        hits[r['code']]=dict(offer=o['id'],code=r['code'],front=front['key'],rev=int(front['rev']),author=uploader)
    return next(iter(hits.values())) if len(hits)==1 else None

def query(brand,offers):
    values=set()
    for o in offers:
        q=pack(o['package'])
        for v in (q,q.replace('.',',')):
            values.update([v,re.sub(r'(?<=\d)(?=[a-z])',' ',v)])
            if re.fullmatch(r'\d+g',v):values.add(v[:-1]+' gram')
    def clause(field,items):
        return '('+' OR '.join('"'+field+'"=\''+s+'\'' for s in sorted(items))+')'
    where=clause('brands',{brand,brand.title()})+' AND '+clause('quantity',values)
    url='https://datasets-server.huggingface.co/filter?'+urllib.parse.urlencode(dict(dataset='openfoodfacts/product-database',config='default',split='food',where=where,offset=0,length=100))
    req=urllib.request.Request(url,headers={'User-Agent':'Handleboka/1.0 (https://github.com/vikkjoh/Tilbudsjeger)'})
    with urllib.request.urlopen(req,timeout=50) as r:
        data=json.loads(r.read(12000000))
    if data.get('partial') or len(data['rows'])!=data['num_rows_total']:raise ValueError('incomplete result')
    return [x['row'] for x in data['rows']]

def batch(item):
    brand,offers=item
    try:
        rows=query(brand,offers)
        return len(offers),[p for o in offers if (p:=match(o,rows))]
    except Exception as err:
        print('Skipped',brand,type(err).__name__)
        return 0,[]

if __name__=='__main__':
    feed=json.loads(Path(sys.argv[1]).read_text())
    if feed['edition'].get('isPreview'):raise ValueError('Preview')
    groups={}
    for o in feed['offers']:
        if eligible(o):groups.setdefault(o['brand'],[]).append(o)
    with concurrent.futures.ThreadPoolExecutor(3) as pool:
        out=list(pool.map(batch,list(groups.items())[:36]))
    results=[p for _,ps in out for p in ps]
    print('Eligible:',sum(map(len,groups.values())),'checked:',sum(n for n,_ in out),'exact:',len(results))
    if groups and not any(n for n,_ in out):raise ValueError('No complete searches')
    Path(sys.argv[2]).write_text(json.dumps(dict(source='Open Food Facts contributors, https://world.openfoodfacts.org',license='https://opendatacommons.org/licenses/odbl/1-0/',images='https://creativecommons.org/licenses/by-sa/3.0/',rows=results),indent=2)+'\n')

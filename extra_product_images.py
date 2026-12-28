"""Publish only byte ranges, not images. No AI, no API key, no receipt data."""
import hashlib
import json
import re
import sys
import unicodedata
from collections import Counter
from pathlib import Path
from urllib.request import urlopen
import fitz

HOST = 'https://kundeavis.coop.no/aviser/extra/ost/ost-'
FIELDS = ('name','brand','variant','package','basis')

def norm(v):
    return ' '.join(unicodedata.normalize('NFC', v or '').lower().split())

def words(v):
    return ' '.join(re.findall(r'\w+', norm(v)))

def title(o):
    name, brand = words(o['name']), words(o.get('brand'))
    return name if name.startswith(brand+' ') else brand+' '+name

def single(o):
    if not o.get('brand') or not o.get('priceOre') or not words(o.get('name')):
        return False
    if o.get('basis') not in ('package','piece','kg','l'):
        return False
    if o['basis']=='package' and not o.get('package'):
        return False
    return not re.search(r'[/+&]|\b(?:eller|og|utvalgte?|diverse|alle|flere|varianter|sorter)\b|\d\s*[-–]\s*\d',
                         ' '.join(norm(o.get(k)) for k in FIELDS))

def page_matches(page, offers):
    labels=[]
    warnings=[]
    for b in page.get_text('dict',flags=0)['blocks']:
        for line in b.get('lines',[]):
            spans=line['spans']
            if not spans:
                continue
            text=words(''.join(s['text'] for s in spans))
            if re.search(r'\b(?:uten (?:tilsatt )?sukker|sukkerfri|laktosefri|glutenfri|krydret|usaltet|vellagret|lettsaltet)\b', text):
                warnings.append((text,fitz.Rect(line['bbox'])))
            if not spans or 'Medium'  not in spans[0]['font'] or not 12<=spans[0]['size']<=26:
                continue
            t=words(''.join(s['text'] for s in spans))
            if t and t[0].isalpha():
                labels.append((t,fitz.Rect(line['bbox'])))
    images=[]
    for im in page.get_image_info(xrefs=True):
        box=fitz.Rect(im['bbox'])
        if im['xref'] and min(box.width,box.height)>50:
            images.append((im['xref'],box))
    seen=Counter(title(o) for o in offers)
    for o in offers:
        target=title(o)
        positions=[r for t,r in labels if t==target]
        if not single(o) or len(positions)!=1 or seen[target]!=1:
            continue
        r=positions[0]
        if o.get('variant') and words(o['variant']) not in target:
            continue
        x=(r.x0+r.x1)/2
        if any(abs(x-(a.x0+a.x1)/2)<90 and r.y0<=a.y0<=r.y1+22 and t!=target for t,a in warnings):
            continue
        candidates=[(i,b) for i,b in images if -4<=r.y0-b.y1<=110 and b.x0-26<=x<=b.x1+26]
        if len(candidates)!=1:
            continue
        i,b=candidates[0]
        if abs(x-(b.x0+b.x1)/2)>max(46,b.width*.44):
            continue
        if any(other!=b and (other & b).get_area()>.1*min(b.get_area(),other.get_area()) for _,other in images):
            continue
        if any(t!=target and b.x0<(a.x0+a.x1)/2<b.x1 and -4<=a.y0-b.y1<=110 for t,a in labels):
            continue
        yield i,o

def extract(feed, pdf, url):
    rows=[]
    with fitz.open(stream=pdf,filetype='pdf') as doc:
        for p in doc:
            n=p.number+1
            offers=[o for o in feed['offers'] if o.get('store')=='Extra' and o.get('sourcePage')==n and o.get('sourceUrl')==url+'#page='+str(n)]
            if not offers:
                continue
            meta={v[0]:v for v in p.get_images()}
            for i,o in page_matches(p,offers):
                m=meta.get(i)
                if not m or m[8]!='DCTDecode' or m[5] not in ('ICCBased','DeviceRGB') or min(m[2:4])<95 or max(m[2:4])>2000:
                    continue
                jpg=doc.xref_stream_raw(i)
                if not (2000<=len(jpg)<=180000 and jpg.startswith(b'\xff\xd8\xff') and jpg.endswith(b'\xff\xd9')):
                    continue
                start=pdf.find(jpg)
                if start>=0:
                    rows.append(dict(offer=o['id'],page=n,start=start,size=len(jpg),sha=hashlib.sha256(jpg).hexdigest()))
    counts=Counter(r['sha'] for r in rows)
    return [r for r in rows if counts[r['sha']]==1][:100]

def main():
    feed=json.loads(Path(sys.argv[1]).read_text())
    urls={o['sourceUrl'].split('#')[0] for o in feed['offers'] if o['store']=='Extra'}
    if len(urls)!=1 or feed['edition'].get('isPreview'):
        raise ValueError('Expected one Extra edition')
    url=urls.pop()
    if not re.fullmatch(re.escape(HOST)+r'(?:0?[1-9]|[1-4]\d|5[0-3])\.pdf',url):
        raise ValueError('Unexpected edition URL')
    with urlopen(url,timeout=45) as response:
        if response.geturl()!=url:
            raise ValueError('Unexpected redirect')
        pdf=response.read(32000001)
    if len(pdf)>32000000 or not pdf.startswith(b'%PDF'):
        raise ValueError('Invalid PDF')
    rows=extract(feed,pdf,url)
    print(len(rows),'separate product photographs')
    Path(sys.argv[2]).write_text(json.dumps(dict(version=1,url=url,rows=rows),indent=2)+'\n')

if __name__=='__main__':
    main()

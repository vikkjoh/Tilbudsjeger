"""Public offer -> Kassalapp EAN -> Open Food Facts review queue."""
import json
import os
import re
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from pathlib import Path

from off_candidates import eligible, name, norm, pack

UA = 'Handleboka/1.0 (https://github.com/vikkjoh/Tilbudsjeger)'
SIZE = re.compile(r'(?<!\S)(\d+(?:[.,]\d+)?\s*(?:gram|kg|g|ml|cl|l))\b')


class NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args):
        return None


def get(url, headers):
    req = urllib.request.Request(url, headers={'User-Agent': UA, **headers})
    with urllib.request.build_opener(NoRedirect).open(req, timeout=10) as response:
        return json.loads(response.read(4_000_000))


def valid(code):
    return bool(isinstance(code, str) and re.fullmatch('[0-9]{13}', code)
                and code != '0'*13 and sum(int(d)*(1+2*(i%2)) for i,d in enumerate(code))%10 == 0)


def same(o, title, brand, quantity):
    title = norm(title)
    sizes = SIZE.findall(title)
    if quantity:
        sizes.append(quantity)
    if not sizes or any(pack(s) != pack(o['package']) for s in sizes):
        return False
    title = norm(SIZE.sub(' ', title))
    b = o['brand']
    base = name(title, b)
    return (norm(brand) == norm(b) or base != title) and base == name(o['name'], b)


def identify(o, data):
    rows = data['data']
    meta = data.get('meta') or {}
    if (not eligible(o) or data.get('links', {}).get('next')
            or meta.get('last_page', 1) > 1 or meta.get('total', len(rows)) != len(rows)
            or (len(rows) >= 100 and 'total' not in meta)):
        return None
    codes = set()
    for row in rows:
        if row.get('is_medicine'):
            continue
        qty = ''
        if row.get('weight') and row.get('weight_unit'):
            qty = str(row['weight']) + row['weight_unit']
        if same(o, row.get('name'), row.get('brand'), qty):
            if not valid(row.get('ean')):
                return None
            codes.add(row['ean'])
    return next(iter(codes)) if len(codes) == 1 else None


def photo(o, code, product):
    if product.get('code') != code or not same(o, product.get('product_name'),
                                              product.get('brands'), product.get('quantity')):
        return None
    images = product.get('images') or {}
    for key in ('front_nb', 'front_no'):
        front = images.get(key) or {}
        author = images.get(str(front.get('imgid')), {}).get('uploader')
        if author and len(author) <= 80 and front.get('rev'):
            return dict(offer=o['id'], code=code, front=key, rev=int(front['rev']), author=author)
    return None


def collect(feed, token):
    if feed['edition'].get('isPreview'):
        raise ValueError('Preview')
    groups = {}
    for o in feed['offers']:
        if eligible(o) and re.fullmatch(r'[\w .-]{3,70}', norm(o['name'])):
            groups.setdefault(norm(o['name']), []).append(o)
    report = dict(source='https://kassal.app + Open Food Facts contributors (ODbL 1.0)',
                  images='https://creativecommons.org/licenses/by-sa/3.0/',
                  queries=0, errors=0, matches=[], rows=[])
    products = {}
    for query, offers in list(groups.items())[:45]:
        time.sleep(1.15)
        params = urllib.parse.urlencode(dict(search=query, size=100, page=1, exclude_without_ean=1))
        try:
            data = get('https://kassal.app/api/v1/products?' + params, {'Authorization':'Bearer '+token})
            for o in offers:
                code = identify(o, data)
                if not code:
                    continue
                report['matches'].append(dict(offer=o['id'], code=code))
                if code not in products:
                    time.sleep(1.1)
                    try:
                        products[code] = get('https://world.openfoodfacts.org/api/v2/product/'+code+
                            '.json?fields=code,brands,product_name,quantity,image_front_url,images', {}).get('product') or {}
                    except urllib.error.HTTPError as exc:
                        if exc.code != 404:
                            raise
                        products[code] = {}
                result = photo(o, code, products[code])
                if result:
                    report['rows'].append(result)
            report['queries'] += 1
        except urllib.error.HTTPError as exc:
            print('HTTP', exc.code)
            report['errors'] += 1
            if exc.code in (401,403,429):
                break
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as exc:
            print('Lookup failed', type(exc).__name__)
            report['errors'] += 1
    return report


if __name__ == '__main__':
    token = os.environ.get('KASSALAPP_API_KEY','').strip()
    if not token:
        print('::notice::KASSALAPP_API_KEY mangler. Ingen API-oppslag utført.')
        sys.exit(0)
    report = collect(json.loads(Path(sys.argv[1]).read_text()), token)
    print('Searches', report['queries'], 'errors', report['errors'],
          'EAN matches', len(report['matches']), 'photos for review', len(report['rows']))
    Path(sys.argv[2]).write_text(json.dumps(report, indent=2)+'\n')
    if report['errors']:
        sys.exit(1)

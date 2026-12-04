"""Bygg mobilutgaven med den sidekontrollerte REMA-avisen 30. november–5. desember."""
import argparse
import json
from pathlib import Path

from tilbudsjeger_extra_uke49_mobil import fingerprint, order

BASE_SHA256 = '7db00201645fb6a97aa5f37ad6c1da3390172f4429af32413c5b44c985f88200'
LEDGER = Path(__file__).with_name('rema_uke49_sidekontroll.json')
PERIOD = {'from': '2026-11-30', 'to': '2026-12-05'}


def build(base):
    if fingerprint(base) != BASE_SHA256:
        raise ValueError('Sidekontrollen gjelder mobilutgave 5 for uke 49 i 2026.')
    ledger = json.loads(LEDGER.read_text(encoding='utf-8'))
    pages = ledger['pages']
    if ledger['catalog'] != 'IZqhIpLl' or len(pages) != 32:
        raise ValueError('Forventet REMAs 32-siders avis for uke 49.')
    offers = [offer for offer in base['offers'] if offer['store'] != 'REMA 1000']
    for entry in ledger['offers']:
        offer = {'store': 'REMA 1000', 'period': PERIOD, 'history': None, **entry}
        page = offer.pop('page')
        offer['sourceUrl'] = pages[page - 1]
        offer['sourcePage'] = page
        if 'otherPages' in offer:
            offer['sourceReferences'] = [
                {'page': number, 'url': pages[number - 1]}
                for number in offer.pop('otherPages')
            ]
        offers.append(offer)
    if len({offer['id'] for offer in offers}) != len(offers):
        raise ValueError('Flere kort har samme ID.')
    return {**base, 'offers': sorted(offers, key=order)}


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('grunnlag', type=Path)
    parser.add_argument('output', type=Path)
    args = parser.parse_args()
    result = build(json.loads(args.grunnlag.read_text(encoding='utf-8')))
    with args.output.open('x', encoding='utf-8') as dest:
        json.dump(result, dest, ensure_ascii=False, indent=2)
        dest.write('\n')

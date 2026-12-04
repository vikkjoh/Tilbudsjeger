"""Bygg uke 49 med den faste Coop-medlemsbonusen dokumentert på side 8."""
import argparse
import json
from pathlib import Path

from tilbudsjeger_extra_uke49_mobil import SOURCE, build, fingerprint, order


def build_with_bonus(base, pdf):
    document = build(base, pdf)
    benefit = {
        'id': fingerprint(['Extra', 'Coop-medlemsbonus', 'fersk frukt, bær og grønnsaker']),
        'name': 'Coop-medlemsbonus på fersk frukt, bær og grønnsaker',
        'store': 'Extra', 'category': 'Frukt og grønt', 'section': 'MEDLEMSFORDELER',
        'memberRequired': True, 'memberBonusPct': 11,
        'priceOre': None, 'beforeOre': None, 'basis': 'unknown', 'period': None,
        'conditions': ['Gjelder Coop-medlemmer.'], 'history': None,
        'sourceUrl': f'{SOURCE}#page=8',
    }
    document['offers'] = sorted([*document['offers'], benefit], key=order)
    return document


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for name in ('grunnlag', 'pdf', 'output'):
        parser.add_argument(name, type=Path)
    args = parser.parse_args()
    document = build_with_bonus(json.loads(args.grunnlag.read_text(encoding='utf-8')), args.pdf)
    with args.output.open('x', encoding='utf-8') as target:
        json.dump(document, target, ensure_ascii=False, indent=2)
        target.write('\n')

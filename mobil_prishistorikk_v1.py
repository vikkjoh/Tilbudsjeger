"""Koble den publiserte utgaven til avsluttede perioder i mobilutgavenes Git-arkiv."""
import json
import subprocess
import unicodedata
from collections import defaultdict
from datetime import date
from pathlib import Path

from tilbudsjeger_database_import_v2 import normalize_package


def text(value):
    return ' '.join(unicodedata.normalize('NFKC', value or '').casefold().split())


def identity(row):
    basis = row.get('basis')
    package = text(row.get('package'))
    if basis not in {'piece', 'package', 'kg', 'l', 'pair', 'bundle'}:
        return None
    if basis in {'piece', 'package', 'bundle'} and not package:
        return None
    if not row.get('name') or not row.get('store'):
        return None
    return (row['store'], text(row['name']), text(row.get('brand')), text(row.get('variant')),
            str(normalize_package(package) or package), basis, bool(row.get('memberRequired')),
            text(row.get('bundleLabel')), tuple(sorted(text(s) for s in row.get('conditions', []))))


def observation(row):
    period = row.get('period') or {}
    try:
        start, end = (date.fromisoformat(period[key]) for key in ('from', 'to'))
    except (ValueError, TypeError, KeyError):
        return None
    key = identity(row)
    if not key or start > end or type(row.get('priceOre')) is not int or row['priceOre'] <= 0:
        return None
    return key, (start, end), row['priceOre']


def enrich(current, editions):
    prices = defaultdict(lambda: defaultdict(set))
    for edition in editions:
        for row in edition['offers']:
            obs = observation(row)
            if obs:
                key, period, amount = obs
                prices[key][period].add(amount)
    matched = 0
    for row in current['offers']:
        row['history'] = None
        obs = observation(row)
        if not obs:
            continue
        key, (start, _), _ = obs
        previous = [(end, begin, amounts) for (begin, end), amounts in prices[key].items() if end < start]
        if not previous:
            continue
        latest = max(end for end, _, _ in previous)
        amounts = set.union(*(v for end, _, v in previous if end == latest))
        if len(amounts) == 1:
            row['history'] = {'previous_price_ore': amounts.pop(), 'previous_period_to': latest.isoformat()}
            matched += 1
    return matched


def main():
    feed = Path('mobil-feed')
    path = feed / 'offers.json'
    current = json.loads(path.read_text())
    def git(*args):
        return subprocess.check_output(['git', *args], cwd=feed)
    commits = git('rev-list', '--first-parent', 'HEAD', '--', 'offers.json').decode().split()
    editions = (json.loads(git('show', sha + ':offers.json')) for sha in commits)
    matched = enrich(current, editions)
    print(f'{len(commits)} arkiverte utgaver kontrollert, {matched} kort med tidligere pris.')
    path.write_text(json.dumps(current, ensure_ascii=False, indent=2)+'\n')


if __name__ == '__main__':
    main()

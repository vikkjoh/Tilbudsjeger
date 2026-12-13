"""Lag prisserier for mobilutgaven fra tidligere publiserte kundeaviser."""
import json
import subprocess
from collections import defaultdict
from pathlib import Path

from mobil_prishistorikk_v1 import observation, text
from tilbudsjeger_database_import_v2 import normalize_package


def graph_key(row, key):
    store, name, brand, variant, size, basis, member, bundle, conditions = key
    # Bare tydelig merkede varer med én dokumentert pakningsstørrelse
    # kan kobles mellom kjedene. Bevar øvrige identiteter innen samme kjede.
    quantity = normalize_package(text(row.get('package')))
    if not brand or not quantity or basis not in ('package', 'piece') or bundle:
        return key
    name = name.removeprefix(brand + ' ').removesuffix(' ' + brand)
    terms = tuple(c for c in conditions if c not in {'pr pk', 'pr pk.', 'pr stk', 'pr. stk', 'pr kartong'})
    return (None, name, brand, variant, size, 'single', member, bundle, terms)


def build(current, editions):
    archive = defaultdict(lambda: defaultdict(lambda: defaultdict(set)))
    for edition in editions:
        for row in edition['offers']:
            obs = observation(row)
            if obs:
                key, period, amount = obs
                archive[graph_key(row, key)][row['store']][period].add(amount)

    live = defaultdict(dict)
    for row in current['offers']:
        obs = observation(row)
        if obs:
            key, period, _ = obs
            live[graph_key(row, key)][row['store']] = period

    graphs = {}
    for row in current['offers']:
        obs = observation(row)
        if not obs:
            continue
        key, (start, end), price = obs
        series = {}
        for store, periods in archive[graph_key(row, key)].items():
            points = {}
            active_period = live[graph_key(row, key)].get(store)
            for (begin, finish), amounts in sorted(periods.items()):
                # Samme kjede sammenlignes bare med avsluttede perioder.
                if len(amounts) != 1 or begin > end:
                    continue
                cutoff = active_period[0] if active_period else start
                if finish >= cutoff and (begin, finish) != active_period:
                    continue
                points[begin.isoformat()] = next(iter(amounts))
            if points:
                series[store] = points
        series.setdefault(row['store'], {})[start.isoformat()] = price
        graphs[row['id']] = series
    return graphs


def main():
    feed = Path('mobil-feed')
    current = json.loads((feed / 'offers.json').read_text())

    def git(*args):
        return subprocess.check_output(['git', *args], cwd=feed)

    commits = git('rev-list', '--first-parent', 'HEAD', '--', 'offers.json').decode().split()
    editions = (json.loads(git('show', sha + ':offers.json')) for sha in commits)
    graphs = build(current, editions)
    print(f'{len(graphs)} prisserier, {sum(len(g) > 1 for g in graphs.values())} med begge kjeder.')
    (feed / 'price-chart.json').write_text(json.dumps(graphs, ensure_ascii=False, sort_keys=True) + '\n')


if __name__ == '__main__':
    main()

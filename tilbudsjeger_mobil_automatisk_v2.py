"""Oppdater mobilutgaven når REMA bytter avis midt i uken."""
import hashlib
import io
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path

from PIL import Image

import tilbudsjeger_mobil_automatisk as mobile
from tilbudsjeger_mobil_automatisk import OSLO, fingerprint, vision


def select_rema_catalog(results, now):
    active = []
    for entry in results:
        if entry.get('dealer_id') != 'faa0Ym' or entry.get('all_stores') is not True:
            continue
        # Bruk faktiske tidspunkter. Midnatt ved avisbytte kan stå som utløp på ny dato.
        start, end = (datetime.fromisoformat(entry[key]).astimezone(OSLO)
                      for key in ('run_from', 'run_till'))
        if start <= now < end:
            active.append((start, end, entry))
    if not active:
        raise ValueError('Fant ingen gyldig landsdekkende REMA-avis.')
    newest_start = max(start for start, _, _ in active)
    newest = [(end, entry) for start, end, entry in active if start == newest_start]
    if len(newest) != 1:
        raise ValueError('Flere REMA-aviser har samme nyeste starttidspunkt.')
    end, entry = newest[0]
    last_day = end - timedelta(microseconds=1) if end.time() == time.min else end
    period = {'from': newest_start.date().isoformat(), 'to': last_day.date().isoformat()}
    return entry, period


def rema_source(today):
    results = vision.get(vision.CAT, params={'dealer_id': 'faa0Ym', 'limit': 100}).json()
    entry, period = select_rema_catalog(results, datetime.now(OSLO))
    print(f"REMA-avis {entry['id']}, {period['from']}–{period['to']}, {entry['page_count']} sider.", flush=True)
    pages = vision.get(f"{vision.CAT}/{entry['id']}/pages").json()
    if len(pages) != entry['page_count'] or not pages:
        raise ValueError('Ufullstendig sideoversikt fra REMA.')
    pictures = []
    hashes = []
    for page in pages:
        url = page['zoom']
        if not url.startswith('https://image-transformer-api.tjek.com/'):
            raise ValueError('Ukjent bildelenke fra REMA.')
        data = vision.get(url).content
        hashes.append(hashlib.sha256(data).hexdigest())
        pictures.append((data, url))
    def render():
        result = []
        for data, url in pictures:
            with Image.open(io.BytesIO(data)) as image:
                buf = io.BytesIO()
                image.convert('RGB').save(buf, format='JPEG', quality=94)
                result.append((buf.getvalue(), url))
        return result
    return fingerprint([entry['id'], hashes, period]), period, render


if __name__ == '__main__':
    mobile.rema_source = rema_source
    with tempfile.TemporaryDirectory() as tmp:
        mobile.update(Path('mobil-feed'), datetime.now(OSLO).date(), Path(tmp))

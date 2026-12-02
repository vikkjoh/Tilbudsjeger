import json
from pathlib import Path
import hashlib

folder = Path('.vision-cache-persistence-test')
folder.mkdir(exist_ok=True)
key = hashlib.sha256(b'fixed test image|model-v1|prompt-v1|schema-v1').hexdigest()
path = folder / (key + '.json')
expected = {'region': 'TEST', 'simulated': True}
if path.exists():
    assert json.loads(path.read_text()) == expected
    print('CACHE HIT: restored result verified; simulated AI calls: 0')
else:
    path.write_text(json.dumps(expected), encoding='utf-8')
    print('CACHE MISS: stored simulated result; simulated AI calls: 1')

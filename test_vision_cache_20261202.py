"""Offline cache test; no OpenAI, production database or email."""
import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

class VisionCache:
    def __init__(self, path):
        self.db = sqlite3.connect(path)
        self.db.execute('CREATE TABLE IF NOT EXISTS results (key TEXT PRIMARY KEY, result TEXT NOT NULL)')
    def close(self):
        self.db.close()
    def analyze(self, image, model, prompt, schema, analyzer):
        key = hashlib.sha256(json.dumps([hashlib.sha256(image).hexdigest(), model, prompt, schema], ensure_ascii=False).encode()).hexdigest()
        row = self.db.execute('SELECT result FROM results WHERE key=?', (key,)).fetchone()
        if row:
            return json.loads(row[0]), True
        result = analyzer(image)
        if not isinstance(result, dict) or not isinstance(result.get('offers'), list):
            raise ValueError('Invalid analysis; not cached')
        with self.db:
            self.db.execute('INSERT OR REPLACE INTO results VALUES (?, ?)', (key, json.dumps(result, ensure_ascii=False)))
        return result, False

class CacheTests(unittest.TestCase):
    def test_cache(self):
        with tempfile.TemporaryDirectory() as folder:
            path = Path(folder)/'test.sqlite3'
            calls = []
            def fake(image):
                calls.append(image)
                return {'offers': [{'name': 'Testprodukt'}]}
            cache = VisionCache(path)
            def run(image=b'image A', model='test-model', prompt='prompt A', schema='1'):
                return cache.analyze(image, model, prompt, schema, fake)[1]
            self.assertFalse(run())
            self.assertTrue(run())
            cache.close()
            cache = VisionCache(path)
            self.assertTrue(run())
            self.assertFalse(run(image=b'image B'))
            self.assertFalse(run(model='other-model'))
            self.assertFalse(run(prompt='prompt B'))
            self.assertFalse(run(schema='2'))
            self.assertEqual(len(calls), 5)
            for _ in range(2):
                with self.assertRaises(ValueError):
                    cache.analyze(b'invalid', 'test-model', 'prompt A', '1', lambda _: {})
            with self.assertRaises(RuntimeError):
                def fail(_): raise RuntimeError('simulated failure')
                cache.analyze(b'failed', 'test-model', 'prompt A', '1', fail)
            self.assertFalse(run(image=b'failed'))
            cache.close()
            print('PASS: identical image, reopened database, changed image/model/prompt/schema, invalid result and failed request', flush=True)

if __name__ == '__main__':
    unittest.main(verbosity=2)

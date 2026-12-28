"""Frakoblede regresjonstester. Krever requests, pillow og jsonschema."""
import json
import os
import tempfile
import unittest
from datetime import date
from pathlib import Path
from unittest.mock import patch

import requests
from jsonschema import Draft202012Validator

import mobil_sideanalyse_v3 as analysis
import tilbudsjeger_mobil_automatisk_v2 as runner

mobile = runner.mobile
period = {"from": "2026-12-28", "to": "2026-12-31"}
row = dict.fromkeys(analysis.TEXT)
row.update(name="Melk", type="product", price="19,90", price_basis="stk", evidence="Melk 19,90",
           member=False, uncertain=False, conditions=[], bonus_pct=None, discount_pct=None)
good = {"offers": [row], "unclear": []}


def reply(data=good, status=200, complete=True):
    response = requests.Response()
    response.status_code = status
    response._content = json.dumps({
        "status": "completed" if complete else "incomplete",
        "usage": {"output_tokens": 15},
        "output": [{"content": [{"type": "output_text",
                                 "text": data if isinstance(data, str) else json.dumps(data)}]}],
    }).encode()
    return response


class PageTests(unittest.TestCase):
    def setUp(self):
        self.folder = Path(self.enterContext(tempfile.TemporaryDirectory()))
        self.enterContext(patch.dict(os.environ, OPENAI_API_KEY="offline"))
        self.enterContext(patch.object(analysis.vision, "CACHE", self.folder / "cache"))
        self.enterContext(patch.object(analysis.vision, "report", dict(hits=0, calls=0, usage={})))
        self.post = self.enterContext(patch.object(requests, "post"))
        self.wait = self.enterContext(patch.object(analysis.time, "sleep"))

    def analyze(self, prompt="A"):
        return analysis.analyze_page(b"page", prompt, "Extra", 1, period)

    def test_page_retry_and_cache(self):
        self.post.side_effect = [reply(), reply('{"offers":[] "unclear":[]}'), reply()]
        pages = [(b"one", "url1"), (b"two", "url2")]
        cards, _ = mobile.read_pages("Extra", pages, period)
        self.assertEqual(cards[0]["priceOre"], 1990)
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(analysis.vision.report["usage"]["output_tokens"], 45)
        fmt = self.post.call_args.kwargs["json"]["text"]["format"]
        self.assertIs(fmt["strict"], True)
        Draft202012Validator.check_schema(fmt["schema"])
        Draft202012Validator(fmt["schema"]).validate(good)
        mobile.read_pages("Extra", pages, period)
        self.assertEqual(self.post.call_count, 3)
        self.assertEqual(analysis.vision.report["hits"], 2)

    def test_failed_edition_preserves_files_and_completed_page(self):
        files = {"offers.json": '{"offers":[]}', "sources.json": '{}'}
        for key, data in files.items():
            (self.folder / key).write_text(data)
        self.post.side_effect = [reply()] + [reply("{")] * 4
        pages = [(b"one", "u"), (b"two", "v")]
        with patch.object(mobile, "extra_source", return_value=("new", period, lambda: pages)):
            with self.assertRaisesRegex(RuntimeError, "Extra side 2.*4 forsøk"):
                mobile.update(self.folder, date(2026, 12, 28), self.folder)
        self.assertEqual([c.args[0] for c in self.wait.call_args_list], [2, 4, 8])
        for key, data in files.items():
            self.assertEqual((self.folder / key).read_text(), data)
        self.post.side_effect = [reply()]
        mobile.read_pages("Extra", pages, period)
        self.assertEqual(self.post.call_count, 6)

    def test_invalid_then_valid(self):
        self.post.side_effect = [reply(complete=False), reply({"offers": []}),
                                 reply(dict(good, offers=[dict(row, bonus_pct=102)])), reply()]
        self.assertEqual(self.analyze(), good)

    def test_transient(self):
        self.post.side_effect = [requests.Timeout(), reply(status=503), reply(status=429), reply()]
        self.assertEqual(self.analyze(), good)

    def test_request_error(self):
        self.post.return_value = reply(status=401)
        with self.assertRaises(requests.HTTPError):
            self.analyze()
        self.assertEqual(self.post.call_count, 1)

    def test_unsupported_format_still_validates(self):
        error = reply(status=400)
        error._content = b'{"error":{"message":"json_schema is not supported with this model"}}'
        self.post.side_effect = [error, reply({"offers": []}), reply()]
        self.assertEqual(self.analyze(), good)
        self.assertNotIn("text", self.post.call_args.kwargs["json"])
        self.assertEqual(self.post.call_count, 3)

    def test_budget(self):
        analysis.vision.report["calls"] = 69
        self.post.return_value = reply("{")
        with self.assertRaisesRegex(RuntimeError, "70 kall"):
            self.analyze()
        self.assertEqual(self.post.call_count, 1)

    def test_corrupt_cache_and_prompt_change(self):
        self.post.return_value = reply()
        self.analyze()
        next(analysis.vision.CACHE.glob("*.json")).write_text("{")
        self.analyze()
        self.analyze("B")
        self.assertEqual(self.post.call_count, 3)


if __name__ == "__main__":
    unittest.main()

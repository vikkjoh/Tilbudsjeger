"""Regresjonskontroll for dokumenterte gruppepriser i mobilvisningen."""

import copy
import hashlib
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from tilbudsjeger_mobil_export_v1 import build_export as build_products
from tilbudsjeger_mobil_export_v2 import build_campaigns, build_export

ROOT = Path(__file__).resolve().parent


class MobileCampaignExportTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads((ROOT / "candidate_fixture_20261202.json").read_text())
        cls.evidence = json.loads((ROOT / "mobil_kildekontroll_20261203.json").read_text())
        cls.review = json.loads((ROOT / "dublettkontroll_20261203.json").read_text())
        cls.campaign_review = json.loads((ROOT / "mobil_kampanjekontroll_20261204.json").read_text())

    def test_existing_products_and_one_documented_group_campaign(self):
        original, _ = build_products(self.fixture, "2026-12-04", review=self.review, evidence=self.evidence)
        result, report = build_export(self.fixture, "2026-12-04", review=self.review,
                                      evidence=self.evidence, campaign_review=self.campaign_review)
        self.assertEqual(result["offers"][:-1], original["offers"])
        self.assertEqual(len(original["offers"]), 64)
        self.assertEqual(report["exported"], 65)
        self.assertEqual(report["verified_campaigns"], 1)
        campaign = result["offers"][-1]
        self.assertEqual(campaign["name"], "Toro supper/sauser/gryter/ovnsretter")
        self.assertEqual(campaign["section"], "KAMPANJER")
        self.assertEqual(campaign["campaignDiscountPct"], 40)
        self.assertIsNone(campaign["priceOre"])
        self.assertIsNone(campaign["beforeOre"])
        self.assertEqual(campaign["package"], "15-338 g/570 ml.")
        self.assertIn("Utvalget kan variere fra butikk til butikk", campaign["conditions"])
        self.assertNotIn("PARTI-VARE", campaign["conditions"])

    def test_campaign_is_limited_to_documented_period(self):
        for date in ("2026-11-29", "2026-12-07"):
            with self.subTest(date=date):
                self.assertEqual(build_campaigns(self.fixture, date, self.campaign_review), [])
        for date in ("2026-11-30", "2026-12-06"):
            with self.subTest(date=date):
                self.assertEqual(len(build_campaigns(self.fixture, date, self.campaign_review)), 1)

    def test_changed_fixture_cannot_reuse_campaign_approval(self):
        changed = copy.deepcopy(self.fixture)
        changed["catalogs"][0]["pages"][0]["raw"]["offers"][-1]["discount"] = "-60%"
        with self.assertRaisesRegex(ValueError, "annet datasett"):
            build_campaigns(changed, "2026-12-04", self.campaign_review)

    def test_period_and_discount_must_match_raw_evidence(self):
        for field, replacement in (("period", {"from": "2026-11-30", "to": "2026-12-13"}),
                                   ("discount_pct", 60)):
            with self.subTest(field=field):
                changed = copy.deepcopy(self.campaign_review)
                changed["campaigns"][0][field] = replacement
                with self.assertRaises(ValueError):
                    build_campaigns(self.fixture, "2026-12-04", changed)

    def test_duplicate_campaign_is_rejected(self):
        changed = copy.deepcopy(self.campaign_review)
        changed["campaigns"].append(copy.deepcopy(changed["campaigns"][0]))
        with self.assertRaisesRegex(ValueError, "gjentatt identitet"):
            build_campaigns(self.fixture, "2026-12-04", changed)

    def test_cli_creates_new_output_and_preserves_existing_output(self):
        with tempfile.TemporaryDirectory() as directory:
            target = Path(directory) / "offers.json"
            command = [sys.executable, str(ROOT / "tilbudsjeger_mobil_export_v2.py"),
                       str(ROOT / "candidate_fixture_20261202.json"), str(target),
                       "--review", str(ROOT / "dublettkontroll_20261203.json"), "--dato", "2026-12-04"]
            result = subprocess.run(command, capture_output=True, text=True)
            self.assertEqual(result.returncode, 0, result.stderr)
            before = hashlib.sha256(target.read_bytes()).hexdigest()
            self.assertEqual(len(json.loads(target.read_text())["offers"]), 65)
            repeated = subprocess.run(command, capture_output=True, text=True)
            self.assertNotEqual(repeated.returncode, 0)
            self.assertIn("Målfilen finnes allerede", repeated.stderr)
            self.assertEqual(hashlib.sha256(target.read_bytes()).hexdigest(), before)


if __name__ == "__main__":
    unittest.main()

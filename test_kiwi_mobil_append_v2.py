import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import kiwi_mobil_append_v2 as kiwi


class TestKiwiOslo(unittest.TestCase):
    def setUp(self):
        self.row = dict(id="potet", heading="MANDELPOTETER", catalog_id="mkGLVksu",
                        catalog_page=1, dealer_id=kiwi.DEALER_ID,
                        description="2 kg, Gartner, pr. kg 9,85",
                        pricing=dict(price=19.70, pre_price=59.90000000001, currency="NOK"),
                        run_from="2026-12-13T23:00:00Z", run_till="2026-12-20T22:59:59Z")

    def convert(self, **kwargs):
        return kiwi.convert(dict(self.row, **kwargs), {}, {1: "https://example.org/1", 20: "https://example.org/20"})

    def test_package_discount_and_bonus(self):
        row = self.convert()
        self.assertEqual((row["package"], row["basis"], row["brand"]), ("2 kg", "package", "Gartner"))
        self.assertEqual(round(-100 * kiwi.order(row)[1], 1), 67.1)
        self.assertIn("15 %", row["optionalBonus"])
        self.assertNotIn("optionalBonus", self.convert(catalog_id="annen"))
        self.assertIsNone(self.convert(pricing={"price": 20, "currency": "DKK"}))

    def test_units_and_categories(self):
        self.assertEqual(kiwi.details("Ca. 1,5 kg, Gilde, pr. kg")[:2], ("Ca. 1,5 kg", "kg"))
        self.assertEqual(kiwi.details("1,5 liter, pr. l 4,60")[:2], ("1,5 l", "package"))
        self.assertEqual(kiwi.details("Gartner, pr. stk.")[1], "piece")
        for name in ("POTETGULL", "FREIA SJOKOLADE"):
            row = self.convert(heading=name, description="150 - 200 g, assortert, pr. kg 149,50")
            self.assertEqual(row["category"], "Snacks og godteri")
            self.assertNotIn("optionalBonus", row)

    def test_range_only_for_verified_offer(self):
        coffee = dict(id="-bJ8xTMwI8D94PKpCvYId", heading="EVERGOOD KAFFE", catalog_page=20,
                      description="500 g, filtermalt/hele bønner, pr. kg 155,80",
                      pricing={"price": 77.9, "currency": "NOK"})
        self.assertEqual(self.convert(**coffee)["beforeRangeOre"], [12290, 12900])
        self.assertNotIn("beforeRangeOre", self.convert(**coffee, catalog_id="annen"))
        self.assertIsNone(self.convert(**coffee)["beforeOre"])

    @patch.object(kiwi, "page_urls", return_value={1: "https://example.org/1"})
    @patch.object(kiwi, "get_json")
    def test_catalog_and_edition(self, get, pages):
        catalog = dict(self.row, id="mkGLVksu")
        get.side_effect = [[catalog], [self.row, self.row]]
        now = datetime(2026, 12, 14, tzinfo=timezone.utc)
        feed = kiwi.merge({"offers": [{"store": "KIWI"}], "edition": {"label": "Uke 51"}}, now)
        self.assertEqual(get.call_args_list[0].args[1]["store_id"], "451e1Gy")
        self.assertEqual(get.call_args_list[1].args[1]["catalog_id"], "mkGLVksu")
        self.assertEqual(len(feed["offers"]), 1)
        self.assertEqual(feed["offers"][0]["period"]["from"], "2026-12-14")


if __name__ == "__main__":
    unittest.main()

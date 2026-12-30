"""Frakoblede kontrakttester for den norske Tjek-kilden."""
import unittest
from datetime import datetime, timezone
from unittest.mock import patch

import meny_mobil_append_v1 as meny
from mobil_prishistorikk_v1 import enrich
from mobil_prisgraf import build


class MenyTest(unittest.TestCase):
    def setUp(self):
        self.now = datetime(2026, 12, 30, 12, tzinfo=timezone.utc)
        self.catalog = dict(id="avis", dealer_id=meny.DEALER_ID, all_stores=True,
                            run_from="2026-12-27T23:00:00+0000", run_till="2026-12-31T22:59:59+0000",
                            page_count=1, offer_count=2)
        self.row = dict(id="flote", heading="Kremfløte", catalog_id="avis",
                        catalog_page=1, dealer_id=meny.DEALER_ID,
                        description="0,75l, 37%, TINE (66,53/l)",
                        pricing=dict(price=49.9, pre_price=66.9, currency="NOK"),
                        run_from=self.catalog["run_from"], run_till=self.catalog["run_till"],
                        quantity=self.quantity("l", .75), images={"view": meny.IMAGE_BASE + "?image"})
        self.pages = [{"zoom": meny.IMAGE_BASE + "?page"}]

    def quantity(self, unit, amount, count=1):
        return {"unit": {"symbol": unit}, "size": {"from": amount, "to": amount},
                "pieces": {"from": count, "to": count}}

    def convert(self, **changes):
        return meny.convert(dict(self.row, **changes), {"from": "2026-12-28", "to": "2026-12-31"},
                            {1: self.pages[0]["zoom"]})

    def test_price_and_image(self):
        row = self.convert()
        self.assertEqual((row["priceOre"], row["beforeOre"]), (4990, 6690))
        self.assertEqual((row["brand"], row["variant"], row["package"]), ("TINE", "37%", "0,75 l"))
        self.assertEqual((row["basis"], row["unitPrice"]), ("package", "Pr. l 66,53"))
        self.assertEqual(row["section"], "FAKTISKE TILBUD")
        self.assertEqual(row["sourceUrl"], self.pages[0]["zoom"])
        self.assertEqual(row["imageUrl"], self.row["images"]["view"])
        self.assertNotIn("imageUrl", self.convert(images={"view": "https://example.org/test"}))

    def test_kilo_package_and_multipack(self):
        one_kg = self.quantity("kg", 1)
        self.assertEqual(self.convert(description="ca 830g, TINE", quantity=one_kg)["basis"], "kg")
        self.assertEqual(self.convert(description="1KG, GRØNN&FRISK", quantity=one_kg)["basis"], "package")
        row = self.convert(description="8x1,5l (9,92/l) + pant *PARTIVARE", quantity=self.quantity("l", 1.5, 8))
        self.assertEqual((row["package"], row["conditions"]), ("8 x 1,5 l", ["+ pant", "Partivare"]))
        row = self.convert(description="MENY (519,00/KG)", quantity=self.quantity("g", 100))
        self.assertEqual((row["package"], row["basis"]), ("100 g", "package"))

    def test_limits_and_membership(self):
        row = self.convert(description="0,75l, TINE\nMedlemspris, maks 2 per kunde")
        self.assertTrue(row["memberRequired"])
        self.assertIn("Medlemspris, maks 2 per kunde", row["conditions"])
        row = self.convert(description="2 for 49,90")
        self.assertEqual((row["section"], row["basis"], row["beforeOre"]), ("KAMPANJER", "bundle", None))

    def test_no_fabricated_savings(self):
        for price in (None, True, float("nan"), -1, 0, 1.005, "n/a"):
            self.assertIsNone(self.convert(pricing={"price": price, "currency": "NOK"}))
        self.assertIsNone(self.convert(pricing={"price": 45, "currency": "DKK"}))
        row = self.convert(pricing={"price": 45, "pre_price": 43, "currency": "NOK"})
        self.assertIsNone(row["beforeOre"])
        self.assertEqual(row["section"], "PRISHISTORIKK")
        row = self.convert(description="FØRPRIS 79,90-95,00", pricing={"price": 69.9, "currency": "NOK"})
        self.assertEqual(row["beforeRangeOre"], [7990, 9500])
        self.assertIsNone(row["beforeOre"])

    @patch.object(meny, "get_json")
    def test_source_and_period(self, get):
        row = dict(self.row, run_till="2026-12-30T23:00:00Z")
        get.side_effect = [[self.catalog], self.pages, [row, dict(row, id="same")]]
        offers = meny.collect(self.now)
        self.assertEqual(get.call_args_list[0].args[1], {"dealer_id": "4333pm", "store_id": "fOAr_n6Mu5gzeff9oQ7mR"})
        self.assertEqual(len(offers), 1)
        self.assertEqual(offers[0]["period"], {"from": "2026-12-28", "to": "2026-12-30"})
        self.assertNotEqual(self.convert()["id"], self.convert(description="0,75l, 30%, TINE")["id"])

    @patch.object(meny, "get_json")
    def test_errors_abort(self, get):
        for bad in (dict(self.catalog, all_stores=False), dict(self.catalog, store_id="ukjent"),
                    dict(self.catalog, run_from="2027-01-01T00:00:00Z")):
            get.side_effect = [[bad]]
            with self.assertRaises(ValueError):
                meny.collect(self.now)
        for bad in (dict(self.row, dealer_id="andre"), dict(self.row, catalog_id="feil"),
                    dict(self.row, store_id="feil"), dict(self.row, catalog_page=2)):
            get.side_effect = [[self.catalog], self.pages, [bad]]
            with self.assertRaises(ValueError):
                meny.collect(self.now)

    @patch.object(meny, "get_json")
    def test_pagination(self, get):
        batch = [dict(self.row, id=str(i), heading=str(i)) for i in range(100)]
        get.side_effect = [[self.catalog], self.pages, batch, [self.row]]
        self.assertEqual(len(meny.collect(self.now)), 101)
        self.assertEqual(get.call_args.args[1]["offset"], 100)
        get.side_effect = [[self.catalog], self.pages, batch, batch]
        with self.assertRaises(ValueError):
            meny.collect(self.now)

    def test_feed_and_history(self):
        row = self.convert()
        other = dict(row, id="kiwi", store="KIWI")
        old = dict(row, id="old", priceOre=5490, period={"from": "2026-12-21", "to": "2026-12-24"})
        feed = {"offers": [other, old], "edition": {"from": "2026-12-28", "to": "2027-01-03"}}
        updated = meny.merge(feed, [row], self.now)
        self.assertIn(other, updated["offers"])
        self.assertNotIn(old, updated["offers"])
        self.assertEqual(updated["edition"]["to"], "2027-01-03")
        wider = dict(row, period={"from": "2026-12-20", "to": "2027-01-15"})
        edition = meny.merge(feed, [wider], self.now)["edition"]
        self.assertEqual((edition["from"], edition["to"]), ("2026-12-28", "2027-01-03"))
        self.assertEqual(meny.merge(updated, [row], self.now), updated)
        self.assertEqual(enrich(updated, [feed]), 1)
        self.assertEqual(row["history"]["previous_price_ore"], 5490)
        self.assertIsNone(other["history"])
        self.assertEqual(build(updated, [feed])[row["id"]]["MENY"]["2026-12-28"], 4990)
        with self.assertRaises(ValueError):
            meny.merge(feed, [], self.now)


if __name__ == "__main__":
    unittest.main()

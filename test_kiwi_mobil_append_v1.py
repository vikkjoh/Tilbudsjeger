import unittest

from kiwi_mobil_append_v1 import category, description_parts, offer_from_raw


class KiwiAdapterTests(unittest.TestCase):
    def test_multi_litre_pack_is_not_treated_as_single_litre_price(self):
        package, basis, _ = description_parts(
            {"description": "6 x 0,33 liter", "quantity": {
                "unit": {"symbol": "l"},
                "size": {"from": 0.33, "to": 0.33},
                "pieces": {"from": 6},
            }}
        )
        self.assertEqual((package, basis), ("6 x 0.33 l", "package"))

    def test_range_is_kept_uncertain_for_comparison(self):
        package, basis, _ = description_parts(
            {"description": "240–250 g", "quantity": {
                "unit": {"symbol": "g"},
                "size": {"from": 240, "to": 250},
                "pieces": {"from": 1},
            }}
        )
        self.assertEqual((package, basis), ("240–250 g", "unknown"))

    def test_category_and_offer_preserve_source_fields(self):
        row = {
            "heading": "EVERGOOD KAFFE",
            "description": "250 g, filtermalt, pr. kg 159,60",
            "catalog_page": 20,
            "pricing": {"price": 39.9, "pre_price": 69.9},
            "quantity": {
                "unit": {"symbol": "g"},
                "size": {"from": 250, "to": 250},
                "pieces": {"from": 1},
            },
        }
        offer = offer_from_raw(
            row,
            {"from": "2026-12-14", "to": "2026-12-20"},
            {20: "https://example.test/page-20"},
        )
        self.assertEqual(category("EVERGOOD KAFFE", row["description"]), "Drikkevarer")
        self.assertEqual(offer["store"], "KIWI")
        self.assertEqual(offer["section"], "FAKTISKE TILBUD")
        self.assertEqual(offer["sourcePage"], 20)
        self.assertEqual(offer["sourceUrl"], "https://example.test/page-20")
        self.assertEqual(offer["priceOre"], 3990)
        self.assertEqual(offer["beforeOre"], 6990)


if __name__ == "__main__":
    unittest.main()

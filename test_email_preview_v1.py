"""Frakoblede tester av komplett, kildebevarende e-postgrunnlag."""

import copy
import json
import re
import tempfile
import unittest
from contextlib import closing
from decimal import Decimal, ROUND_HALF_UP
from pathlib import Path

from tilbudsjeger_database_v1 import connect
from tilbudsjeger_database_import_v2 import import_fixture
from tilbudsjeger_email_preview_v1 import build_preview, CATEGORY_ORDER, SECTION_ORDER
from test_database_import_v2 import synthetic_fixture as import_synthetic_fixture, scopes_for


def synthetic_fixture(**kwargs):
    fixture = import_synthetic_fixture(**kwargs)
    # Prisene i disse syntetiske tilfellene endres bevisst. Ikke behold en
    # gammel enhetspris fra malen som da ville motsi de nye testbeløpene.
    for catalog in fixture["catalogs"]:
        for page in catalog["pages"]:
            for offer in page["unique_candidates"]:
                offer["unit_price"] = None
            page["raw"]["offers"] = copy.deepcopy(page["unique_candidates"])
    return fixture


class EmailPreviewV1Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(Path(__file__).with_name("candidate_fixture_20261202.json").read_text())

    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.db = connect(Path(temporary.name) / "preview.sqlite3")
        self.addCleanup(self.db.close)

    def preview(self, fixture, scope="fixture-only:coverage-unverified"):
        scopes = scopes_for(fixture, scope)
        import_fixture(self.db, fixture, scopes)
        return build_preview(fixture, self.db, scopes)

    def test_full_fixture_retains_every_row_and_known_sections(self):
        preview = self.preview(self.fixture)
        self.assertEqual(preview["stats"], {
            "total": 394,
            "section_counts": {"FAKTISKE TILBUD": 103, "PRISHISTORIKK": 237,
                               "KAMPANJER": 51, "MEDLEMSFORDELER": 3},
            "possible_duplicate_groups": 69, "historical_comparisons": 0,
        })
        self.assertEqual(len(preview["rows"]), 394)
        self.assertEqual(len({row["id"] for row in preview["rows"]}), 394)
        self.assertTrue(all(re.fullmatch(r"[0-9a-f]{64}", row["id"]) for row in preview["rows"]))
        self.assertTrue(all(row["history"] is None for row in preview["rows"]))
        self.assertTrue(any("Manglerud" in notice and "ikke bekreftet" in notice for notice in preview["notices"]))
        self.assertTrue(any("manuelt" in notice for notice in preview["notices"]))

    def test_section_category_and_numeric_order_combines_chains(self):
        rows = self.preview(self.fixture)["rows"]
        positions = [(SECTION_ORDER.index(row["section"]), CATEGORY_ORDER.index(row["category"])) for row in rows]
        self.assertEqual(positions, sorted(positions))
        for section in SECTION_ORDER:
            for category in CATEGORY_ORDER:
                values = []
                for row in rows:
                    if row["section"] != section or row["category"] != category:
                        continue
                    value = row["before_discount_pct"] if section == "FAKTISKE TILBUD" else None
                    if section == "KAMPANJER":
                        value = row["campaign_discount_pct"]
                        if value is None and row["multibuy"]:
                            value = row["multibuy"]["discount_pct"]
                    values.append(None if value is None else Decimal(value))
                known = [value for value in values if value is not None]
                self.assertEqual(known, sorted(known, reverse=True))
                if None in values:
                    self.assertTrue(all(value is None for value in values[len(known):]))

    def test_seven_multibuys_have_documented_separate_basket_savings(self):
        rows = self.preview(self.fixture)["rows"]
        multibuys = [row for row in rows if row["multibuy"] is not None]
        self.assertEqual(len(multibuys), 7)
        for row in multibuys:
            values = row["multibuy"]
            ordinary = values["quantity"] * values["single_ore"]
            self.assertEqual(values["saving_ore"], ordinary - values["total_ore"])
            expected = (Decimal(values["saving_ore"]) * 100 / ordinary).quantize(Decimal(".01"), rounding=ROUND_HALF_UP)
            self.assertEqual(Decimal(values["discount_pct"]), expected)
            self.assertEqual(row["section"], "KAMPANJER")
            self.assertIsNone(row["before_discount_pct"])
            self.assertIsNone(row["campaign_discount_pct"])
        sunsilk = next(row for row in multibuys if "Sunsilk" in row["name"])
        self.assertEqual(sunsilk["multibuy"], {"quantity": 2, "total_ore": 6000,
                         "single_ore": 5690, "saving_ore": 5380, "discount_pct": "47.28"})

    def test_fixed_bonus_membership_and_unknown_campaign_periods(self):
        rows = self.preview(self.fixture)["rows"]
        fixed = [row for row in rows if row["section"] == "MEDLEMSFORDELER"]
        self.assertEqual(len(fixed), 3)
        self.assertTrue(all(row["membership"] for row in fixed))
        self.assertTrue(all(row["campaign_discount_pct"] is None and row["multibuy"] is None for row in fixed))
        campaigns = [row for row in rows if row["section"] in ("KAMPANJER", "MEDLEMSFORDELER")]
        self.assertEqual(len(campaigns), 54)
        self.assertTrue(all(row["period"] is None for row in campaigns))

    def test_raw_unit_price_is_preserved_without_dilution_or_replacement(self):
        rows = self.preview(self.fixture)["rows"]
        row = next(row for row in rows if row["name"] == "TOMTEGLØGG" and row["source"] == "vision")
        self.assertEqual(row["package"], "500 ml")
        self.assertEqual(row["price_ore"], 1790)
        self.assertEqual(row["unit_price"], "11,93 pr. l")
        self.assertIn("unit_price_requires_review", row["review_reasons"])
        self.assertIn("pant", row["evidence"].casefold())

    def test_api_before_price_does_not_become_verified_discount_or_inherit_basis(self):
        fixture = synthetic_fixture()
        vision = fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]
        vision["price_basis"] = "kg"
        vision["package"] = None
        rows = self.preview(fixture)["rows"]
        api = next(row for row in rows if row["source"] == "api_unverified")
        image = next(row for row in rows if row["source"] == "vision")
        self.assertEqual(api["basis"], "unknown")
        self.assertEqual(api["before_ore"], 4490)
        self.assertIsNone(api["before_discount_pct"])
        self.assertEqual(api["history_status"], "ineligible")
        self.assertEqual(image["basis"], "kg")
        self.assertEqual(image["before_discount_pct"], "44.54")

    def test_history_uses_latest_ended_period_and_excludes_future(self):
        for args in (
            dict(catalog="older", price="40,00", valid_from="2026-11-09", valid_to="2026-11-15"),
            dict(catalog="latest-prior", price="30,00", valid_from="2026-11-16", valid_to="2026-11-22"),
            dict(catalog="future", price="20,00", valid_from="2026-12-07", valid_to="2026-12-12"),
        ):
            self.preview(synthetic_fixture(**args))
        preview = self.preview(synthetic_fixture(catalog="current", price="24,00", before=None))
        row = preview["rows"][0]
        self.assertEqual(row["section"], "PRISHISTORIKK")
        self.assertEqual(row["history_status"], "available")
        self.assertEqual(row["history"], {"previous_price_ore": 3000, "change_pct": "20.00"})
        self.assertEqual(preview["stats"]["historical_comparisons"], 1)

    def test_price_increase_has_negative_history_change(self):
        self.preview(synthetic_fixture(catalog="prior", price="30,00", valid_from="2026-11-16", valid_to="2026-11-22"))
        row = self.preview(synthetic_fixture(catalog="current", price="36,00", before=None))["rows"][0]
        self.assertEqual(row["history"], {"previous_price_ore": 3000, "change_pct": "-20.00"})

    def test_conflicting_quoted_unit_price_blocks_historical_claim(self):
        self.preview(synthetic_fixture(catalog="prior", price="30,00", valid_from="2026-11-16", valid_to="2026-11-22"))
        fixture = synthetic_fixture(catalog="current", price="24,00", before=None)
        fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]["unit_price"] = "999,00 pr. kg"
        row = self.preview(fixture)["rows"][0]
        self.assertIn("unit_price_requires_review", row["review_reasons"])
        self.assertEqual(row["history_status"], "review")
        self.assertIsNone(row["history"])

    def test_pending_current_source_review_blocks_history(self):
        self.preview(synthetic_fixture(catalog="prior", price="30,00", valid_from="2026-11-16", valid_to="2026-11-22"))
        fixture = synthetic_fixture(catalog="current", price="24,00", before=None)
        self.preview(fixture)
        source, product = self.db.execute("SELECT source_id,product_id FROM observations WHERE price_ore=2400").fetchone()
        self.db.execute("INSERT INTO identity_review(source_id,candidate_product_id,reason,status) VALUES(?,?,?,'pending')",
                        (source, product, "manual_check"))
        row = build_preview(fixture, self.db, scopes_for(fixture, "fixture-only:coverage-unverified"))["rows"][0]
        self.assertEqual(row["history_status"], "review")
        self.assertIsNone(row["history"])
        self.assertIn("manual_check", row["review_reasons"])

    def test_manual_category_and_permanent_ids_survive_preview(self):
        fixture = synthetic_fixture()
        first = self.preview(fixture)
        product_id = self.db.execute("SELECT id FROM products").fetchone()[0]
        self.db.execute("UPDATE products SET category='Øvrige varer' WHERE id=?", (product_id,))
        second = build_preview(fixture, self.db, scopes_for(fixture, "fixture-only:coverage-unverified"))
        self.assertEqual(second["rows"][0]["category"], "Øvrige varer")
        self.assertEqual(first["rows"][0]["id"], second["rows"][0]["id"])
        self.assertEqual(self.db.execute("SELECT id FROM products").fetchall(), [(product_id,)])

    def test_no_fixture_or_database_mutations_and_ids_are_repeatable(self):
        fixture = copy.deepcopy(self.fixture)
        scopes = scopes_for(fixture)
        import_fixture(self.db, fixture, scopes)
        original = copy.deepcopy(fixture)
        dump = list(self.db.iterdump())
        changes, transaction = self.db.total_changes, self.db.in_transaction
        first = build_preview(fixture, self.db, scopes)
        self.assertEqual(build_preview(fixture, self.db, scopes), first)
        self.assertEqual(fixture, original)
        self.assertEqual(list(self.db.iterdump()), dump)
        self.assertEqual((self.db.total_changes, self.db.in_transaction), (changes, transaction))

    def test_conditions_remain_raw_independent_list_and_source_text_is_unescaped(self):
        name = '<script>alert("test")</script> & kaffe'
        fixture = synthetic_fixture(name=name)
        vision = fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]
        vision["conditions"] = ["Kun for medlemmer", "+ pant"]
        rows = self.preview(fixture)["rows"]
        row = next(row for row in rows if row["source"] == "vision")
        self.assertEqual(row["name"], name)
        self.assertEqual(row["conditions"], ["Kun for medlemmer", "+ pant"])
        self.assertTrue(row["membership"])
        row["conditions"].append("new")
        self.assertEqual(vision["conditions"], ["Kun for medlemmer", "+ pant"])
        self.assertEqual(row["source_url"], fixture["catalogs"][0]["api_offers"][0]["catalog_url"])

    def test_ranged_single_price_does_not_create_multibuy_savings(self):
        fixture = synthetic_fixture()
        fixture["catalogs"][0]["api_offers"] = []
        vision = fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]
        vision.update(name="Coop brus", type="campaign", price="29,50", before_price=None,
                      discount="2 for 29,50", evidence="2 for 29,50 + pant. 1 stk 17,40–19,40", conditions="+ pant")
        row = self.preview(fixture)["rows"][0]
        self.assertEqual(row["price_ore"], 2950)
        self.assertIsNone(row["multibuy"])
        self.assertIsNone(row["campaign_discount_pct"])
        self.assertIn("pant", row["conditions"])

    def test_invalid_or_zero_price_is_unknown_and_never_filled_from_api(self):
        for price in ("2 for 30", "0"):
            with self.subTest(price=price):
                fixture = synthetic_fixture(catalog="invalid-" + price)
                fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]["price"] = price
                row = next(row for row in self.preview(fixture)["rows"] if row["source"] == "vision")
                self.assertIsNone(row["price_ore"])
                self.assertIsNone(row["before_discount_pct"])
                self.assertEqual(row["history_status"], "ineligible")

    def test_foreign_api_currency_is_preserved_and_not_an_ore_discount(self):
        fixture = synthetic_fixture()
        fixture["catalogs"][0]["api_offers"][0]["pricing"]["currency"] = "USD"
        row = next(row for row in self.preview(fixture)["rows"] if row["source"] == "api_unverified")
        self.assertEqual(row["currency"], "USD")
        self.assertIsNone(row["before_discount_pct"])
        self.assertIn("missing_or_unsupported_currency", row["review_reasons"])

    def test_decimal_half_up_rounding_is_explicit(self):
        fixture = synthetic_fixture(price="0,03", before="0,32")
        row = self.preview(fixture)["rows"][0]
        self.assertEqual(row["before_discount_pct"], "90.63")


if __name__ == "__main__":
    unittest.main()

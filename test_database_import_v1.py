"""Isolerte regresjonstester for import av lagrede kandidatdata."""

import copy
import json
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import tilbudsjeger_database_import_v1 as importer
from test_categories_20261202 import build
from test_quality_rules_20261202 import quality
from tilbudsjeger_database_v1 import open_database


FIXTURE_PATH = Path(__file__).with_name("candidate_fixture_20261202.json")


def synthetic_fixture(
    *,
    catalog="synthetic-1",
    name="VOSSAKORV",
    brand="Nordfjord",
    package="350 g",
    amount=350,
    unit="g",
    price="24,90",
    before="44,90",
    valid_from="2026-11-30",
    valid_through="2026-12-05",
):
    """Bygg ett syntetisk tilbud fra et faktisk entydig API/vision-par."""
    original = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
    row = next(
        row
        for row in quality(build(original))["rows"]
        if row["store"] == "REMA 1000"
        and row["source"] == "vision"
        and row.get("matched_api")
        and row["name"] == "VOSSAKORV"
    )
    vision = copy.deepcopy(row["details"])
    vision.update(
        name=name,
        brand=brand,
        package=package,
        price=price,
        before_price=before,
        evidence=f"Syntetisk testdata, {name}, {brand}, {package}, {price}",
    )
    api = copy.deepcopy(row["matched_api"])
    api.update(
        id=f"api-{catalog}",
        heading=name,
        catalog_id=catalog,
        catalog_url=f"https://squid-api.tjek.com/v2/catalogs/{catalog}",
    )
    api["quantity"]["unit"]["symbol"] = unit
    api["quantity"]["size"] = {"from": amount, "to": amount}
    api["pricing"] = {
        "price": float(Decimal(price.replace(",", "."))),
        "pre_price": None if before is None else float(Decimal(before.replace(",", "."))),
        "currency": "NOK",
    }
    for key, date, clock in (
        ("run_from", valid_from, time.min),
        ("run_till", valid_through, time(23, 59, 59)),
    ):
        local = datetime.combine(
            datetime.strptime(date, "%Y-%m-%d").date(),
            clock,
            tzinfo=ZoneInfo("Europe/Oslo"),
        )
        api[key] = local.astimezone(timezone.utc).isoformat()
    page = {
        "page": row["page"],
        "raw": {"offers": [copy.deepcopy(vision)], "unclear": []},
        "unique_candidates": [vision],
    }
    return {
        "mode": "dry-run",
        "region_assumption": "Syntetisk testomfang",
        "catalogs": [
            {
                "store": "REMA 1000",
                "catalog": catalog,
                "api_offers": [api],
                "pages": [page],
                "exact_duplicates": [],
            }
        ],
    }


def scopes_for(fixture, scope="coverage-unverified"):
    return {catalog["catalog"]: scope for catalog in fixture["catalogs"]}


class DatabaseImportV1Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "import-test.sqlite3"
        self.db = open_database(self.path)
        self.addCleanup(lambda: self.db.close())

    def import_data(self, fixture, scope="coverage-unverified"):
        return importer.import_fixture(self.db, fixture, scopes_for(fixture, scope))

    def test_saved_fixture_reimport_reopen_and_complete_raw_provenance(self):
        fixture = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))
        pristine = copy.deepcopy(fixture)
        report = self.import_data(fixture)
        self.assertEqual(report["rows"], 394)
        self.assertEqual(report["input_vision"], 320)
        self.assertEqual(report["input_api"], 147)
        self.assertEqual(report["observations"], 73)
        self.assertEqual(report["campaigns"], 54)
        self.assertGreater(report["review_pending"], 0)
        self.assertEqual(fixture, pristine)

        raw_values = {
            importer.canonical_json(json.loads(value))
            for (value,) in self.db.execute("SELECT raw_json FROM source_records")
        }
        expected = [fixture]
        for catalog in fixture["catalogs"]:
            expected.extend(catalog["api_offers"])
            expected.extend(catalog["pages"])
            for page in catalog["pages"]:
                expected.extend(page["unique_candidates"])
        self.assertTrue({importer.canonical_json(value) for value in expected} <= raw_values)
        orphaned = self.db.execute(
            "SELECT id FROM observations WHERE id NOT IN "
            "(SELECT observation_id FROM observation_sources)"
        ).fetchall()
        self.assertEqual(orphaned, [])
        self.assertEqual(self.import_data(fixture), report)
        self.db.commit()
        self.db.close()
        self.db = open_database(self.path)
        self.assertEqual(self.import_data(fixture), report)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(
            self.db.execute(
                "SELECT DISTINCT valid_from, valid_through FROM observations ORDER BY valid_through"
            ).fetchall(),
            [("2026-11-30", "2026-12-05"), ("2026-11-30", "2026-12-06")],
        )

    def test_explicit_scope_required_and_different_scopes_stay_separate(self):
        fixture = synthetic_fixture()
        with self.assertRaises(ValueError):
            importer.import_fixture(self.db, fixture, {})
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_records").fetchone(), (0,))
        self.import_data(fixture, "region-A")
        self.import_data(fixture, "region-B")
        self.assertEqual(self.db.execute("SELECT count(*) FROM stores").fetchone(), (2,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (2,))
        self.assertEqual(
            self.db.execute("SELECT DISTINCT scope FROM stores ORDER BY scope").fetchall(),
            [("region-A",), ("region-B",)],
        )

    def test_variant_brand_and_package_have_separate_identities(self):
        fixtures = [
            synthetic_fixture(catalog="base"),
            synthetic_fixture(catalog="variant", name="VOSSAKORV RØKT"),
            synthetic_fixture(catalog="brand", brand="Annet merke"),
            synthetic_fixture(catalog="size", package="500 g", amount=500),
        ]
        for fixture in fixtures:
            self.import_data(fixture)
        self.assertEqual(self.db.execute("SELECT count(*) FROM products").fetchone(), (4,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (4,))

    def test_unknown_brand_membership_basis_and_ambiguous_size_go_to_review(self):
        cases = [
            {"brand": None},
            {"conditions": ["Medlemspris"]},
            {"price_basis": "kg"},
            {"package": "350-500 g"},
            {"uncertain": True},
        ]
        for index, changes in enumerate(cases):
            with self.subTest(changes=changes):
                fixture = synthetic_fixture(catalog=f"ineligible-{index}")
                vision = fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]
                vision.update(changes)
                report = self.import_data(fixture)
                self.assertEqual(report["observations"], 0)
                self.assertGreater(report["review_pending"], 0)
                self.assertEqual(self.import_data(fixture), report)

    def test_equivalent_package_units_reuse_identity(self):
        self.import_data(synthetic_fixture(catalog="dl", package="3 dl", amount=3, unit="dl"))
        self.import_data(synthetic_fixture(catalog="ml", package="300 ml", amount=300, unit="ml"))
        self.assertEqual(self.db.execute("SELECT count(*) FROM products").fetchone(), (1,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (1,))
        self.assertGreaterEqual(
            self.db.execute("SELECT count(*) FROM observation_sources").fetchone()[0], 2
        )

    def test_category_change_preserves_product_and_existing_history(self):
        fixture = synthetic_fixture()
        self.import_data(fixture)
        product_id = self.db.execute("SELECT id FROM products").fetchone()[0]
        self.db.execute("UPDATE products SET category = ? WHERE id = ?", ("Øvrige varer", product_id))
        self.import_data(fixture)
        self.assertEqual(self.db.execute("SELECT id FROM products").fetchall(), [(product_id,)])
        self.assertEqual(self.db.execute("SELECT product_id FROM observations").fetchall(), [(product_id,)])

    def test_period_dates_follow_oslo_in_winter_and_summer(self):
        self.import_data(synthetic_fixture(catalog="winter"))
        self.import_data(
            synthetic_fixture(catalog="summer", valid_from="2027-06-07", valid_through="2027-06-12")
        )
        self.assertEqual(
            self.db.execute(
                "SELECT valid_from, valid_through FROM observations ORDER BY valid_from"
            ).fetchall(),
            [("2026-11-30", "2026-12-05"), ("2027-06-07", "2027-06-12")],
        )

    def test_history_excludes_same_period_overlap_and_future(self):
        for args in (
            {"catalog": "prior", "price": "30,00", "valid_from": "2026-11-23", "valid_through": "2026-11-29"},
            {"catalog": "current", "price": "24,00"},
            {"catalog": "future", "price": "20,00", "valid_from": "2026-12-07", "valid_through": "2026-12-12"},
        ):
            self.import_data(synthetic_fixture(**args))
        current_id = self.db.execute(
            "SELECT id FROM observations WHERE valid_from = '2026-11-30' AND price_ore = 2400"
        ).fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [3000])
        self.import_data(synthetic_fixture(
            catalog="overlap", price="23,00", valid_from="2026-11-29", valid_through="2026-12-01"
        ))
        # Sluttdato er inklusiv, så overlappingen gjør også den gamle prisen usikker.
        self.assertEqual(importer.historical_prices(self.db, current_id), [])
        with self.assertRaises(ValueError):
            importer.historical_prices(self.db, 999999)

    def test_conflicting_prices_keep_both_sources_and_exclude_history(self):
        for args in (
            {"catalog": "conflict-a", "price": "30,00", "valid_from": "2026-11-23", "valid_through": "2026-11-29"},
            {"catalog": "conflict-b", "price": "31,00", "valid_from": "2026-11-23", "valid_through": "2026-11-29"},
            {"catalog": "current", "price": "24,00"},
        ):
            self.import_data(synthetic_fixture(**args))
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (3,))
        self.assertGreaterEqual(
            self.db.execute("SELECT count(DISTINCT source_record_id) FROM identity_review").fetchone()[0], 2
        )
        current_id = self.db.execute("SELECT id FROM observations WHERE price_ore = 2400").fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [])

    def test_conflicting_before_prices_are_preserved_and_reviewed(self):
        first = synthetic_fixture(catalog="before-a", before="44,90")
        second = synthetic_fixture(catalog="before-b", before="49,90")
        self.import_data(first)
        report = self.import_data(second)
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (2,))
        self.assertEqual(
            self.db.execute("SELECT before_price_ore FROM observations ORDER BY before_price_ore").fetchall(),
            [(4490,), (4990,)],
        )
        self.assertGreaterEqual(report["review_pending"], 2)
        self.assertEqual(self.import_data(second), report)

    def test_failure_rolls_back_import_and_preserves_callers_transaction(self):
        fixture = synthetic_fixture(catalog="rollback-one")
        other = synthetic_fixture(catalog="rollback-two", name="VOSSAKORV RØKT")
        catalog = fixture["catalogs"][0]
        other_catalog = other["catalogs"][0]
        catalog["api_offers"].extend(other_catalog["api_offers"])
        page = catalog["pages"][0]
        other_page = other_catalog["pages"][0]
        page["raw"]["offers"].extend(other_page["raw"]["offers"])
        page["unique_candidates"].extend(other_page["unique_candidates"])
        self.db.execute("INSERT INTO products(display_name) VALUES ('Brukerens ucommittede endring')")
        original = importer._store_observation
        calls = 0

        def fail_on_second(*args, **kwargs):
            nonlocal calls
            calls += 1
            if calls == 2:
                raise RuntimeError("Syntetisk importfeil")
            return original(*args, **kwargs)

        with patch.object(importer, "_store_observation", side_effect=fail_on_second):
            with self.assertRaisesRegex(RuntimeError, "Syntetisk importfeil"):
                self.import_data(fixture)
        self.assertTrue(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (0,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_records").fetchone(), (0,))
        self.assertEqual(
            self.db.execute("SELECT display_name FROM products").fetchall(),
            [("Brukerens ucommittede endring",)],
        )
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM products").fetchone(), (0,))

    def test_success_preserves_callers_transaction(self):
        self.db.execute("INSERT INTO products(display_name) VALUES ('Brukerens endring')")
        self.import_data(synthetic_fixture())
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM products").fetchone(), (0,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_records").fetchone(), (0,))

    def test_conflict_reviews_do_not_cross_scopes(self):
        fixture = synthetic_fixture(catalog="shared")
        self.import_data(fixture, "region-A")
        self.import_data(fixture, "region-B")
        self.import_data(synthetic_fixture(catalog="conflict", price="25,90"), "region-A")
        self.import_data(synthetic_fixture(
            catalog="next", price="20,00", valid_from="2026-12-07", valid_through="2026-12-12"
        ), "region-B")
        current_id = self.db.execute("""
            SELECT o.id FROM observations o JOIN stores s ON o.store_id = s.id
            WHERE s.scope = 'region-B' AND o.valid_from = '2026-12-07'
        """).fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [2490])

    def test_campaigns_are_preserved_per_scope(self):
        fixture = synthetic_fixture()
        vision = fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]
        vision.update(type="campaign", price=None, before_price=None, discount="-40%")
        self.import_data(fixture, "region-A")
        report = self.import_data(fixture, "region-B")
        self.assertEqual(report["campaigns"], 2)
        self.assertEqual(self.import_data(fixture, "region-B"), report)

    def test_exact_duplicate_campaign_keeps_raw_sources_and_one_campaign(self):
        fixture = synthetic_fixture()
        catalog = fixture["catalogs"][0]
        catalog["api_offers"] = []
        page = catalog["pages"][0]
        vision = page["unique_candidates"][0]
        vision.update(type="campaign", price=None, before_price=None, discount="-40%")
        page["unique_candidates"].append(copy.deepcopy(vision))
        page["raw"]["offers"] = copy.deepcopy(page["unique_candidates"])
        report = self.import_data(fixture)
        self.assertEqual(report["rows"], 1)
        self.assertEqual(report["campaigns"], 1)
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM source_records WHERE source = 'vision'"
        ).fetchone()[0], 2)
        self.assertEqual(self.import_data(fixture), report)

    def test_conditions_in_evidence_and_fractional_mismatch_require_review(self):
        member = synthetic_fixture(catalog="evidence-member")
        vision = member["catalogs"][0]["pages"][0]["unique_candidates"][0]
        vision["evidence"] = "Kun for medlemmer, medlemspris"
        self.assertEqual(self.import_data(member)["observations"], 0)
        mismatch = synthetic_fixture(
            catalog="fraction", package="0.00005 kg", amount="0.00005", unit="g"
        )
        self.assertEqual(self.import_data(mismatch)["observations"], 0)
        missing_zone = synthetic_fixture(catalog="missing-zone")
        missing_zone["catalogs"][0]["api_offers"][0]["run_from"] = "2026-11-30T00:00:00"
        self.assertEqual(self.import_data(missing_zone)["observations"], 0)

    def test_concurrent_import_keeps_counts_consistent(self):
        fixture = synthetic_fixture()

        def run_import():
            with closing(open_database(self.path)) as db:
                return importer.import_fixture(db, fixture, scopes_for(fixture))

        with ThreadPoolExecutor(max_workers=2) as executor:
            reports = list(executor.map(lambda _: run_import(), range(2)))
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(reports[0]["observations"], 1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_canonical_json_and_decimal_package_normalization(self):
        self.assertEqual(
            importer.canonical_json({"b": 2, "a": {"d": 4, "c": 3}}),
            importer.canonical_json({"a": {"c": 3, "d": 4}, "b": 2}),
        )
        with self.assertRaises(ValueError):
            importer.canonical_json({"price": float("nan")})
        for value, expected in (
            ("3 dl", ("300", "ml")),
            ("300 ml", ("300", "ml")),
            ("0,35 kg", ("350", "g")),
            ("0.00005 kg", ("0.05", "g")),
            ("0.001 g", ("0.001", "g")),
            ("2 x 250 g", None),
            ("350-500 g", None),
            (None, None),
            ("0 g", None),
        ):
            with self.subTest(package=value):
                self.assertEqual(importer.normalize_package(value), expected)


if __name__ == "__main__":
    unittest.main()

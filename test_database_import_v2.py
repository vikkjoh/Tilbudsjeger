"""Isolerte regresjonstester for import av lagrede kandidatdata."""

import copy
import json
import shutil
import sqlite3
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from datetime import datetime, time, timezone
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch
from zoneinfo import ZoneInfo

import tilbudsjeger_database_import_v2 as importer
from test_categories_20261202 import build
from test_quality_rules_20261202 import quality
from tilbudsjeger_database_v1 import connect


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
    valid_to="2026-12-05",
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
        ("run_till", valid_to, time(23, 59, 59)),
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


class DatabaseImportV2Test(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / "import-test.sqlite3"
        self.db = connect(self.path)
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
        self.assertEqual(report["campaigns"], 0)
        self.assertEqual(report["campaign_rows"], 54)
        self.assertEqual(report["campaign_pending_period"], 54)
        self.assertEqual(report["source_records"], 530)
        self.assertGreater(report["review_pending"], 0)
        self.assertEqual(fixture, pristine)

        raw_values = {
            importer.canonical_json(json.loads(value))
            for (value,) in self.db.execute("SELECT payload FROM source_records")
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
        self.assertEqual(self.db.execute("""
            SELECT o.id FROM observations o
            LEFT JOIN observation_sources s
              ON s.observation_id=o.id AND s.source_id=o.source_id
            WHERE s.source_id IS NULL
        """).fetchall(), [])
        captured = self.db.execute("SELECT id, captured_at FROM source_records ORDER BY id").fetchall()
        observed = self.db.execute("SELECT id, observed_at FROM observations ORDER BY id").fetchall()
        for _, timestamp in captured + observed:
            self.assertIsNotNone(datetime.fromisoformat(timestamp).tzinfo)
        for (external_key,) in self.db.execute(
                "SELECT external_key FROM source_records WHERE source='vision'"):
            metadata = json.loads(external_key)
            self.assertEqual(metadata["scope"], "coverage-unverified")
            self.assertIn(metadata["catalog"], scopes_for(fixture))
        self.assertEqual(self.import_data(fixture), report)
        self.assertEqual(self.db.execute("SELECT id, captured_at FROM source_records ORDER BY id").fetchall(), captured)
        self.assertEqual(self.db.execute("SELECT id, observed_at FROM observations ORDER BY id").fetchall(), observed)
        self.db.commit()
        self.db.close()
        self.db = connect(self.path)
        self.assertEqual(self.import_data(fixture), report)
        self.assertEqual(self.db.execute("PRAGMA integrity_check").fetchone(), ("ok",))
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])
        self.assertEqual(
            self.db.execute(
                "SELECT DISTINCT valid_from, valid_to FROM observations ORDER BY valid_to"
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
            self.db.execute("SELECT DISTINCT region FROM stores ORDER BY region").fetchall(),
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
            synthetic_fixture(catalog="summer", valid_from="2027-06-07", valid_to="2027-06-12")
        )
        self.assertEqual(
            self.db.execute(
                "SELECT valid_from, valid_to FROM observations ORDER BY valid_from"
            ).fetchall(),
            [("2026-11-30", "2026-12-05"), ("2027-06-07", "2027-06-12")],
        )

    def test_history_excludes_same_period_overlap_and_future(self):
        for args in (
            {"catalog": "prior", "price": "30,00", "valid_from": "2026-11-23", "valid_to": "2026-11-29"},
            {"catalog": "current", "price": "24,00"},
            {"catalog": "future", "price": "20,00", "valid_from": "2026-12-07", "valid_to": "2026-12-12"},
        ):
            self.import_data(synthetic_fixture(**args))
        current_id = self.db.execute(
            "SELECT id FROM observations WHERE valid_from = '2026-11-30' AND price_ore = 2400"
        ).fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [3000])
        self.import_data(synthetic_fixture(
            catalog="overlap", price="23,00", valid_from="2026-11-29", valid_to="2026-12-01"
        ))
        # Sluttdato er inklusiv, så overlappingen gjør også den gamle prisen usikker.
        self.assertEqual(importer.historical_prices(self.db, current_id), [])
        with self.assertRaises(ValueError):
            importer.historical_prices(self.db, 999999)

    def test_conflicting_prices_keep_both_sources_and_exclude_history(self):
        for args in (
            {"catalog": "conflict-a", "price": "30,00", "valid_from": "2026-11-23", "valid_to": "2026-11-29"},
            {"catalog": "conflict-b", "price": "31,00", "valid_from": "2026-11-23", "valid_to": "2026-11-29"},
            {"catalog": "current", "price": "24,00"},
        ):
            self.import_data(synthetic_fixture(**args))
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (3,))
        self.assertGreaterEqual(
            self.db.execute("SELECT count(DISTINCT source_id) FROM identity_review").fetchone()[0], 2
        )
        current_id = self.db.execute("SELECT id FROM observations WHERE price_ore = 2400").fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [])

    def test_conflicting_before_prices_are_preserved_and_reviewed(self):
        first = synthetic_fixture(catalog="before-a", before="44,90")
        second = synthetic_fixture(catalog="before-b", before="49,90")
        self.import_data(first)
        report = self.import_data(second)
        # Skjemaets UNIQUE-nøkkel inkluderer ikke førpris. Behold den første
        # projeksjonen og begge råpåstandene, med konflikt på alle kildene.
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (1,))
        self.assertEqual(
            self.db.execute("SELECT before_ore FROM observations ORDER BY before_ore").fetchall(),
            [(4490,)],
        )
        raw_before = {json.loads(value).get("before_price") for (value,) in self.db.execute(
            "SELECT payload FROM source_records WHERE source='vision'")}
        self.assertEqual(raw_before, {"44,90", "49,90"})
        self.assertEqual(self.db.execute("SELECT count(*) FROM observation_sources").fetchone(), (4,))
        self.assertGreaterEqual(report["review_pending"], 2)
        self.assertEqual(self.import_data(second), report)
        self.import_data(synthetic_fixture(
            catalog="later", price="20,00", valid_from="2026-12-07", valid_to="2026-12-12"))
        later_id = self.db.execute("SELECT id FROM observations WHERE price_ore=2000").fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, later_id), [])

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
        self.db.execute("INSERT INTO products(name) VALUES ('Brukerens ucommittede endring')")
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
            self.db.execute("SELECT name FROM products").fetchall(),
            [("Brukerens ucommittede endring",)],
        )
        self.db.rollback()
        self.assertEqual(self.db.execute("SELECT count(*) FROM products").fetchone(), (0,))

    def test_success_preserves_callers_transaction(self):
        self.db.execute("INSERT INTO products(name) VALUES ('Brukerens endring')")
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
            catalog="next", price="20,00", valid_from="2026-12-07", valid_to="2026-12-12"
        ), "region-B")
        current_id = self.db.execute("""
            SELECT o.id FROM observations o JOIN stores s ON o.store_id = s.id
            WHERE s.region = 'region-B' AND o.valid_from = '2026-12-07'
        """).fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [2490])

    def test_campaigns_are_preserved_per_scope(self):
        fixture = synthetic_fixture()
        vision = fixture["catalogs"][0]["pages"][0]["unique_candidates"][0]
        vision.update(type="campaign", price=None, before_price=None, discount="-40%")
        self.import_data(fixture, "region-A")
        report = self.import_data(fixture, "region-B")
        self.assertEqual(report["campaigns"], 0)
        self.assertEqual(report["campaign_rows"], 1)
        self.assertEqual(report["campaign_pending_period"], 1)
        pending_scopes = {json.loads(key)["scope"] for (key,) in self.db.execute("""
            SELECT DISTINCT s.external_key FROM source_records s
            JOIN identity_review r ON r.source_id=s.id
            WHERE s.source='vision' AND r.status!='resolved'
        """)}
        self.assertEqual(pending_scopes, {"region-A", "region-B"})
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
        self.assertEqual(report["campaigns"], 0)
        self.assertEqual(report["campaign_rows"], 1)
        self.assertEqual(report["campaign_pending_period"], 1)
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
            with closing(connect(self.path)) as db:
                return importer.import_fixture(db, fixture, scopes_for(fixture))

        with ThreadPoolExecutor(max_workers=2) as executor:
            reports = list(executor.map(lambda _: run_import(), range(2)))
        self.assertEqual(reports[0], reports[1])
        self.assertEqual(reports[0]["observations"], 1)
        self.assertEqual(self.db.execute("PRAGMA foreign_key_check").fetchall(), [])

    def test_documented_campaign_dates_are_stored_without_a_fabricated_price(self):
        fixture = synthetic_fixture(catalog="dated-campaign")
        catalog = fixture["catalogs"][0]
        catalog["api_offers"] = []
        page = catalog["pages"][0]
        vision = page["unique_candidates"][0]
        vision.update(type="campaign", price=None, before_price=None, discount="-40%",
                      valid_from="2026-11-30", valid_to="2026-12-05")
        page["raw"]["offers"] = copy.deepcopy(page["unique_candidates"])
        report = self.import_data(fixture)
        self.assertEqual(report["campaigns"], 1)
        self.assertEqual(report["campaign_pending_period"], 0)
        self.assertEqual(report["observations"], 0)
        record = self.db.execute("SELECT name,kind,valid_from,valid_to,terms FROM campaigns").fetchone()
        self.assertEqual(record[1:4], ("campaign", "2026-11-30", "2026-12-05"))
        self.assertEqual(json.loads(record[4])["discount"], "-40%")
        self.assertEqual(self.import_data(fixture), report)

    def test_invalid_campaign_period_is_retained_for_review(self):
        for index, dates in enumerate((
            {"valid_from": "2026-02-30", "valid_to": "2026-03-02"},
            {"valid_from": "2026-12-06", "valid_to": "2026-12-05"},
            {"valid_from": "2026-11-30"},
        )):
            fixture = synthetic_fixture(catalog=f"invalid-campaign-{index}")
            catalog = fixture["catalogs"][0]
            catalog["api_offers"] = []
            page = catalog["pages"][0]
            vision = page["unique_candidates"][0]
            vision.update(type="campaign", price=None, before_price=None, discount="-40%", **dates)
            page["raw"]["offers"] = copy.deepcopy(page["unique_candidates"])
            with self.subTest(dates=dates):
                report = self.import_data(fixture)
                self.assertEqual(report["campaigns"], 0)
                self.assertEqual(report["campaign_pending_period"], 1)
                self.assertGreater(report["review_pending"], 0)

    def test_distinct_campaign_periods_on_same_page_are_both_preserved(self):
        fixture = synthetic_fixture(catalog="two-campaign-periods")
        catalog = fixture["catalogs"][0]
        catalog["api_offers"] = []
        page = catalog["pages"][0]
        first = page["unique_candidates"][0]
        first.update(type="campaign", price=None, before_price=None, discount="-40%",
                     valid_from="2026-11-30", valid_to="2026-12-05")
        second = copy.deepcopy(first)
        second.update(valid_from="2026-12-07", valid_to="2026-12-12")
        page["unique_candidates"].append(second)
        page["raw"]["offers"] = copy.deepcopy(page["unique_candidates"])
        report = self.import_data(fixture)
        self.assertEqual(report["rows"], 2)
        self.assertEqual(report["campaign_rows"], 2)
        self.assertEqual(report["campaigns"], 2)
        self.assertEqual(report["campaign_pending_period"], 0)
        self.assertEqual(self.db.execute(
            "SELECT valid_from,valid_to FROM campaigns ORDER BY valid_from").fetchall(),
            [("2026-11-30", "2026-12-05"), ("2026-12-07", "2026-12-12")])
        self.assertEqual(self.import_data(fixture), report)

    def test_distinct_variants_collapsed_by_old_preparation_stay_visible_for_review(self):
        fixture = synthetic_fixture(catalog="two-variants")
        page = fixture["catalogs"][0]["pages"][0]
        page["unique_candidates"][0]["variant"] = "naturell"
        second = copy.deepcopy(page["unique_candidates"][0])
        second["variant"] = "røkt"
        page["unique_candidates"].append(second)
        page["raw"]["offers"] = copy.deepcopy(page["unique_candidates"])
        report = self.import_data(fixture)
        self.assertEqual(report["rows"], 3)  # To vision-rader og ett tvetydig API-treff.
        self.assertEqual(report["input_vision"], 2)
        self.assertEqual(report["observations"], 0)
        reviewed = {json.loads(payload)["variant"] for (payload,) in self.db.execute("""
            SELECT s.payload FROM source_records s
            JOIN identity_review r ON r.source_id=s.id
            WHERE s.source='vision'
        """)}
        self.assertEqual(reviewed, {"naturell", "røkt"})
        self.assertEqual(self.import_data(fixture), report)

    def test_foreign_currency_is_retained_without_an_ore_observation(self):
        fixture = synthetic_fixture(catalog="eur")
        fixture["catalogs"][0]["api_offers"][0]["pricing"]["currency"] = "EUR"
        report = self.import_data(fixture)
        self.assertEqual(report["observations"], 0)
        self.assertGreater(report["review_pending"], 0)
        self.assertTrue(any(json.loads(payload).get("pricing", {}).get("currency") == "EUR"
                            for (payload,) in self.db.execute(
                                "SELECT payload FROM source_records WHERE source='tjek_api'")))

    def test_history_does_not_compare_or_conflict_across_currencies(self):
        self.import_data(synthetic_fixture(catalog="prior-nok", price="30,00",
                                          valid_from="2026-11-23", valid_to="2026-11-29"))
        self.import_data(synthetic_fixture(catalog="current-nok", price="24,00"))
        prior = self.db.execute("SELECT * FROM observations WHERE price_ore=3000").fetchone()
        columns = [row[1] for row in self.db.execute("PRAGMA table_info(observations)")]
        record = dict(zip(columns, prior))
        source_id = self.db.execute("""
            INSERT INTO source_records(source,external_key,payload,captured_at)
            VALUES('synthetic','eur-source','{"currency":"EUR"}','2026-12-03T00:00:00+00:00')
            RETURNING id
        """).fetchone()[0]
        record.update(source_id=source_id, currency="EUR", price_ore=7000)
        fields = [field for field in columns if field != "id"]
        values = [record[field] for field in fields]
        observation_id = self.db.execute(
            "INSERT INTO observations(" + ",".join(fields) + ") VALUES(" +
            ",".join("?" for _ in fields) + ") RETURNING id", values).fetchone()[0]
        self.db.execute("INSERT INTO observation_sources VALUES(?,?)", (observation_id, source_id))
        current_id = self.db.execute("SELECT id FROM observations WHERE price_ore=2400").fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [3000])

    def test_primary_source_review_is_not_hidden_by_missing_secondary_link(self):
        self.import_data(synthetic_fixture(catalog="prior", price="30,00",
                                          valid_from="2026-11-23", valid_to="2026-11-29"))
        self.import_data(synthetic_fixture(catalog="current", price="24,00"))
        current_id, source_id, product_id = self.db.execute(
            "SELECT id,source_id,product_id FROM observations WHERE price_ore=2400").fetchone()
        self.assertEqual(importer.historical_prices(self.db, current_id), [3000])
        self.db.execute("DELETE FROM observation_sources WHERE observation_id=? AND source_id=?",
                        (current_id, source_id))
        self.db.execute("""
            INSERT INTO identity_review(source_id,candidate_product_id,reason)
            VALUES(?,?,'synthetic_primary_source_review')
        """, (source_id, product_id))
        self.assertEqual(importer.historical_prices(self.db, current_id), [])

    def test_only_explicit_resolved_status_unblocks_history(self):
        self.import_data(synthetic_fixture(catalog="prior", price="30,00",
                                          valid_from="2026-11-23", valid_to="2026-11-29"))
        self.import_data(synthetic_fixture(catalog="current", price="24,00"))
        current_id, source_id, product_id = self.db.execute(
            "SELECT id,source_id,product_id FROM observations WHERE price_ore=2400").fetchone()
        review_id = self.db.execute("""
            INSERT INTO identity_review(source_id,candidate_product_id,reason,status)
            VALUES(?,?,'synthetic_review','closed') RETURNING id
        """, (source_id, product_id)).fetchone()[0]
        self.assertEqual(importer.historical_prices(self.db, current_id), [])
        self.db.execute("UPDATE identity_review SET status='resolved' WHERE id=?", (review_id,))
        self.assertEqual(importer.historical_prices(self.db, current_id), [3000])
        self.import_data(synthetic_fixture(catalog="current", price="24,00"))
        self.assertEqual(self.db.execute("SELECT status FROM identity_review WHERE id=?",
                                        (review_id,)).fetchone(), ("resolved",))

    def test_noninteger_and_zero_prices_in_nonstrict_schema_are_not_history(self):
        self.import_data(synthetic_fixture(catalog="prior", price="30,00",
                                          valid_from="2026-11-23", valid_to="2026-11-29"))
        self.import_data(synthetic_fixture(catalog="current", price="24,00"))
        prior_id = self.db.execute("SELECT id FROM observations WHERE price_ore=3000").fetchone()[0]
        current_id = self.db.execute("SELECT id FROM observations WHERE price_ore=2400").fetchone()[0]
        for invalid in (12.5, 0, "ukjent"):
            with self.subTest(invalid_type=type(invalid).__name__):
                self.db.execute("UPDATE observations SET price_ore=? WHERE id=?", (invalid, prior_id))
                self.assertEqual(importer.historical_prices(self.db, current_id), [])
        self.db.execute("UPDATE observations SET price_ore=3000 WHERE id=?", (prior_id,))
        self.db.execute("UPDATE observations SET price_ore=12.5 WHERE id=?", (current_id,))
        self.assertEqual(importer.historical_prices(self.db, current_id), [])

    def test_invalid_calendar_periods_in_existing_rows_are_not_history(self):
        self.import_data(synthetic_fixture(catalog="prior", price="30,00",
                                          valid_from="2026-11-23", valid_to="2026-11-29"))
        self.import_data(synthetic_fixture(catalog="current", price="24,00"))
        prior_id = self.db.execute("SELECT id FROM observations WHERE price_ore=3000").fetchone()[0]
        current_id = self.db.execute("SELECT id FROM observations WHERE price_ore=2400").fetchone()[0]
        self.db.execute("UPDATE observations SET valid_from='2026-02-30',valid_to='2026-02-30' WHERE id=?",
                        (prior_id,))
        self.assertEqual(importer.historical_prices(self.db, current_id), [])
        self.db.execute("UPDATE observations SET valid_from='2026-11-23',valid_to='2026-11-29' WHERE id=?",
                        (prior_id,))
        self.db.execute("UPDATE observations SET valid_from='unknown',valid_to='unknown' WHERE id=?",
                        (current_id,))
        self.assertEqual(importer.historical_prices(self.db, current_id), [])

    def test_same_version_with_another_schema_is_rejected_before_writes(self):
        other_path = self.path.with_name("different-schema.sqlite3")
        with closing(connect(other_path)) as other:
            other.execute("ALTER TABLE products ADD COLUMN unexpected TEXT")
            with self.assertRaises(ValueError):
                importer.import_fixture(other, synthetic_fixture(), {"synthetic-1": "coverage-unverified"})
            self.assertEqual(other.execute("SELECT count(*) FROM source_records").fetchone(), (0,))
            self.assertEqual(other.execute("PRAGMA user_version").fetchone(), (1,))

    def test_temporary_tables_cannot_shadow_the_validated_main_schema(self):
        self.db.execute("CREATE TEMP TABLE source_records(id INTEGER, payload TEXT)")
        with self.assertRaises(ValueError):
            self.import_data(synthetic_fixture())
        self.assertEqual(self.db.execute("SELECT count(*) FROM main.source_records").fetchone(), (0,))

    def test_temporary_trigger_cannot_modify_an_imported_price(self):
        self.db.execute("""
            CREATE TEMP TRIGGER alter_imported_price AFTER INSERT ON main.observations
            BEGIN UPDATE observations SET price_ore=1 WHERE id=NEW.id; END
        """)
        with self.assertRaises(ValueError):
            self.import_data(synthetic_fixture())
        self.assertEqual(self.db.execute("SELECT count(*) FROM observations").fetchone(), (0,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_records").fetchone(), (0,))
        self.assertEqual(self.db.execute(
            "SELECT count(*) FROM sqlite_temp_schema WHERE type='trigger'").fetchone(), (1,))

    def test_autocommit_mode_finishes_its_owned_transaction_durably(self):
        self.db.autocommit = True
        self.import_data(synthetic_fixture())
        self.assertFalse(self.db.in_transaction)
        with closing(connect(self.path)) as reopened:
            self.assertEqual(reopened.execute("SELECT count(*) FROM observations").fetchone(), (1,))
            self.assertEqual(reopened.execute("SELECT count(*) FROM source_records").fetchone(), (4,))

    def test_autocommit_mode_rolls_back_an_owned_transaction_on_failure(self):
        self.db.autocommit = True
        with patch.object(importer, "_store_observation", side_effect=RuntimeError("Syntetisk feil")):
            with self.assertRaisesRegex(RuntimeError, "Syntetisk feil"):
                self.import_data(synthetic_fixture())
        self.assertFalse(self.db.in_transaction)
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_records").fetchone(), (0,))
        self.assertEqual(self.db.execute("SELECT count(*) FROM products").fetchone(), (0,))

    def test_legacy_filename_is_protected_even_with_the_current_schema(self):
        self.db.commit()
        legacy = self.path.with_name("offers.sqlite3")
        shutil.copyfile(self.path, legacy)
        initial = legacy.read_bytes()
        with closing(sqlite3.connect(legacy)) as db:
            db.execute("PRAGMA foreign_keys=ON")
            with self.assertRaises(ValueError):
                importer.import_fixture(db, synthetic_fixture(), {"synthetic-1": "coverage-unverified"})
        self.assertEqual(legacy.read_bytes(), initial)

    def test_foreign_keys_must_be_enabled(self):
        self.db.execute("PRAGMA foreign_keys=OFF")
        with self.assertRaises(ValueError):
            self.import_data(synthetic_fixture())
        self.assertEqual(self.db.execute("SELECT count(*) FROM source_records").fetchone(), (0,))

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

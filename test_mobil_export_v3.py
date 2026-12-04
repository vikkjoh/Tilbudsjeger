import copy
import json
import unittest

from tilbudsjeger_mobil_export_v3 import DEFAULT_PAGE_REVIEW, build_page_offers


class PageTwoOffers(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(DEFAULT_PAGE_REVIEW.with_name('candidate_fixture_20261202.json').read_text())
        cls.review = json.loads(DEFAULT_PAGE_REVIEW.read_text())

    def test_four_advertised_groups_from_five_source_rows(self):
        chocolate, citrus, juice, margarine = build_page_offers(self.fixture, '2026-12-04', self.review)
        self.assertEqual((chocolate['priceOre'], chocolate['beforePriceText']), (2990, '46,90–49,90 kr'))
        self.assertIsNone(chocolate['beforeOre'])
        self.assertEqual((citrus['priceOre'], citrus['beforeOre'], citrus['basis']), (1990, 3990, 'kg'))
        self.assertTrue(juice['memberRequired'] and margarine['memberRequired'])
        self.assertEqual(juice['campaignDiscountPct'], 30)
        self.assertIsNone(juice['priceOre'])
        self.assertEqual(margarine['priceOre'], 2500)
        self.assertIsNone(margarine['beforeOre'])
        self.assertIn('32,90/36,90', margarine['nonMemberPriceText'])

    def test_missing_group_is_reported(self):
        incomplete = copy.deepcopy(self.review)
        incomplete['offers'].pop()
        with self.assertRaisesRegex(ValueError, 'mangler tilbud'):
            build_page_offers(self.fixture, '2026-12-04', incomplete)

    def test_offer_period_ends_on_sunday(self):
        self.assertEqual(len(build_page_offers(self.fixture, '2026-12-06', self.review)), 4)
        self.assertEqual(build_page_offers(self.fixture, '2026-12-07', self.review), [])

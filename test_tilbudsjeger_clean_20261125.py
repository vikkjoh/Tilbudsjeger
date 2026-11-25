import unittest
from unittest.mock import patch

import tilbudsjeger_clean_20261125 as app


class PaginationTests(unittest.TestCase):
    @patch.object(app, "get_json")
    def test_fetches_second_page_and_stops_on_short_page(self, get_json):
        first_page = [{"id": f"offer-{i}"} for i in range(100)]
        second_page = [{"id": f"offer-{i}"} for i in range(100, 123)]
        get_json.side_effect = [first_page, second_page]

        result = app.fetch_all_raw_offers("REMA 1000", "dealer", limit=100)

        self.assertEqual(len(result), 123)
        self.assertEqual(get_json.call_count, 2)
        self.assertIn("offset=0", get_json.call_args_list[0].args[0])
        self.assertIn("offset=100", get_json.call_args_list[1].args[0])

    @patch.object(app, "get_json")
    def test_removes_duplicate_ids(self, get_json):
        repeated_page = [{"id": f"offer-{i}"} for i in range(100)]
        get_json.side_effect = [repeated_page, repeated_page]

        result = app.fetch_all_raw_offers("Extra", "dealer", limit=100)

        self.assertEqual(len(result), 100)
        self.assertEqual(get_json.call_count, 2)

    @patch.object(app, "get_json")
    def test_empty_first_page_returns_empty_list(self, get_json):
        get_json.return_value = []
        self.assertEqual(app.fetch_all_raw_offers("Extra", "dealer"), [])
        self.assertEqual(get_json.call_count, 1)

    @patch.object(app, "get_json")
    def test_rejects_unexpected_response(self, get_json):
        get_json.return_value = {"items": []}
        with self.assertRaises(RuntimeError):
            app.fetch_all_raw_offers("Extra", "dealer")


class ParsingTests(unittest.TestCase):
    def test_extracts_before_price_interval(self):
        self.assertEqual(
            app.extract_before_price_range("Førpris 46,90-49,90."),
            (46.9, 49.9),
        )

    def test_extracts_single_before_price(self):
        self.assertEqual(
            app.extract_before_price_range("Førpris: 39,90"),
            (39.9, 39.9),
        )

    def test_no_before_price_returns_none(self):
        self.assertEqual(app.extract_before_price_range("Vanlig tilbud"), (None, None))


if __name__ == "__main__":
    unittest.main(verbosity=2)

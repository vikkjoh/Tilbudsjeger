"""Komplett innhold, trygg formatering og nye mål for e-postforhåndsvisning."""

import copy
import json
import tempfile
import unittest
from contextlib import closing
from html.parser import HTMLParser
from pathlib import Path

from tilbudsjeger_database_import_v2 import import_fixture
from tilbudsjeger_database_v1 import connect
from tilbudsjeger_email_preview_v1 import build_preview
from tilbudsjeger_email_template_v1 import render_html, render_markdown, safe_url, write_preview

FIXTURE = Path(__file__).with_name("candidate_fixture_20261202.json")


class Reader(HTMLParser):
    def __init__(self, document):
        super().__init__()
        self.offers = 0
        self.headings = 0
        self.links = []
        self.tags = []
        self.offer_texts = []
        self._offer_parts = None
        self.feed(document)

    def handle_starttag(self, tag, attributes):
        attrs = dict(attributes)
        self.tags.append(tag)
        if tag == "p" and attrs.get("class") == "o":
            self.offers += 1
            self._offer_parts = []
        if tag == "h2":
            self.headings += 1
        if tag == "a":
            self.links.append(attrs.get("href"))

    def handle_data(self, value):
        if self._offer_parts is not None:
            self._offer_parts.append(value)

    def handle_endtag(self, tag):
        if tag == "p" and self._offer_parts is not None:
            self.offer_texts.append(" ".join(self._offer_parts))
            self._offer_parts = None


class EmailTemplateV1Test(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.fixture = json.loads(FIXTURE.read_text(encoding="utf-8"))
        scopes = {c["catalog"]: "fixture-only:coverage-unverified" for c in cls.fixture["catalogs"]}
        with tempfile.TemporaryDirectory() as temporary:
            with closing(connect(Path(temporary) / "test.sqlite3")) as db:
                import_fixture(db, cls.fixture, scopes)
                cls.preview = build_preview(cls.fixture, db, scopes)

    def test_all_rows_in_three_main_sections_and_separate_fixed_benefits(self):
        document = render_html(self.preview)
        parsed = Reader(document)
        self.assertEqual(parsed.offers, 394)
        self.assertEqual(parsed.headings, 3)
        self.assertIn("Faste medlemsfordeler", document)
        self.assertNotIn("<script", document.lower())
        self.assertNotIn("<form", document.lower())
        self.assertNotIn("<img", document.lower())
        self.assertEqual(render_markdown(self.preview).count("\n- **"), 394)

    def test_html_and_markdown_escape_source_text_and_unsafe_links(self):
        preview = copy.deepcopy(self.preview)
        row = preview["rows"][0]
        row["name"] = '<script>alert("x")</script> & [click](javascript:bad)'
        row["conditions"] = ['<img src=x onerror="bad">', "+ pant"]
        row["evidence"] = '<svg onload="bad"> gjelder bare i app'
        row["source_url"] = "javascript:alert(1)"
        document = render_html(preview)
        parsed = Reader(document)
        self.assertFalse({"script", "img", "svg"}.intersection(parsed.tags))
        self.assertIn("&lt;script&gt;", document)
        self.assertIn("&lt;img", document)
        self.assertNotIn("javascript:alert(1)", parsed.links)
        markdown = render_markdown(preview)
        self.assertNotIn("<script>", markdown)
        self.assertIn(r"\[click\]", markdown)

    def test_unsafe_and_credential_urls_are_rejected(self):
        for url in (None, "javascript:bad", "data:text/html,bad", "file:///private", "http://example.org",
                    "https://secret@example.org", "https://example.org/\nheader", "https:///missing-host"):
            with self.subTest(url=url):
                self.assertIsNone(safe_url(url))
        self.assertEqual(safe_url("https://squid-api.tjek.com/v2/catalogs/example"),
                         "https://squid-api.tjek.com/v2/catalogs/example")

    def test_multibuy_total_and_basket_saving_are_labelled_separately(self):
        preview = self.single(next(r for r in self.preview["rows"] if "Sunsilk" in r["name"] and r["multibuy"]))
        document = render_html(preview)
        self.assertIn("2 for 60,00 kr", document)
        self.assertIn("Flerkjøpsbesparelse 53,80 kr (47,28 %)", document)
        self.assertIn("2 × oppgitt stykkpris 56,90 kr", document)
        self.assertNotIn("oppgitt førpris", Reader(document).offer_texts[0])

    def test_bonus_and_raw_unit_price_preserve_restrictions_and_review(self):
        fixed = next(r for r in self.preview["rows"] if r["section"] == "MEDLEMSFORDELER")
        document = render_html(self.single(fixed))
        self.assertIn("Medlemsvilkår gjelder", document)
        self.assertNotIn("fra oppgitt førpris", Reader(document).offer_texts[0])
        row = next(r for r in self.preview["rows"] if r["name"] == "TOMTEGLØGG" and r["source"] == "vision")
        document = render_html(self.single(row))
        self.assertIn("500 ml", document)
        self.assertIn("Oppgitt enhetspris: 11,93 pr. l", document)
        self.assertIn("+ PANT", document)
        self.assertIn("Oppgitt enhetspris må kontrolleres", document)
        self.assertNotIn("35,80", document)

    def test_price_increase_is_not_presented_as_a_discount(self):
        row = copy.deepcopy(next(r for r in self.preview["rows"] if r["section"] == "PRISHISTORIKK"))
        row.update(history_status="available", history={"previous_price_ore": 3000, "change_pct": "-20.00"})
        document = render_html(self.single(row))
        self.assertIn("Tidligere kundeavistilbud 30,00 kr: 20,00 % høyere", document)

    def test_invalid_group_or_total_is_rejected_instead_of_dropping_rows(self):
        for field, value in (("section", "unknown"), ("category", "unknown")):
            preview = copy.deepcopy(self.preview)
            preview["rows"][0][field] = value
            for render in (render_html, render_markdown):
                with self.assertRaises(ValueError):
                    render(preview)
        preview = copy.deepcopy(self.preview)
        preview["stats"]["total"] = 1
        with self.assertRaises(ValueError):
            render_html(preview)

    def test_preview_writer_creates_only_new_private_artifacts(self):
        with tempfile.TemporaryDirectory() as temporary:
            output = Path(temporary) / "new-preview"
            report = write_preview(FIXTURE, output)
            self.assertEqual(report["total"], 394)
            self.assertEqual(set(p.name for p in output.iterdir()), {"epost.html", "epost.md", "epost.json"})
            original = {p.name: p.read_bytes() for p in output.iterdir()}
            self.assertTrue(all(p.stat().st_mode & 0o777 == 0o600 for p in output.iterdir()))
            with self.assertRaises(FileExistsError):
                write_preview(FIXTURE, output)
            self.assertEqual({p.name: p.read_bytes() for p in output.iterdir()}, original)

    @staticmethod
    def single(row):
        return {"format_version": 1, "title": "Syntetisk kontroll", "rows": [row],
                "stats": {"total": 1, "section_counts": {row["section"]: 1},
                          "possible_duplicate_groups": 0, "historical_comparisons": 0}, "notices": []}


if __name__ == "__main__":
    unittest.main()

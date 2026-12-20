"""Simple one-screen UI + aggregator presets (approved 2026-12-20)."""
import unittest

import aggregators
from registry import load_registry
from schemas import CATEGORIES


class AggregatorPresetTests(unittest.TestCase):
    def test_presets_cover_five_sections_only_proven(self):
        self.assertEqual(set(aggregators.PRESETS), set(CATEGORIES))
        for category, presets in aggregators.PRESETS.items():
            for preset in presets:
                self.assertEqual(preset["status"], "proven", preset)
                self.assertTrue(preset["url"].startswith("https://"), preset)

    def test_preset_sources_exist_in_registry_and_enabled(self):
        from pathlib import Path
        path = Path(__file__).resolve().parent.parent / "sources.json"
        registry = {(s.category, s.id): s for s in load_registry(path)}
        for category, presets in aggregators.PRESETS.items():
            for preset in presets:
                source = registry.get((category, preset["source_id"]))
                self.assertIsNotNone(source, preset)
                self.assertTrue(source.enabled, preset)

    def test_no_single_org_defaults(self):
        # Beheira Water etc. must not be default presets.
        names = " ".join(p["name_ar"] for v in aggregators.PRESETS.values() for p in v)
        self.assertNotIn("البحيرة", names)


class SimpleScreenTests(unittest.TestCase):
    def test_home_is_simple_screen_and_hot_moved(self):
        import app as app_module
        client = app_module.app.test_client()
        home = client.get("/")
        self.assertEqual(home.status_code, 200)
        html = home.get_data(as_text=True)
        for marker in ("إعدادات الفحص", "نتائج الفحص", "ابدأ الفحص",
                       "مصدر مجمّع جاهز", 'dir="rtl"', "Cairo",
                       "/dashboard", "/usage"):
            self.assertIn(marker, html)
        self.assertEqual(client.get("/hot").status_code, 200)

    def test_aggregators_api(self):
        import app as app_module
        client = app_module.app.test_client()
        data = client.get("/api/aggregators").get_json()
        self.assertEqual(set(data["presets"]), set(CATEGORIES))


class FieldExtractionTests(unittest.TestCase):
    def test_field_selectors_and_patterns_listing_and_detail(self):
        from extractors import parse_html_detail, parse_html_listing
        html = """<html><body><div class="group">
          <a href="/opportunity/1"><span class="line-clamp-2">منحة بحثية في مصر</span></a>
          <span class="org">Flat6Labs</span></div></body></html>"""
        config = {"item_selector": "div.group", "title_selector": "span.line-clamp-2",
                  "field_selectors": {"organization": "span.org"}}
        records = parse_html_listing(html, "https://example.org/", config)
        self.assertEqual(records[0].fields["organization"], "Flat6Labs")
        detail = """<html><body><main><div class="body"><h1>Call</h1>
          <p>Organization: Example Foundation • Deadline: 2027-01-15</p></div>
          <div class="related">Deadline: 2027-01-31</div></main></body></html>"""
        record = parse_html_detail(detail, "https://example.org/1", {
            "detail_root_selector": "div.body",
            "field_patterns": {"organization": r"Organization:\s*([^•]+)"}})
        self.assertEqual(record.fields["organization"], "Example Foundation")
        self.assertNotIn("2027-01-31", record.text)

    def test_expired_deadline_never_auto_approves(self):
        from decision import decide
        from schemas import empty_row
        row = empty_row("grants")
        row.update({"Grant Title": "Grant call Egypt", "Description": "grant Egypt",
                    "Organization (required)": "Org", "Deadline": "2020-01-01"})
        result = decide("grants", row)
        self.assertEqual(result["status"], "auto_held")
        self.assertTrue(any(r.startswith("expired:") for r in result["reasons"]))


if __name__ == "__main__":
    unittest.main()

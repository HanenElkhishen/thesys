"""Dated-call sources added 2026-12-20 (programs/competitions coverage).

Labelled-deadline extraction must never substitute event/publication
dates, never guess a year, and the new registry entries must keep their
evidence-backed auto-decision policies.
"""
import unittest
from pathlib import Path

from decision import decide
from extractors import extract_deadline_from_text, parse_html_detail
from pipeline import structure_record
from registry import load_registry
from schemas import CATEGORIES

REGISTRY = Path(__file__).resolve().parent.parent / "sources.json"
NEW_IDS = {f"SRC-{n}" for n in range(372, 380)}


class LabelledDeadlineTests(unittest.TestCase):
    def test_full_labelled_dates(self):
        cases = {
            "Application Deadline: December 22, 2026": "2026-12-22",
            "Deadline to apply: December 29, 2026": "2026-12-29",
            "Applications open 9 December 2026 · close 5 January 2027": "2027-01-05",
            "Apply by 9 January 2027": "2027-01-09",
            "Applications close: 24 December 2026": "2026-12-24",
            "آخر موعد للتقديم: ٩ يناير 2027": "2027-01-09",
        }
        for text, expected in cases.items():
            self.assertEqual(extract_deadline_from_text(text), expected, text)

    def test_bare_event_date_is_not_a_deadline(self):
        self.assertEqual(
            extract_deadline_from_text(
                "Event Dates February 15-16, 2027 Location Tokyo"), "")

    def test_yearless_deadline_needs_evidence_backed_year(self):
        text = "Cohort 2: Applications Close Dec. 31st! Selection Jan. 2027"
        self.assertEqual(extract_deadline_from_text(text), "")
        self.assertEqual(
            extract_deadline_from_text(text, {"deadline_year": 2026}),
            "2026-12-31")

    def test_earliest_labelled_deadline_wins(self):
        # Main announcement yearless deadline precedes a conflicting full
        # date in related-posts text; the announcement date must win.
        text = ("Application Deadline: January 15 Apply now. "
                "Related: registration closes on 10 January 2027")
        self.assertEqual(
            extract_deadline_from_text(text, {"deadline_year": 2027}),
            "2027-01-15")

    def test_detail_config_organization_title_and_deadline(self):
        html = ("<main><h1>The time for AI Startups is now.</h1>"
                "<p>Dash AI accelerator in Egypt. Applications open "
                "9 December 2026, close 5 January 2027.</p></main>")
        record = parse_html_detail(html, "https://example.org/dash", {
            "organization": "Startup Factory", "record_title": "Dash AI"})
        self.assertEqual(record.title, "Dash AI")
        self.assertEqual(record.fields["organization"], "Startup Factory")
        self.assertEqual(record.fields["Deadline"], "2027-01-05")


class DatedCallRegistryTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.sources = load_registry(REGISTRY)
        cls.new = {s.id: s for s in cls.sources if s.id in NEW_IDS}

    def test_new_sources_registered_with_policies(self):
        self.assertEqual(set(self.new), NEW_IDS)
        expected = {
            "SRC-372": ("programs", "blocked", "held"),
            "SRC-373": ("programs", "needs-review", "held"),
            "SRC-374": ("programs", "verified", "verified"),
            "SRC-375": ("programs", "verified", "verified"),
            "SRC-376": ("programs", "needs-review", "subset"),
            "SRC-377": ("competitions", "needs-review", "subset"),
            "SRC-378": ("programs", "needs-review", "held"),
            "SRC-379": ("grants", "needs-review", "held"),
        }
        for source_id, (category, status, mode) in expected.items():
            source = self.new[source_id]
            self.assertEqual(source.category, category, source_id)
            self.assertEqual(source.priority, 2, source_id)
            self.assertTrue(source.enabled, source_id)
            self.assertEqual(source.config["verification_status"], status, source_id)
            self.assertEqual(source.config["auto_policy"]["mode"], mode, source_id)
            self.assertEqual(source.config["last_verified"], "2026-12-20", source_id)

    def test_yearless_sources_carry_year_evidence(self):
        for source_id in ("SRC-374", "SRC-377", "SRC-379"):
            config = self.new[source_id].config
            self.assertIn("deadline_year", config, source_id)
            self.assertTrue(config.get("deadline_year_evidence"), source_id)

    def test_registry_counts_after_fix(self):
        self.assertEqual(len(self.sources), 325)  # +5 aggregator candidates 2026-12-20
        self.assertEqual(sum(s.enabled for s in self.sources), 106)  # +EgyptInnovate Challenge/NextDars/For9a competitions enrichment-proven
        by_category = {}
        for source in self.sources:
            by_category.setdefault(source.category, []).append(source)
        self.assertEqual(
            {c: sum(s.priority == 1 for s in v) for c, v in by_category.items()},
            {"competitions": 0, "events": 4, "grants": 8,
             "programs": 0, "tenders": 35})
        self.assertEqual(
            {c: sum(s.enabled for s in v) for c, v in by_category.items()},
            {"competitions": 4, "events": 9, "grants": 34,
             "programs": 11, "tenders": 48})

    def test_locked_schema_lengths_unchanged(self):
        self.assertEqual(
            {c: len(v["columns"]) for c, v in CATEGORIES.items()},
            {"tenders": 27, "grants": 33, "events": 32,
             "programs": 34, "competitions": 38})

    def test_verified_program_record_auto_approves(self):
        source = self.new["SRC-375"]
        html = ("<main><h1>Marketing headline</h1><p>Dash AI accelerator "
                "in Egypt, close 5 January 2027.</p></main>")
        record = parse_html_detail(html, source.url, source.config)
        row = structure_record("programs", record, source)
        decision = decide("programs", row, source=source)
        self.assertEqual(row["Application Deadline"], "2027-01-05")
        self.assertEqual(decision["status"], "auto_approved")

    def test_held_policy_record_never_auto_approves(self):
        source = self.new["SRC-378"]
        html = ("<main><h1>FMCG</h1><p>Accelerator for Egypt-based "
                "businesses. Applications close: 24 December 2026.</p></main>")
        record = parse_html_detail(html, source.url, source.config)
        row = structure_record("programs", record, source)
        decision = decide("programs", row, source=source)
        self.assertEqual(decision["status"], "auto_held")
        self.assertIn("source_auto_held_by_policy", decision["reasons"])


if __name__ == "__main__":
    unittest.main()

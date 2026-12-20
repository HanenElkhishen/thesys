"""Rule-based aggregator enrichment: evidenced fields only, no AI."""
import unittest

from enrichment import enrich_fields
from extractors import RawRecord, parse_html_detail, parse_inertia_tenders
from pipeline import structure_record
from decision import decide
from registry import Source


def source(category, **config):
    return Source(id="T", name="t", category=category,
                  url="https://example.org/", publisher_type="Aggregator",
                  config={"enrich": True, **config})


class TenderEnrichmentTests(unittest.TestCase):
    def test_tendersmap_arabic_detail(self):
        record = RawRecord(
            title="شراء عدد (15) جهاز داتا شو",
            url="https://tendersmap.com/tenders/networking-and-communications-devices/x/",
            text=("الجهة المعلنة التفاصيل الملفات الشركة القابضة لمصر للطيران؛ "
                  "العنوان: طريق المطار شراء أجهزة – مناقصة عامة رقم 124؛ "
                  "موعد فتح المظاريف الفنية: الاثنين 11/1/2027"))
        row = structure_record("tenders", record, source("tenders", country_default="Egypt"))
        self.assertEqual(row["Organization"], "الشركة القابضة لمصر للطيران")
        self.assertEqual(row["Deadline"], "2027-01-11")
        self.assertEqual(row["Sectors"], "Technology & Innovation")
        self.assertEqual(row["Eligible Applicant Category"], "Company")

    def test_individual_consultants_notice(self):
        record = RawRecord(title="Call for External Collaborator in Egypt",
                           url="https://freetender.net/tender/1",
                           text="Notice type : Call for individual consultants "
                                "Beneficiary country : Egypt Deadline : 15 Jan 2027",
                           fields={"organization": "ILO", "sector": "Financial & Professional Services"})
        out = enrich_fields("tenders", record, source("tenders"))
        self.assertEqual(out["Eligible Applicant Category"], "Individual")
        self.assertEqual(out["Sectors"], "Business, Finance & Professional Services")

    def test_no_evidence_no_invention(self):
        record = RawRecord(title="Something", url="https://example.org/1",
                           text="No labelled fields here.")
        self.assertEqual(enrich_fields("tenders", record, source("tenders")), {})

    def test_enrich_off_by_default(self):
        record = RawRecord(title="شراء أجهزة", url="https://example.org/1",
                           text="مناقصة عامة شراء")
        plain = Source(id="T", name="t", category="tenders",
                       url="https://example.org/", config={})
        self.assertEqual(enrich_fields("tenders", record, plain), {})


class GrantEnrichmentTests(unittest.TestCase):
    def test_egypt_eligibility_explicit_only(self):
        record = RawRecord(
            title="Startup funding", url="https://example.org/g",
            text=("implemented by DEG Impulse. Start-ups in Egypt can apply. "
                  "Deadline: 31 December 2026"),
            fields={"application_url": "https://example.org/apply"})
        row = structure_record("grants", record, source("grants"))
        self.assertEqual(row["Eligible Country/ Countries (required)"], "Egypt")
        self.assertEqual(row["Deadline"], "2026-12-31")

    def test_egypt_mention_alone_not_eligibility(self):
        record = RawRecord(title="Grant", url="https://example.org/g",
                           text="A workshop was held in Egypt last year. "
                                "Deadline: 31 December 2026")
        out = enrich_fields("grants", record, source("grants"))
        self.assertNotIn("Eligible Country/ Countries (required)", out)

    def test_naturefunding_region_evidence(self):
        record = RawRecord(title="Raptor Grant", url="https://naturefunding.org/p/x/",
                           text="Outside the USA, Canada and Europe",
                           fields={"organization": "HawkWatch International",
                                   "where": "R:africa R:middle_east",
                                   "funder_url": "https://hawkwatch.org/grrcg/",
                                   "Deadline": "2026-12-31"})
        row = structure_record("grants", record,
                               source("grants", sector_default="Energy, Environment & Sustainability"))
        self.assertEqual(row["Eligible Country/ Countries (required)"], "Egypt")
        self.assertEqual(decide("grants", row, source=source(
            "grants", verification_status="verified"))["status"], "auto_approved")


class EventAndCompetitionTests(unittest.TestCase):
    def test_egyptinnovate_embedded_event(self):
        html = ('<html><body><main></main><script>author:$R[1]={id:"a",'
                'name:"Creativa Qena"} event_info:$R[2]={website_link:'
                '"https://example.org/reg",start_at:"2026-12-26 11:00:00",'
                'end_at:"2026-12-26 18:00:00",event_format:"online",'
                'address:""} body:"\\x3Cp>Online clinic in Egypt\\x3C/p>"'
                '</script></body></html>')
        record = parse_html_detail(html, "https://egyptinnovate.com/en/events/x")
        row = structure_record("events", record, source("events"))
        self.assertEqual(row["Start Date (required)"], "2026-12-26")
        self.assertEqual(row["Event Location (required)"], "Online")
        self.assertEqual(row["Organization"], "Creativa Qena")

    def test_for9a_competition_prize_and_open_nationality(self):
        record = RawRecord(
            title="Global XPRIZE Competition", url="https://for9a.com/opportunity/1",
            text=("Prizes By XPRIZE • Last update : 20 December 2026 "
                  "Nationality No specific nationality required "
                  "Deadline 2027-03-31 prize purse of $10 million"))
        out = enrich_fields("competitions", record, source("competitions"))
        self.assertEqual(out["Organization"], "XPRIZE")
        self.assertEqual(out["Prize Amount (required)"], "10000000")
        self.assertEqual(out["Country"], "Egypt")


class InertiaTests(unittest.TestCase):
    def test_eprocure_inertia_rows(self):
        import json
        payload = {"props": {"tenders": {"data": [{
            "id": 1, "name": "Procurement of Vehicles", "slug": "vehicles",
            "description": "<p>IOM invites suppliers</p>",
            "organization": {"name": "IOM"}, "country": {"name": "Egypt"},
            "categories": [{"name": "Transportation, Fleet and Logistics"}],
            "close_at": {"local_iso": "2027-01-06T13:00:00+02:00"},
            "advertisement_at": {"local_iso": "2026-12-16T23:59:00+02:00"}}]}}}
        html = f'<div data-page="{json.dumps(payload).replace(chr(34), "&quot;")}"></div>'
        records = parse_inertia_tenders(html, "https://www.eprocureportal.com/en/tenders")
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].fields["organization"], "IOM")
        self.assertEqual(records[0].fields["Deadline"], "2027-01-06")


if __name__ == "__main__":
    unittest.main()

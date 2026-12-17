import io
import json
import os
import re
import tempfile
import unittest
import zipfile
import xml.etree.ElementTree as ET
from pathlib import Path

from extractors import (
    Fetcher, RawRecord, extract_document, ocr_image, parse_docx, parse_html_detail,
    parse_html_listing, parse_json_api, parse_pdf, parse_rss, parse_spreadsheet,
    parse_wordpress_posts,
)
from pipeline import export_excel, export_json, run_source, structure_record
from registry import Source, load_registry
from schemas import CATEGORIES, empty_row, validate_row
from store import Store, canonical_url, fingerprint, normalize_title

TEMPLATES = Path("/home/hatch/workspace/user/files")
TEMPLATE_FILES = {
    "tenders": "opportunity-import-tender-v1.7.0-template.xlsx",
    "grants": "opportunity-import-funding-v1.7.0-template.xlsx",
    "events": "opportunity-import-event-v1.7.0-template.xlsx",
    "programs": "opportunity-import-program-v1.7.0-template.xlsx",
    "competitions": "opportunity-import-competition-v1.7.0-template.xlsx",
}


def template_headers(path):
    ns = {"m": "http://schemas.openxmlformats.org/spreadsheetml/2006/main"}
    with zipfile.ZipFile(path) as archive:
        shared = []
        if "xl/sharedStrings.xml" in archive.namelist():
            root = ET.fromstring(archive.read("xl/sharedStrings.xml"))
            for si in root.findall("m:si", ns):
                shared.append("".join(t.text or "" for t in si.iter(
                    "{http://schemas.openxmlformats.org/spreadsheetml/2006/main}t")))
        root = ET.fromstring(archive.read("xl/worksheets/sheet1.xml"))
    row = root.find(".//m:sheetData/m:row", ns)
    values = {}
    for cell in row.findall("m:c", ns):
        letters = re.match(r"([A-Z]+)", cell.get("r")).group(1)
        number = 0
        for char in letters:
            number = number * 26 + ord(char) - 64
        value = cell.find("m:v", ns)
        values[number] = shared[int(value.text)] if cell.get("t") == "s" else value.text
    return [values[i] for i in range(1, max(values) + 1)]


def make_source(**overrides):
    data = {"id": "SRC-TEST", "name": "Test Source", "category": "tenders",
            "url": "https://example.org/tenders", "adapter": "html_listing"}
    data.update(overrides)
    return Source.from_dict(data)


class SchemaTests(unittest.TestCase):
    def test_schemas_match_locked_templates_exactly(self):
        for category, filename in TEMPLATE_FILES.items():
            path = TEMPLATES / filename
            if not path.exists():
                self.skipTest(f"template not present: {filename}")
            self.assertEqual(list(CATEGORIES[category]["columns"]), template_headers(path), category)

    def test_validate_row_rejects_cross_category_fields(self):
        with self.assertRaises(ValueError):
            validate_row("events", {"Bid Bond Amount": 100})
        row = validate_row("grants", {"Grant Title": "  Grant  "})
        self.assertEqual(row["Grant Title"], "Grant")
        self.assertEqual(list(row), list(CATEGORIES["grants"]["columns"]))


class ExtractorTests(unittest.TestCase):
    def test_html_table_listing(self):
        html = """<table><tr><th>Title</th><th>Deadline</th></tr>
        <tr><td><a href="/t/1">Supply of laptops</a></td><td>2027-01-10</td></tr>
        <tr><td><a href="/t/2">مناقصة عامة لتوريد أثاث</a></td><td>2027-01-12</td></tr></table>"""
        records = parse_html_listing(html, "https://example.org/tenders")
        self.assertEqual(len(records), 2)
        self.assertEqual(records[0].url, "https://example.org/t/1")
        self.assertEqual(records[0].fields["Deadline"], "2027-01-10")

    def test_html_detail_documents_and_fields(self):
        html = """<main><h1>Grant call</h1><time datetime="2026-12-01"></time>
        <p>Funding for NGOs.</p><table><tr><td>Deadline</td><td>2027-02-01</td></tr></table>
        <a href="/files/guide.pdf">Guide</a></main>"""
        record = parse_html_detail(html, "https://example.org/grants/1")
        self.assertEqual(record.title, "Grant call")
        self.assertEqual(record.published_at, "2026-12-01")
        self.assertEqual(record.documents, ["https://example.org/files/guide.pdf"])
        self.assertEqual(record.fields["Deadline"], "2027-02-01")

    def test_wordpress_api(self):
        payload = [{"id": 7, "date": "2026-12-10T09:00:00", "link": "https://x.org/p/7",
                    "title": {"rendered": "مناقصة عامة رقم 5"},
                    "content": {"rendered": '<p>تفاصيل</p><img src="https://x.org/a.jpg">'},
                    "excerpt": {"rendered": ""}}]
        records = parse_wordpress_posts(payload)
        self.assertEqual(records[0].title, "مناقصة عامة رقم 5")
        self.assertEqual(records[0].raw["images"], ["https://x.org/a.jpg"])

    def test_json_api_and_rss(self):
        payload = {"data": {"items": [{"name": "Expo", "link": "https://x.org/e",
                                        "starts": "2027-03-01", "summary": "Fair"}]}}
        records = parse_json_api(payload, {"items_path": "data.items",
                                           "field_map": {"title": "name", "url": "link",
                                                         "published_at": "starts"}})
        self.assertEqual(records[0].title, "Expo")
        rss = """<rss><channel><item><title>Program cohort</title>
        <link>https://x.org/p</link><pubDate>Mon, 01 Dec 2026</pubDate>
        <description>Apply now</description></item></channel></rss>"""
        self.assertEqual(parse_rss(rss)[0].title, "Program cohort")

    def test_pdf_text_and_scanned_routed_to_ocr(self):
        import pymupdf
        doc = pymupdf.open()
        page = doc.new_page(); page.insert_text((72, 72), "Tender notice text")
        record = parse_pdf(doc.tobytes(), "https://x.org/n.pdf")
        self.assertIn("Tender notice", record.text)
        self.assertFalse(record.needs_ocr)

        scanned = pymupdf.open(); scanned.new_page()
        records = extract_document(scanned.tobytes(), "https://x.org/s.pdf", "application/pdf",
                                   ocr=lambda image, mime: "OCR extracted text")
        self.assertEqual(records[0].text, "OCR extracted text")

    def test_spreadsheet_csv_and_docx(self):
        csv_bytes = "Title,Deadline\nGrant A,2027-01-01\n".encode()
        self.assertEqual(parse_spreadsheet(csv_bytes, "https://x.org/a.csv")[0].fields["Deadline"],
                         "2027-01-01")
        from openpyxl import Workbook
        buffer = io.BytesIO(); wb = Workbook(); ws = wb.active
        ws.append(["Title", "City"]); ws.append(["Summit", "Cairo"]); wb.save(buffer)
        self.assertEqual(parse_spreadsheet(buffer.getvalue(), "https://x.org/a.xlsx")[0].title, "Summit")

        document_xml = """<?xml version="1.0"?>
        <w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">
        <w:body><w:p><w:r><w:t>Competition call</w:t></w:r></w:p>
        <w:tbl><w:tr><w:tc><w:p><w:r><w:t>Prize</w:t></w:r></w:p></w:tc>
        <w:tc><w:p><w:r><w:t>USD 10000</w:t></w:r></w:p></w:tc></w:tr></w:tbl>
        </w:body></w:document>"""
        buffer = io.BytesIO()
        with zipfile.ZipFile(buffer, "w") as archive:
            archive.writestr("word/document.xml", document_xml)
        record = parse_docx(buffer.getvalue(), "https://x.org/c.docx")
        self.assertEqual(record.title, "Competition call")
        self.assertEqual(record.fields["Prize"], "USD 10000")

    def test_image_ocr_mocked(self):
        text = ocr_image(b"img", "image/png", provider="gemini", api_key="x",
                         recognizer=lambda image, mime: "نص الإعلان")
        self.assertEqual(text, "نص الإعلان")

    def test_fetcher_tls_only_for_verified_official_host(self):
        import requests

        class Response:
            status_code = 200; ok = True; content = b"ok"; url = "https://gov.example/x"
            headers = {"Content-Type": "text/html"}

        class Session:
            def __init__(self): self.calls = []
            def get(self, url, timeout=None, verify=True):
                self.calls.append(verify)
                if verify:
                    raise requests.exceptions.SSLError("certificate verify failed")
                return Response()

        session = Session()
        fetcher = Fetcher(session=session, min_interval=0, sleep=lambda s: None)
        with self.assertRaises(Exception):
            fetcher.fetch("https://gov.example/x")
        result = fetcher.fetch("https://gov.example/x", tls_warning_verified=True)
        self.assertTrue(result.tls_warning)
        self.assertEqual(session.calls[-1], False)


class RegistryTests(unittest.TestCase):
    def test_load_and_validate_registry(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sources.json"
            path.write_text(json.dumps({"sources": [
                {"id": "SRC-1", "name": "A", "category": "grants",
                 "url": "https://example.org/grants", "adapter": "rss", "priority": 1},
            ]}), encoding="utf-8")
            sources = load_registry(path)
            self.assertEqual(sources[0].category, "grants")
            with self.assertRaises(ValueError):
                make_source(category="jobs")
            with self.assertRaises(ValueError):
                make_source(adapter="telepathy")


class StorePipelineTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")

    def tender_row(self, **overrides):
        row = empty_row("tenders")
        row.update({"Tender Title(required)": "مناقصة عامة لتوريد أجهزة",
                    "Organization": "Example Authority", "Deadline": "2027-01-15",
                    "Tender URL": "https://example.org/t/1?utm_source=x", "Sectors": "Technology"})
        row.update(overrides)
        return row

    def test_dedup_within_source_and_canonical_url(self):
        source = make_source()
        first = self.store.upsert_opportunity("tenders", self.tender_row(), source=source)
        second = self.store.upsert_opportunity(
            "tenders", self.tender_row(**{"Tender URL": "https://example.org/t/1/"}), source=source)
        self.assertEqual(first[1], "inserted")
        self.assertEqual(second, (first[0], "duplicate"))
        self.assertEqual(canonical_url("https://EXAMPLE.org/t/1/?utm_source=x"), "https://example.org/t/1")

    def test_aggregator_replaced_by_official(self):
        aggregator = make_source(id="AGG", publisher_type="Aggregator")
        official = make_source(id="OFF", publisher_type="Official")
        self.store.upsert_opportunity("tenders", self.tender_row(), source=aggregator)
        opp_id, action = self.store.upsert_opportunity("tenders", self.tender_row(), source=official)
        self.assertEqual(action, "replaced_aggregator")
        rows = self.store.export_rows("tenders")
        self.assertEqual(len(rows), 1)
        self.assertTrue(rows[0]["Aggregator Link (invisible)"])

    def test_amendment_linked_not_duplicated(self):
        source = make_source()
        original_id, _ = self.store.upsert_opportunity("tenders", self.tender_row(), source=source)
        amended = self.tender_row(**{"Tender Title(required)": "تأجيل مناقصة عامة لتوريد أجهزة",
                                     "Deadline": "2027-02-01"})
        opp_id, action = self.store.upsert_opportunity(
            "tenders", amended, source=source, amendment=True)
        # Before export, the amendment folds into the pending record.
        self.assertEqual(action, "amendment")
        self.assertEqual(opp_id, original_id)
        rows = self.store.export_rows("tenders")
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["Deadline"], "2027-02-01")

    def test_arabic_title_normalization_fingerprint(self):
        self.assertEqual(normalize_title("مُناقصةٌ عامة"), normalize_title("مناقصه عامه"))
        row_a = self.tender_row(**{"Tender URL": ""})
        row_b = self.tender_row(**{"Tender URL": "", "Tender Title(required)": "مناقصه عامه لتوريد اجهزه"})
        self.assertEqual(fingerprint("tenders", row_a), fingerprint("tenders", row_b))

    def test_structure_record_preserves_unknowns_blank(self):
        record = RawRecord(title="Grant call", url="https://example.org/g/1",
                           text="Funding details", fields={"Deadline": "2027-03-01", "Custom X": "keep me"})
        row = structure_record("grants", record, make_source(category="grants"))
        self.assertEqual(row["Grant Title"], "Grant call")
        self.assertEqual(row["Deadline"], "2027-03-01")
        self.assertIn("Custom X: keep me", row["Custom Fields"])
        self.assertEqual(row["Grant amount (sometimes equals zero)"], "")

    def test_pipeline_run_search_and_export(self):
        source = make_source(adapter="html_listing")

        class Response:
            status_code = 200; ok = True; url = source.url
            headers = {"Content-Type": "text/html"}
            content = b"""<table><tr><th>Title</th><th>Deadline</th></tr>
            <tr><td><a href="/t/9">Supply of servers</a></td><td>2027-01-20</td></tr></table>"""

        class Session:
            def get(self, url, timeout=None, verify=True):
                return Response()

        stats = run_source(source, self.store,
                           fetcher=Fetcher(session=Session(), min_interval=0, sleep=lambda s: None))
        self.assertEqual(stats["inserted"], 1)
        # Incomplete record (no org/sectors/applicant) is auto-held by the
        # system, never assigned for manual review, and excluded from export.
        self.assertEqual(stats["auto_held"], 1)
        results = self.store.search("servers", category="tenders", status="auto_held")
        self.assertEqual(len(results), 1)
        self.assertEqual(self.store.search("", category="tenders", deadline_to="2027-01-01"), [])
        exported = json.loads(export_json(self.store, "tenders"))
        self.assertEqual(exported, [])
        from openpyxl import load_workbook
        workbook = load_workbook(io.BytesIO(export_excel(self.store, "tenders")))
        headers = [c.value for c in workbook.active[1]]
        self.assertEqual(headers, list(CATEGORIES["tenders"]["columns"]))

    def test_export_columns_every_category(self):
        from openpyxl import load_workbook
        for category in CATEGORIES:
            workbook = load_workbook(io.BytesIO(export_excel(self.store, category)))
            self.assertEqual([c.value for c in workbook.active[1]],
                             list(CATEGORIES[category]["columns"]), category)


class AppSectionTests(unittest.TestCase):
    def test_section_pages_api_search_review_export(self):
        import app as app_module
        with tempfile.TemporaryDirectory() as tmp:
            app_module.app.config["OPPORTUNITIES_DB"] = str(Path(tmp) / "test.db")
            app_module.app.config["SOURCE_REGISTRY"] = str(Path(tmp) / "missing.json")
            app_module._store = None
            client = app_module.app.test_client()
            try:
                store = app_module.opportunities_store()
                source = make_source(category="events", adapter="rss")
                row = empty_row("events")
                row.update({"Event Name(required)": "Cairo Tech Summit",
                            "Event Link": "https://example.org/summit",
                            "Start Date (required)": "2027-04-01",
                            "Event Location (required)": "Cairo", "Sector": "Technology"})
                store.upsert_opportunity("events", row, source=source)
                page = client.get("/sections/events")
                self.assertEqual(page.status_code, 200)
                self.assertIn("فعاليات", page.get_data(as_text=True))
                api = client.get("/api/sections/events/opportunities?q=summit")
                self.assertEqual(len(api.get_json()["results"]), 1)
                self.assertEqual(client.get("/api/sections/jobs/opportunities").status_code, 404)
                self.assertEqual(client.get("/api/sections/events/export.xlsx").status_code, 200)
                self.assertEqual(client.get("/api/review").status_code, 200)
                self.assertEqual(client.get("/api/sources").status_code, 200)
                self.assertEqual(client.get("/").status_code, 200)
            finally:
                app_module._store = None
                app_module.app.config.pop("OPPORTUNITIES_DB", None)
                app_module.app.config.pop("SOURCE_REGISTRY", None)


if __name__ == "__main__":
    unittest.main()


class AppendOnlyExportTests(unittest.TestCase):
    def setUp(self):
        self.store = Store(":memory:")
        self.source = make_source()

    def good_row(self, title="Supply of laptops", org="Example Authority",
                 url="https://example.org/t/1", deadline="2027-01-15"):
        row = empty_row("tenders")
        row.update({"Tender Title(required)": title, "Organization": org,
                    "Description": "Full tender description", "Deadline": deadline,
                    "Deadline Type": "Fixed Date", "Tender URL": url,
                    "Organization Type": "Government", "Sectors": "Technology",
                    "Eligible Applicant Category": "Company"})
        return row

    def test_incremental_export_and_ledger_prevents_reexport(self):
        from pipeline import export_batch
        self.store.upsert_opportunity("tenders", self.good_row(), source=self.source)
        first = export_batch(self.store, "tenders")
        self.assertEqual(first["record_count"], 1)
        second = export_batch(self.store, "tenders")
        self.assertEqual(second["record_count"], 0)
        ledger = self.store.export_ledger("tenders")
        self.assertEqual(len(ledger), 2)
        self.assertEqual(ledger[-1]["record_ids"], first["record_ids"])
        self.assertEqual(ledger[-1]["checksum"], first["checksum"])
        override = export_batch(self.store, "tenders", override=True)
        self.assertEqual(override["record_count"], 1)
        self.assertIn("OVERRIDE", override["warning"])

    def test_quality_gate_quarantines_bad_record(self):
        from pipeline import export_batch
        from quality import quality_gate
        bad = self.good_row(url="", deadline="not-a-date")
        ok, issues, _ = quality_gate("tenders", bad)
        self.assertFalse(ok)
        self.assertTrue(any("Tender URL" in i or "date" in i for i in issues))
        self.store.upsert_opportunity("tenders", bad, source=self.source)
        batch = export_batch(self.store, "tenders")
        self.assertEqual(batch["record_count"], 0)
        self.assertEqual(len(batch["quarantined"]), 1)
        self.assertEqual(len(self.store.review_queue("tenders")), 1)

    def test_amendment_after_export_creates_manual_alert(self):
        from pipeline import export_batch
        opp_id, _ = self.store.upsert_opportunity("tenders", self.good_row(), source=self.source)
        export_batch(self.store, "tenders")
        amended = self.good_row(deadline="2027-02-15")
        alert_id, action = self.store.upsert_opportunity(
            "tenders", amended, source=self.source, amendment=True)
        self.assertEqual(action, "manual_alert")
        self.assertEqual(alert_id, opp_id)
        alerts = self.store.manual_alerts()
        self.assertEqual(len(alerts), 1)
        self.assertEqual(alerts[0]["changes"]["Deadline"], ["2027-01-15", "2027-02-15"])
        # Not exported again as a duplicate.
        self.assertEqual(export_batch(self.store, "tenders")["record_count"], 0)

    def test_title_org_ledger_block_and_recurring_flag(self):
        from pipeline import duplicate_gate, export_batch
        self.store.register_organization("Example Authority", ["الجهة المثال"])
        self.assertEqual(self.store.canonical_organization("الجهة المثال"), "Example Authority")
        self.store.upsert_opportunity("tenders", self.good_row(), source=self.source)
        export_batch(self.store, "tenders")
        exact = {"id": 99, "row": self.good_row(url="https://example.org/other"), "reference": ""}
        accepted, blocked = duplicate_gate(self.store, "tenders", [exact])
        self.assertEqual(accepted, [])
        self.assertIn("exact title+organization", blocked[0][1])
        recurring = {"id": 100, "row": self.good_row(url="https://example.org/t/2",
                                                     deadline="2027-06-15"), "reference": "2027-2"}
        accepted, blocked = duplicate_gate(self.store, "tenders", [recurring])
        self.assertEqual(accepted, [])
        self.assertIn("recurring opportunity", blocked[0][1])

    def test_near_duplicate_flagged(self):
        from pipeline import duplicate_gate, export_batch
        self.store.upsert_opportunity(
            "tenders", self.good_row(title="Supply and installation of laptops for schools"),
            source=self.source)
        export_batch(self.store, "tenders")
        near = {"id": 101, "reference": "",
                "row": self.good_row(title="Supply and installation of laptops for school",
                                     url="https://example.org/t/3", deadline="2027-01-15")}
        accepted, blocked = duplicate_gate(self.store, "tenders", [near])
        self.assertEqual(accepted, [])
        self.assertIn("near-duplicate", blocked[0][1])

    def test_source_health_and_lifecycle(self):
        self.store.upsert_source(self.source, status="ok", count=20)
        self.store.upsert_source(self.source, status="ok", count=5)
        health = self.store.source_health()[0]
        self.assertEqual(health["success_rate"], 1.0)
        self.assertEqual(health["volume_anomaly"], 1)
        opp_id, _ = self.store.upsert_opportunity(
            "tenders", self.good_row(deadline="2020-01-01"), source=self.source)
        self.assertEqual(self.store.expire_past_deadlines("2026-12-17"), 1)


class HtmlListingPrecisionTests(unittest.TestCase):
    def test_generic_listing_excludes_navigation(self):
        html = """<html><body>
        <nav><ul><li><a href="/about">About the university and its history</a></li>
        <li><a href="/tenders">Tenders and procurement announcements</a></li></ul></nav>
        <header><a href="/login">Login to your account portal</a></header>
        <main>
          <article><h3><a href="/tenders/101">مناقصة عامة لتوريد أجهزة حاسب آلي للجامعة</a></h3>
          <span class="date">2026-12-10</span></article>
          <article><h3><a href="/news/55">University president meets delegation from ministry</a></h3>
          <span class="date">2026-12-09</span></article>
          <div class="pagination"><a href="/tenders?page=2">Next page of tenders listing</a></div>
        </main>
        <footer><a href="https://facebook.com/example">Follow our tenders on Facebook page</a></footer>
        </body></html>"""
        records = parse_html_listing(html, "https://example.edu.eg/tenders")
        titles = [r.title for r in records]
        self.assertIn("مناقصة عامة لتوريد أجهزة حاسب آلي للجامعة", titles)
        self.assertNotIn("About the university and its history", titles)
        self.assertNotIn("Login to your account portal", titles)
        self.assertFalse(any("facebook" in r.url for r in records))
        tender = [r for r in records if r.url.endswith("/tenders/101")][0]
        self.assertEqual(tender.published_at, "2026-12-10")

    def test_item_selector_config_with_dates_and_filters(self):
        html = """<div class="notice"><a class="t" href="/n/1">Supply of medical equipment tender</a>
        <span class="pub">2026-12-01</span><span class="dl">2027-01-15</span></div>
        <div class="notice"><a class="t" href="/ads/2">Supply of office furniture tender</a>
        <span class="pub">2026-12-02</span><span class="dl">2027-01-20</span></div>"""
        config = {"item_selector": ".notice", "link_selector": "a.t",
                  "date_selector": ".pub", "deadline_selector": ".dl",
                  "link_include": r"/n/"}
        records = parse_html_listing(html, "https://example.org/list", config)
        self.assertEqual(len(records), 1)
        self.assertEqual(records[0].published_at, "2026-12-01")
        self.assertEqual(records[0].fields["Deadline"], "2027-01-15")

    def test_deadline_label_extracted_from_item_text(self):
        html = """<article><a href="/tenders/7">Tender for road maintenance works in the city</a>
        <p>Closing date: 2027-02-01</p></article>"""
        records = parse_html_listing(html, "https://example.org/tenders")
        self.assertEqual(records[0].fields["Deadline"], "2027-02-01")

    def test_pagination_url_template(self):
        from extractors import discover
        pages = {
            "https://example.org/tenders": """<article><a href="/t/1">Tender one for supply of vehicles</a>
                <span class="date">2026-12-01</span></article>""",
            "https://example.org/tenders?page=2": """<article><a href="/t/2">Tender two for supply of generators</a>
                <span class="date">2026-12-02</span></article>""",
        }

        class Response:
            status_code = 200; ok = True; headers = {"Content-Type": "text/html"}
            def __init__(self, url): self.url = url; self.content = pages[url].encode()

        class Session:
            def get(self, url, timeout=None, verify=True): return Response(url)

        source = make_source(adapter="html_listing", url="https://example.org/tenders",
                             config={"pagination": {"url_template": "https://example.org/tenders?page={page}",
                                                    "max_pages": 2}})
        records = discover(source, Fetcher(session=Session(), min_interval=0, sleep=lambda s: None))
        self.assertEqual([r.url for r in records],
                         ["https://example.org/t/1", "https://example.org/t/2"])


class HotInformationAdapterTests(unittest.TestCase):
    def test_wordpress_featured_media_image_and_ocr_flag(self):
        payload = [{"id": 9, "date": "2026-12-17T10:07:59", "link": "https://hotinformation.news/x/",
                    "title": {"rendered": "حي شرق شبرا الخيمة"},
                    "content": {"rendered": "<p>مناقصة عامة عن جريدة الجمهورية</p>"},
                    "excerpt": {"rendered": ""}, "categories": [27], "featured_media": 192506,
                    "_embedded": {"wp:featuredmedia": [
                        {"source_url": "https://hotinformation.news/wp-content/uploads/2026/12/n.jpg"}]}}]
        records = parse_wordpress_posts(payload)
        self.assertEqual(records[0].raw["images"],
                         ["https://hotinformation.news/wp-content/uploads/2026/12/n.jpg"])
        self.assertTrue(records[0].needs_ocr)

    def test_hot_information_discover_builds_wp_endpoint(self):
        import json as _json
        from extractors import discover
        seen = {}

        class Response:
            status_code = 200; ok = True; url = "https://hotinformation.news/wp-json/wp/v2/posts"
            headers = {"Content-Type": "application/json"}
            content = _json.dumps([{"id": 1, "date": "2026-12-17T10:00:00",
                                    "link": "https://hotinformation.news/a/",
                                    "title": {"rendered": "جهة"}, "content": {"rendered": "<p>مناقصة</p>"},
                                    "excerpt": {"rendered": ""}, "categories": [27]}]).encode()

        class Session:
            def get(self, url, timeout=None, verify=True):
                seen["url"] = url
                return Response()

        source = make_source(adapter="hot_information", url="https://hotinformation.news/",
                             config={"wordpress_categories": [27, 28, 93], "per_page": 100})
        records = discover(source, Fetcher(session=Session(), min_interval=0, sleep=lambda s: None))
        self.assertIn("categories=27%2C28%2C93", seen["url"])
        self.assertEqual(len(records), 1)
        self.assertTrue(records[0].needs_ocr)


class AdapterConfigTests(unittest.TestCase):
    def test_title_include_exclude_filters(self):
        html = """<article class="edgt-cl-item"><a href="/d/1">مناقصة عامة لتوريد أجهزة معامل الجامعة 2026-12-01</a></article>
        <article class="edgt-cl-item"><a href="/d/2">امر مباشر لتوريد أجهزة معامل الجامعة 2026-12-01</a></article>
        <article class="edgt-cl-item"><a href="/d/3">نتيجة البت في مناقصة توريد الأجهزة 2026-12-01</a></article>"""
        config = {"item_selector": "article.edgt-cl-item",
                  "title_include": r"^(مناقص[ةه]|ممارس[ةه])",
                  "title_exclude": r"نتيجة البت|امر مباشر"}
        records = parse_html_listing(html, "https://zu.edu.eg/Contents/Section/15", config)
        self.assertEqual(len(records), 1)
        self.assertIn("مناقصة عامة", records[0].title)

    def test_json_api_post_config(self):
        import json as _json
        from extractors import discover
        seen = {}

        class Response:
            status_code = 200; ok = True; url = "https://redsea.gov.eg/api/TenderAuction/GetTenderAuctionList"
            headers = {"Content-Type": "application/json"}
            content = _json.dumps({"data": [{"id": 25, "title": "مناقصة عامة لصيانة الطرق",
                                             "date": "2026-12-01"}]}).encode()

        class Session:
            def request(self, method, url, timeout=None, verify=True, json=None, headers=None):
                seen.update(method=method, url=url, json=json)
                return Response()

        source = make_source(adapter="json_api", url="https://www.redsea.gov.eg/tenderAuction",
                             config={"method": "POST",
                                     "endpoint": "https://redsea.gov.eg/api/TenderAuction/GetTenderAuctionList",
                                     "json_body": {}, "items_path": "data",
                                     "field_map": {"title": "title", "published_at": "date"}})
        records = discover(source, Fetcher(session=Session(), min_interval=0, sleep=lambda s: None))
        self.assertEqual(seen["method"], "POST")
        self.assertEqual(records[0].title, "مناقصة عامة لصيانة الطرق")

import io

from openpyxl import load_workbook

import workflow
from crawl import classify_category, crawl_website
from extractors import FetchError, FetchResult
from schemas import CATEGORIES
from store import Store

LISTING = """<html><body><main>
<article><a href="/tenders/1">Tender for pump supply and installation works</a>
<p>Deadline 2027-01-15 tender pumps</p></article>
<article><a href="/grants/1">Grant funding call for NGOs in Egypt</a>
<p>grant deadline 2027-02-01</p></article>
<article><a href="/tenders/1">Tender for pump supply and installation works</a></article>
<a href="/tenders?page=2">Next</a>
</main></body></html>"""
DETAIL = """<html><body><main><h1>Tender for pump supply and installation works</h1>
<p>مناقصة توريد وتركيب طلمبات. Deadline: 2027-01-15. Sectors: Water.</p>
<table><tr><td>Organization</td><td>Water Company</td></tr>
<tr><td>Deadline</td><td>2027-01-15</td></tr>
<tr><td>Sectors</td><td>Water</td></tr>
<tr><td>Eligible Applicant Category</td><td>Company</td></tr></table>
<a href="/docs/spec.pdf">Specifications</a></main></body></html>"""


class FakeFetcher:
    def __init__(self, pages):
        self.pages = pages

    def fetch(self, url, **kwargs):
        if url.endswith("/robots.txt"):
            return FetchResult(b"User-agent: *\nAllow: /", url, "text/plain")
        for suffix, html in self.pages.items():
            if url.endswith(suffix):
                return FetchResult(html.encode(), url, "text/html")
        raise FetchError(f"HTTP 404 for {url}")


def test_classify_category_only():
    assert classify_category("tenders", "Tender for pumps", "", "/tenders/1")
    assert not classify_category("tenders", "Grant funding call", "", "/grants/1")
    assert not classify_category("tenders", "مزايدة بيع خردة", "", "/auction/1")


def test_crawl_category_only_pagination_dedup():
    fetcher = FakeFetcher({"/tenders": LISTING, "/tenders?page=2": LISTING,
                           "/tenders/1": DETAIL})
    records, report = crawl_website("tenders", "https://example.org/tenders", fetcher)
    titles = [r.title for r in records]
    assert titles == ["Tender for pump supply and installation works"]
    assert report["other_category_skipped"] >= 1
    assert report["duplicates_skipped"] >= 1
    assert "Water Company" in str(records[0].fields)


def test_workflow_website_job_export_schema_exact():
    store = Store(":memory:")
    job_id = workflow.create_job(store, "tenders", "website", "https://example.org/tenders")
    fetcher = FakeFetcher({"/tenders": LISTING, "/tenders?page=2": LISTING,
                           "/tenders/1": DETAIL})
    snap = workflow.run_job(store, job_id, url="https://example.org/tenders",
                            fetcher=fetcher)
    assert snap["status"] == "done"
    assert snap["counts"]["total"] == 1
    content, count = workflow.job_excel(store, job_id)
    sheet = load_workbook(io.BytesIO(content)).active
    headers = [c.value for c in sheet[1]]
    assert headers == list(CATEGORIES["tenders"]["columns"])
    assert len(headers) == 27
    review = workflow.review_report_excel(store, job_id)
    assert load_workbook(io.BytesIO(review)).active.title == "Review"
    # Persistence: snapshot survives (same store, fresh read)
    assert workflow.job_snapshot(store, job_id)["counts"]["total"] == 1


def test_workflow_single_and_upload_and_retry():
    store = Store(":memory:")
    fetcher = FakeFetcher({"/tenders/1": DETAIL})
    job_id = workflow.create_job(store, "tenders", "single", "https://example.org/tenders/1")
    snap = workflow.run_job(store, job_id, url="https://example.org/tenders/1",
                            fetcher=fetcher)
    assert snap["counts"]["total"] == 1

    csv_data = (b"Title,Organization,Deadline\n"
                b"Tender for valves supply,Water Company,2027-03-01\n")
    job2 = workflow.create_job(store, "tenders", "upload", "rows.csv")
    snap2 = workflow.run_job(store, job2, files=[("rows.csv", csv_data, "text/csv")])
    assert snap2["counts"]["total"] == 1
    # Incomplete row is auto-held, never exported, no manual task.
    assert snap2["counts"]["auto_held"] == 1
    _, count = workflow.job_excel(store, job2)
    assert count == 0

    job3 = workflow.create_job(store, "tenders", "upload", "bad.pdf")
    snap3 = workflow.run_job(store, job3, files=[("bad.pdf", b"not a pdf", "application/pdf")])
    assert snap3["counts"]["failed"] == 1
    snap3 = workflow.retry_failed(store, job3)
    assert snap3["counts"]["failed"] == 1  # still failed, success untouched


def test_all_schema_column_counts():
    assert [len(CATEGORIES[c]["columns"]) for c in
            ("tenders", "grants", "events", "programs", "competitions")] == [27, 33, 32, 34, 38]

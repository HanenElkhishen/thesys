"""No-manual-review automatic decision policy + code-review fixes A-M."""
import io, json
from openpyxl import load_workbook
from decision import decide
from pipeline import duplicate_gate, escape_formula, export_batch, export_csv, ingest_rows
from quality import parse_date_strict, quality_gate
from registry import Source
from schemas import empty_row
from store import Store, fingerprint, is_amendment
from tender_import import normalize_import_row

def source(status="verified", **config):
    return Source.from_dict({"id":"SRC-T","name":"T","category":"tenders",
        "url":"https://example.org","adapter":"html_listing",
        "config":{"verification_status":status, **config}})

def good(title="Public Tender — pumps", org="Example Authority", url="https://example.org/t/1", deadline="2027-02-01"):
    row=empty_row("tenders")
    row.update({"Tender Title(required)":title,"Organization":org,"Description":"Full description",
        "Deadline":deadline,"Deadline Type":"Fixed Date","Tender URL":url,
        "Sectors":"Technology","Eligible Applicant Category":"Company"})
    return row

def test_auto_approve_verified_and_provenance():
    store=Store(":memory:"); row=good()
    d=decide("tenders",row,source=source())
    assert d["status"]=="auto_approved" and d["confidence"]>=0.8 and d["rule_version"]
    store.upsert_opportunity("tenders",row,source=source(),status=d["status"])
    batch=export_batch(store,"tenders")  # zero human decisions
    assert batch["record_count"]==1

def test_auto_hold_paths():
    assert decide("tenders",good(),source=source(),needs_ocr=True)["status"]=="auto_held"
    incomplete=good(); incomplete["Sectors"]=""
    d=decide("tenders",incomplete,source=source())
    assert d["status"]=="auto_held" and any("Sectors" in r for r in d["reasons"])
    auction=good(title="Public Auction — sale")
    assert decide("tenders",auction,source=source("needs-review"))["status"]=="auto_held"
    clean=good()
    assert decide("tenders",clean,source=source("needs-review"))["status"]=="auto_approved"

def test_held_excluded_and_reevaluated():
    store=Store(":memory:"); row=good(); row["Sectors"]=""
    store.upsert_opportunity("tenders",row,source=source(),status="auto_held")
    assert export_batch(store,"tenders")["record_count"]==0
    assert len(store.review_queue("tenders"))==1  # audit-only

def test_fingerprint_same_url_different_rows():
    a,b=good(title="Tender A"),good(title="Tender B")
    assert fingerprint("tenders",a)!=fingerprint("tenders",b)
    c=good(org="",deadline="2026-02-01"); d=good(org="",deadline="2027-02-01")
    assert fingerprint("tenders",c,reference="1")!=fingerprint("tenders",d,reference="1")

def test_near_duplicate_numbers_differ_not_held():
    store=Store(":memory:")
    store.upsert_opportunity("tenders",good(title="طلمبات رقم 1"),source=source(),status="auto_approved")
    export_batch(store,"tenders")
    cand={"id":99,"reference":"","row":good(title="طلمبات رقم 2",url="https://example.org/t/2")}
    accepted,blocked=duplicate_gate(store,"tenders",[cand])
    assert len(accepted)==1 and not blocked

def test_expired_excluded():
    store=Store(":memory:")
    store.upsert_opportunity("tenders",good(deadline="2020-01-01"),source=source(),status="auto_approved")
    assert export_batch(store,"tenders")["record_count"]==0

def test_strict_dates():
    assert parse_date_strict("15/01/2027").isoformat()=="2027-01-15"
    assert parse_date_strict("2027-01-15abc") is None
    row=good(deadline="15/01/2027"); decide("tenders",row,source=source())
    assert row["Deadline"]=="2027-01-15"

def test_formula_injection():
    assert escape_formula("=SUM(A1)")=="'=SUM(A1)"
    assert escape_formula("@cmd")=="'@cmd"
    store=Store(":memory:"); row=good(title="=HYPERLINK(evil)")
    store.upsert_opportunity("tenders",row,source=source(),status="auto_approved")
    wb=load_workbook(io.BytesIO(export_batch(store,"tenders")["content"]))
    cell=wb.active.cell(row=2,column=1)
    assert cell.data_type=="s" and cell.value.startswith("'=")
    store2=Store(":memory:"); store2.upsert_opportunity("tenders",good(title="+cmd"),source=source(),status="auto_approved")
    assert b"'+cmd" in export_csv(store2,"tenders")

def test_amendment_context_required():
    assert not is_amendment("Home extension works")
    assert is_amendment("Deadline extension for public tender")

def test_no_fake_defaults():
    row=normalize_import_row({"Tender Title(required)":"Public Tender — x","Bid Bond Amount":1000,"Bid Bond Currency":"EGP"})
    assert row["Application Language"]=="" and row["Country/Countries"]==""
    row2=normalize_import_row({"Tender Title(required)":"Public Tender — x","Bid Bond Amount":1000})
    assert row2["Bid Bond Currency"]==""

def test_hot_ingest_dedup_ledger():
    store=Store(":memory:"); hot=source("needs-review")
    approved,held=ingest_rows(store,"tenders",[good(),good()],hot,ocr_verified=True)
    assert len(approved)==1 and len(held)==1
    assert export_batch(store,"tenders")["record_count"]==1
    assert export_batch(store,"tenders")["record_count"]==0

"""Quality pipeline: authority, coverage, evidence store, validation,
cross-source verification, dedup, scoring/gate, metrics, golden set."""
import sqlite3

from quality import REQUIRED
from quality_pipeline import (
    CrawlCoverage, authority_level, classification_accuracy, coverage_dict,
    crawl_coverage_metric, cross_source_verify, duplicate_accuracy,
    entity_resolution, evaluate_golden, exact_match, field_precision_recall,
    fuzzy_match, gate, get_field_history, get_provenance, get_source_refs,
    load_golden, normalize_value, quality_score, record_field_history,
    record_field_provenance, record_opportunity_source_ref,
    record_raw_evidence, registry_stats, source_registry_entry,
    validate_fields)
from schemas import empty_row


def source(publisher="Official", verification="verified", **extra):
    cfg = {} if verification is None else {"verification_status": verification}
    return {"id": "SRC-T", "name": "Test Publisher", "category": "tenders",
            "url": "https://example.org/tenders", "adapter": "html_listing",
            "access": "Public", "publisher_type": publisher, "priority": 1,
            "enabled": True, "config": cfg, **extra}


def good_tender(**over):
    row = empty_row("tenders")
    row.update({"Tender Title(required)": "Public Tender — supply of pumps",
                "Organization": "Example Authority",
                "Description": "Supply of pumps for the water network",
                "Deadline": "2027-02-01", "Deadline Type": "Fixed Date",
                "Tender URL": "https://example.org/t/1",
                "Sectors": "Water", "Eligible Applicant Category": "Company"})
    row.update(over)
    return row


def provenance_for(category, row):
    return [{"field": f, "supporting_text": str(row[f]), "confidence": 1.0,
             "state": "Valid"} for f in REQUIRED[category] if row.get(f)]


# --- authority / registry -------------------------------------------------

def test_authority_levels():
    assert authority_level(source("Official", "verified")) == 5
    assert authority_level(source("Official", "needs-review")) == 4
    assert authority_level(source("Official", None)) == 3
    assert authority_level(source("Aggregator", "verified")) == 3
    assert authority_level(source("Aggregator", "needs-review")) == 2
    assert authority_level(source("Aggregator", None)) == 1
    assert authority_level(source("Official", "blocked")) == 1
    assert authority_level(None) == 1


def test_registry_entry_tested_vs_registered_only():
    tested = source_registry_entry(source())
    assert tested["tested"] and tested["registration_state"] == "tested"
    assert tested["authority_level"] == 5 and tested["category"] == "tenders"
    assert tested["publisher"] == "Test Publisher"
    assert tested["extraction_method"] == "html_listing"
    assert tested["last_verified"] is None and tested["success_rate"] is None
    bare = source_registry_entry(source("Aggregator", None))
    assert not bare["tested"] and bare["registration_state"] == "registered_only"
    health = source_registry_entry(
        source("Aggregator", None),
        health={"last_verified": "2026-12-17", "successes": 9, "attempts": 10})
    assert health["tested"] and health["success_rate"] == 0.9
    assert health["last_verified"] == "2026-12-17"


def test_registry_stats():
    stats = registry_stats([source(), source("Aggregator", None)])
    assert stats["tenders"]["total"] == 2
    assert stats["tenders"]["tested"] == 1
    assert stats["tenders"]["registered_only"] == 1


# --- coverage -------------------------------------------------------------

def test_crawl_coverage_complete_only_when_nothing_pending_or_failed():
    done = CrawlCoverage(discovered=10, processed=9, skipped=1,
                         pagination_pages_discovered=3,
                         pagination_pages_processed=3)
    assert done.is_complete and done.complete and done.pending == 0
    assert done.coverage_ratio == 0.9
    assert not CrawlCoverage(discovered=10, processed=9).is_complete  # pending
    assert not CrawlCoverage(discovered=10, processed=9,
                             failed=1).is_complete                    # failed
    assert not CrawlCoverage(discovered=10, processed=10,
                             pagination_pages_discovered=3,
                             pagination_pages_processed=2).is_complete
    assert not CrawlCoverage().is_complete                            # empty
    as_dict = coverage_dict(discovered=4, processed=4)
    assert as_dict["complete"] and as_dict["coverage_ratio"] == 1.0
    assert CrawlCoverage.from_dict(as_dict).is_complete


# --- normalization --------------------------------------------------------

def test_normalize_value_keeps_original():
    assert normalize_value("Deadline", "01/02/2027") == ("01/02/2027", "2027-02-01")
    assert normalize_value("Deadline", "١ فبراير ٢٠٢٧")[1] == "2027-02-01"
    assert normalize_value("Deadline", "February 1, 2027")[1] == "2027-02-01"
    assert normalize_value("Bid Bond Currency", "جنيه") == ("جنيه", "EGP")
    assert normalize_value("Bid Bond Currency", "$")[1] == "USD"
    assert normalize_value("Bid Bond Amount", "١٬٥٠٠") == ("١٬٥٠٠", "1500") or \
        normalize_value("Bid Bond Amount", "1,500.00")[1] == "1500"
    original, normalized = normalize_value("Organization", "  Example   Authority ")
    assert original == "  Example   Authority " and normalized == "Example Authority"
    assert normalize_value("Tender URL",
                           "HTTPS://Example.ORG/t/1/?utm_source=x")[1] \
        == "https://example.org/t/1"
    assert normalize_value("Deadline", "") == ("", "")
    assert normalize_value("Deadline", "not a date")[1] == "not a date"


# --- evidence store -------------------------------------------------------

def test_evidence_store_round_trip():
    conn = sqlite3.connect(":memory:")
    raw_id = record_raw_evidence(
        conn, "tenders", "SRC-T", "https://example.org/t/1",
        "Public Tender — supply of pumps. Deadline 2027-02-01.",
        metadata={"adapter": "html_listing"})
    again = record_raw_evidence(
        conn, "tenders", "SRC-T", "https://example.org/t/1",
        "Public Tender — supply of pumps. Deadline 2027-02-01.")
    assert raw_id == again  # idempotent re-collection
    record_field_provenance(
        conn, "OPP-1", "tenders", "Deadline", "01/02/2027",
        source_url="https://example.org/t/1",
        source_text="Closing date: 01/02/2027 for all bidders",
        extraction_method="html_listing")
    record_field_provenance(conn, "OPP-1", "tenders", "Sectors", "Water",
                            source_url="https://example.org/t/1")
    prov = get_provenance(conn, "OPP-1")
    assert len(prov) == 2
    deadline = prov[0]
    assert deadline["normalized_value"] == "2027-02-01"
    assert "01/02/2027" in deadline["supporting_text"]
    assert deadline["state"] == "Valid" and deadline["confidence"] == 1.0
    assert prov[1]["state"] == "Unverified"  # no supporting text found
    record_opportunity_source_ref(conn, "OPP-1", "tenders", "SRC-T",
                                  "https://example.org/t/1", authority=5)
    assert get_source_refs(conn, "OPP-1")[0]["authority_level"] == 5
    record_field_history(conn, "OPP-1", "tenders", "Deadline", "2027-01-15",
                         "2027-02-01", reason="amendment")
    assert get_field_history(conn, "OPP-1")[0]["new_value"] == "2027-02-01"


# --- validation -----------------------------------------------------------

def test_validate_fields_states_and_mandatory_failures():
    row = good_tender()
    result = validate_fields("tenders", row,
                             provenance=provenance_for("tenders", row))
    assert result["valid"] and result["mandatory_failures"] == []
    assert result["fields"]["Deadline"]["state"] == "Valid"
    assert result["fields"]["Description"]["state"] == "Unverified"

    broken = good_tender(Deadline="32/13/2027", Sectors="",
                         **{"Tender URL": "not-a-url"})
    result = validate_fields("tenders", broken)
    assert result["fields"]["Deadline"]["state"] == "Unreadable"
    assert result["fields"]["Sectors"]["state"] == "Missing"
    assert result["fields"]["Tender URL"]["state"] == "Unreadable"
    failed = {f["field"] for f in result["mandatory_failures"]}
    assert {"Deadline", "Sectors", "Tender URL"} <= failed
    assert not result["valid"]

    conflicted = validate_fields(
        "tenders", good_tender(),
        provenance=provenance_for("tenders", good_tender()),
        conflicts=[{"field": "Deadline"}])
    assert conflicted["fields"]["Deadline"]["state"] == "Conflicting"
    assert conflicted["mandatory_failures"][0]["field"] == "Deadline"


# --- cross-source verification ---------------------------------------------

def candidate(row, publisher, verification, url, collected):
    src = source(publisher, verification)
    src["id"] = url.rsplit("/", 1)[-1]
    return {"category": "tenders", "row": row, "source": src, "url": url,
            "collected_at": collected}


def test_cross_source_authority_beats_majority():
    official = candidate(good_tender(Deadline="2027-02-01"),
                         "Official", "verified", "https://official.example/t/1",
                         "2026-12-10T00:00:00Z")
    agg1 = candidate(good_tender(Deadline="2027-03-01"), "Aggregator",
                     "verified", "https://agg1.example/t/1", "2026-12-16T00:00:00Z")
    agg2 = candidate(good_tender(Deadline="2027-03-01"), "Aggregator",
                     "verified", "https://agg2.example/t/1", "2026-12-16T00:00:00Z")
    result = cross_source_verify([agg1, agg2, official])
    assert len(result["opportunities"]) == 1
    opp = result["opportunities"][0]
    # two aggregators agree, but the official source still wins
    assert opp["row"]["Deadline"] == "2027-02-01"
    assert len(opp["source_refs"]) == 3
    conflict = [c for c in opp["conflicts"] if c["field"] == "Deadline"]
    assert len(conflict) == 1
    assert conflict[0]["chosen_authority_level"] == 5
    assert {a["value"] for a in conflict[0]["alternatives"]} == {"2027-03-01"}
    assert any(h["field"] == "Deadline" and h["old_value"] == "2027-03-01"
               for h in opp["history"])


def test_cross_source_recency_breaks_authority_tie():
    older = candidate(good_tender(Deadline="2027-02-01"), "Official",
                      "verified", "https://official.example/t/1",
                      "2026-12-01T00:00:00Z")
    newer = candidate(good_tender(Deadline="2027-02-15"), "Official",
                      "verified", "https://official.example/t/1",
                      "2026-12-16T00:00:00Z")
    opp = cross_source_verify([older, newer])["opportunities"][0]
    assert opp["row"]["Deadline"] == "2027-02-15"


# --- dedup ----------------------------------------------------------------

def record(title, org="Example Authority", deadline="2027-02-01",
           url="https://example.org/t/1"):
    return {"category": "tenders",
            "row": good_tender(**{"Tender Title(required)": title,
                                  "Organization": org, "Deadline": deadline,
                                  "Tender URL": url}),
            "url": url}


def test_exact_and_fuzzy_match():
    a = record("Supply of pumps for water network")
    b = record("Supply of pumps for water network",
               url="https://mirror.example/t/9")
    assert exact_match(a, b)
    near = record("Supply of pumps for the water network",
                  url="https://mirror.example/t/9")
    assert fuzzy_match(a, near)["match"]
    other = record("Construction of a school building",
                   url="https://example.org/t/2")
    assert not fuzzy_match(a, other)["match"]


def test_numbers_or_deadline_differing_is_not_duplicate():
    a = record("توريد طلمبات رقم 1")
    b = record("توريد طلمبات رقم 2", url="https://example.org/t/2")
    result = fuzzy_match(a, b)
    assert not result["match"] and not result["uncertain"]
    assert "title_numbers_differ" in result["reasons"]
    c = record("Supply of pumps", deadline="2027-03-01",
               url="https://example.org/t/3")
    d = record("Supply of pumps", deadline="2027-02-01")
    assert not fuzzy_match(c, d)["match"]


def test_entity_resolution_clusters_and_uncertain_auto_held():
    records = [record("Supply of pumps for water network"),
               record("Supply of pumps for water network",
                      url="https://mirror.example/t/9"),
               record("Supply of pumps for wastewater network station",
                      url="https://example.org/t/5"),
               record("Construction of a school building",
                      url="https://example.org/t/2")]
    result = entity_resolution(records)
    assert result["duplicate_cluster_count"] == 1
    cluster = [c for c in result["clusters"] if c["is_duplicate_cluster"]][0]
    assert cluster["record_indexes"] == [0, 1]
    assert len(cluster["source_refs"]) == 2  # all refs kept
    for pair in result["uncertain_pairs"]:
        assert pair["state"] == "auto-held"
        assert pair["manual_review_required"] is False


# --- score + gate ----------------------------------------------------------

def test_quality_score_components_sum():
    row = good_tender()
    scored = quality_score("tenders", row, source(),
                           provenance_for("tenders", row))
    assert abs(sum(scored["components"].values()) - scored["score"]) < 0.01
    assert 0 <= scored["score"] <= 100
    assert scored["components"]["mandatory_fields"] == 30
    assert scored["components"]["source_authority"] == 15


def test_gate_accepts_only_fully_proven():
    row = good_tender()
    result = gate("tenders", row, source(), provenance_for("tenders", row))
    assert result["decision"] == "Accepted" and result["exportable"]
    assert result["manual_review_required"] is False


def test_gate_score_cannot_override_mandatory_failure():
    row = good_tender(Sectors="")
    result = gate("tenders", row, source(), provenance_for("tenders", row))
    assert result["decision"] == "NeedsReview"
    assert result["exportable"] is False and result["auto_held"]
    assert any("Sectors" in r for r in result["reasons"])


def test_gate_rejections():
    from datetime import date
    row = good_tender()
    prov = provenance_for("tenders", row)
    expired = gate("tenders", good_tender(Deadline="2020-01-01"), source(),
                   prov, today=date(2026, 12, 17))
    assert expired["decision"] == "Rejected" and not expired["exportable"]
    auction = gate("tenders",
                   good_tender(**{"Tender Title(required)": "مزاد علني لبيع خردة"}),
                   source(), prov)
    assert auction["decision"] == "Rejected"
    conflict = gate("tenders", row, source(), prov,
                    conflicts=[{"field": "Deadline"}])
    assert conflict["decision"] == "Rejected"
    other = gate("events",
                 {**empty_row("events"),
                  "Event Name(required)": "Grant funding call for proposals",
                  "Description(required)": "grant funding",
                  "Start Date (required)": "2027-03-01",
                  "Event Location (required)": "Cairo"},
                 source())
    assert other["decision"] == "Rejected"


def test_gate_unverified_mandatory_auto_held_not_manual():
    result = gate("tenders", good_tender(), source())  # no provenance
    assert result["decision"] == "NeedsReview"
    assert result["manual_review_required"] is False
    assert result["mandatory_failures"]


# --- metrics ---------------------------------------------------------------

def test_metrics():
    golden = [{"category": "tenders", "title": "A", "organization": "Org"},
              {"category": "grants", "title": "B", "organization": "Org2"}]
    predicted = [{"category": "tenders", "title": "A", "organization": ""},
                 {"category": "events", "title": "B", "organization": "Wrong"}]
    pr = field_precision_recall(golden, predicted,
                                fields=["title", "organization"])
    assert pr["overall"]["tp"] == 2 and pr["overall"]["fp"] == 1
    assert pr["overall"]["fn"] == 2
    assert classification_accuracy(golden, predicted)["accuracy"] == 0.5
    dup = duplicate_accuracy([
        {"a": record("Supply of pumps"), "b": record("Supply of pumps"),
         "is_duplicate": True},
        {"a": record("Supply of pumps"),
         "b": record("School construction", url="https://example.org/t/2"),
         "is_duplicate": False}])
    assert dup["accuracy"] == 1.0
    coverage = crawl_coverage_metric([
        CrawlCoverage(discovered=10, processed=10),
        {"discovered": 10, "processed": 5, "failed": 5}])
    assert coverage["coverage_ratio"] == 0.75
    assert coverage["complete_sources"] == 1


# --- golden dataset --------------------------------------------------------

def test_golden_dataset_is_real_and_evaluates():
    items = load_golden()
    assert len(items) >= 40
    categories = {i["category"] for i in items}
    assert categories == {"tenders", "grants", "events", "programs",
                          "competitions"}
    for item in items:
        assert item["reviewed"] == "evidence-reviewed"
        assert item["title"] and item["url"].startswith("http")
        assert item["source_id"] and item["provenance"]["origin_file"]
        # unknown stays null, never an invented placeholder string
        assert item["organization"] not in ("Unknown", "N/A")
        assert item["date"] is None or len(item["date"]) == 10
    result = evaluate_golden()
    assert result["count"] == len(items)
    assert 0 <= result["classification"]["accuracy"] <= 1
    assert result["field_normalization"]["overall"]["precision"] >= 0.9
    assert result["duplicates"]["total"] == len(items) * (len(items) - 1) // 2 + len(items)

"""Automatic decision policy: NO manual review is ever required.

Every record is decided by the system:
- ``auto_approved``: verified source (or a needs-review source whose record
  passes the tightened per-category auto-classification below), all quality
  gates pass, completeness/confidence above threshold, no duplicate risk.
- ``auto_held``: anything uncertain. Held records are excluded from export,
  carry machine-readable reasons, never block the batch, and are
  re-evaluated automatically on rescan / next export attempt when the
  source or data improves. The review queue is audit-only/optional.
"""
import re
from datetime import datetime, timezone

from quality import normalize_row_dates, quality_gate
from schemas import category_schema

RULE_VERSION = "auto-decision-v1"
CONFIDENCE_THRESHOLD = 0.80
COMPLETENESS_THRESHOLD = 0.80

# Tightened auto-classification for needs-review sources: a record may
# auto-approve only if its title/description clearly belongs to the category
# and contains no exclusion marker. This never lowers the evidence bar:
# quality gates, completeness, deadline and Egypt-evidence rules still apply.
CATEGORY_INCLUDE = {
    "tenders": ("مناقصة", "مناقصه", "ممارسة", "ممارسه", "tender", "procurement notice",
                "request for proposal", "rfp", "طلب عروض", "تقديم عروض"),
    "grants": ("grant", "منحة", "منحه", "call for proposals", "funding call",
               "دعوة لتقديم", "تمويل"),
    "events": ("conference", "forum", "summit", "workshop", "seminar", "مؤتمر",
               "منتدى", "ملتقى", "ورشة", "ندوة", "فعالية"),
    "programs": ("program", "programme", "accelerator", "incubator", "cohort",
                 "برنامج", "حاضنة", "مسرعة", "دفعة", "call for applications"),
    "competitions": ("competition", "challenge", "prize", "مسابقة", "مسابقه", "جائزة"),
}
CATEGORY_EXCLUDE = {
    "tenders": ("مزاد", "مزايدة", "auction", "نتيجة", "ترسية", "award notice",
                "نتائج", "إخطار بنتيجة", "اخطار بنتيجة"),
    "grants": ("scholarship", "منحة دراسية", "job", "وظيفة", "grantee announcement"),
    "events": ("انطلاق", "ختام", "نظمت", "نظّمت", "recap", "اختتم", "شارك في"),
    "programs": ("alumni", "خريجين", "job", "وظيفة", "finalists", "المتأهلين"),
    "competitions": ("winner", "الفائز", "نتائج المسابقة", "winners announced"),
}
EGYPT_EVIDENCE = ("egypt", "egyptian", "مصر", "مصري", "cairo", "القاهرة", "mena",
                  "middle east", "الشرق الأوسط")


def _text(row):
    return " ".join(str(v) for v in row.values() if v).lower()


def classify(category, row, config=None):
    """Return (ok, reasons) for needs-review auto-classification."""
    config = config or {}
    policy = config.get("auto_policy") or {}
    if policy.get("mode") == "held":
        return False, ["source_auto_held_by_policy"]
    text = _text(row)
    include = tuple(policy.get("title_include") or CATEGORY_INCLUDE.get(category, ()))
    exclude = tuple(policy.get("title_exclude") or CATEGORY_EXCLUDE.get(category, ()))
    reasons = []
    if include and not any(term.lower() in text for term in include):
        reasons.append("category_keyword_missing")
    hit = [term for term in exclude if term.lower() in text]
    if hit:
        reasons.append(f"category_exclusion_marker:{hit[0]}")
    return not reasons, reasons


def decide(category, row, *, source=None, needs_ocr=False, ocr_verified=False,
           duplicate_reason=None, url_checker=None):
    """Decide one record. Returns dict with status/confidence/reasons/provenance.

    Mutates ``row`` only by normalizing date fields to ISO (strict parse).
    """
    config = getattr(source, "config", None) or {}
    verification = config.get("verification_status")
    schema = category_schema(category)
    reasons = []

    date_issues = normalize_row_dates(category, row)
    reasons.extend(f"invalid_date:{issue}" for issue in date_issues)

    ok, issues, completeness = quality_gate(category, row, url_checker=url_checker)
    if not ok:
        reasons.extend(f"quality_gate:{issue}" for issue in issues)
    if completeness < COMPLETENESS_THRESHOLD:
        reasons.append(f"incomplete_fields:completeness={completeness:.2f}<{COMPLETENESS_THRESHOLD}")

    if needs_ocr and not ocr_verified:
        reasons.append("ocr_unverified")
    if config.get("ocr_detail") and verification == "needs-review" and not ocr_verified \
            and not row.get(schema["deadline"]):
        reasons.append("ocr_dependent_deadline_missing")

    source_score = {"verified": 1.0, "needs-review": 0.7, "blocked": 0.0}.get(verification, 0.5)
    if verification == "blocked":
        reasons.append("source_blocked")
    elif verification == "needs-review":
        classified, class_reasons = classify(category, row, config)
        if not classified:
            reasons.append("source_needs_review")
            reasons.extend(class_reasons)
        if not row.get(schema["deadline"]):
            reasons.append("source_needs_review_deadline_missing")
    elif verification is None:
        # Unverified source: only a complete, gate-passing record may pass,
        # and confidence cap below keeps most held.
        source_score = 0.6

    if config.get("egypt_filter_at_import"):
        country = str(row.get(schema["country"], "") if schema["country"] else "")
        if "EG" not in country.upper() and not any(e in _text(row) for e in EGYPT_EVIDENCE):
            reasons.append("egypt_eligibility_unconfirmed")

    # Date gate at decision time (not only export): an already-expired
    # deadline/start date can never auto-approve.
    today = datetime.now(timezone.utc).date().isoformat()
    for column in (schema["deadline"], "Start Date (required)"):
        value = str(row.get(column) or "")[:10]
        if re.fullmatch(r"\d{4}-\d{2}-\d{2}", value) and value < today:
            reasons.append(f"expired:{column}={value}")
            break

    if duplicate_reason:
        reasons.append(f"duplicate_risk:{duplicate_reason}")

    confidence = round(0.55 * completeness + 0.45 * source_score, 3)
    if verification == "needs-review":
        confidence = min(confidence, 0.85)
    if confidence < CONFIDENCE_THRESHOLD:
        reasons.append(f"confidence_below_threshold:{confidence}<{CONFIDENCE_THRESHOLD}")

    status = "auto_approved" if not reasons else "auto_held"
    return {
        "status": status,
        "confidence": confidence,
        "completeness": round(completeness, 3),
        "reasons": reasons,
        "rule_version": RULE_VERSION,
        "verification_status": verification or "unverified",
        "decided_at": datetime.now(timezone.utc).isoformat(),
        "decided_by": "system",
    }

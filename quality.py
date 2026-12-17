"""Pre-export quality gates per section.

The main website import is append-only, so a bad record cannot be fixed by
re-exporting it. Records that fail a gate are quarantined to the review
queue with explicit reasons instead of reaching an export batch.
"""
import re
from datetime import date
from urllib.parse import urlsplit

from schemas import category_schema

REQUIRED = {
    # Enforced for auto-approval; missing fields auto-hold the record
    # (never a manual-review task). Mirrors the Hot Information bar:
    # tenders need deadline + sectors + applicant category.
    "tenders": ("Tender Title(required)", "Organization", "Tender URL", "Deadline",
                "Sectors", "Eligible Applicant Category"),
    "grants": ("Grant Title", "Organization (required)", "Organization Official Link(required)",
               "Grant Official Link(required)", "Eligible Country/ Countries (required)",
               "Sector (required)", "Deadline"),
    "events": ("Event Name(required)", "Description(required)", "Start Date (required)",
               "Event Location (required)"),
    "programs": ("Program Title", "Organizer", "Program Official Link", "Application Deadline"),
    "competitions": ("Competition Title", "Organization", "Competition Official Link",
                     "Prize Amount (required)", "Application Deadline"),
}
DEADLINE_TYPES = {
    "tenders": {"Fixed Date", "Upcoming", "Date Not Announced"},
    "events": {"Fixed Date", "Upcoming", "Date Not Announced"},
    "grants": {"Fixed Date", "Rolling", "Upcoming", "Date Not Announced"},
    "programs": {"Fixed Date", "Rolling", "Upcoming", "Date Not Announced"},
    "competitions": {"Fixed Date", "Rolling", "Upcoming", "Date Not Announced"},
}
ORGANIZATION_TYPES = {"Government", "Ngo", "Institutional Donor", "Private"}
APPLICATION_METHODS = {"Offline", "Online", "Hybrid"}
CURRENCIES = {"EGP", "USD", "EUR"}
AMOUNT_FIELDS = {
    "tenders": (("Bid Bond Amount", "Bid Bond Currency"),),
    "grants": (("Grant amount (sometimes equals zero)", "Currency (if grant amount exists)"),),
    "events": (("Price (if exists)", "Currency (if price exists)"),),
    "programs": (("Program Fund Size", "Program Fund Currency"),),
    "competitions": (("Prize Amount (required)", "Currency (if Prize Amount is greater than 0)"),),
}
DATE_FIELDS = ("Deadline", "Application Deadline", "Registration Deadline",
               "Start Date", "Start Date (required)", "End Date", "Submission Deadline (if exists)")


_DATE_FORMATS = ("%Y-%m-%d", "%d/%m/%Y", "%d-%m-%Y", "%Y/%m/%d", "%d.%m.%Y")
_DIGITS = str.maketrans("٠١٢٣٤٥٦٧٨٩۰۱۲۳۴۵۶۷۸۹", "01234567890123456789")


def parse_date_strict(value):
    """Strict full-string date parse; trailing garbage is rejected.

    Accepts ISO and DD/MM/YYYY style formats, returns a date or None.
    """
    from datetime import datetime
    text = str(value).strip().translate(_DIGITS)
    for fmt in _DATE_FORMATS:
        try:
            return datetime.strptime(text, fmt).date()
        except ValueError:
            continue
    return None


def _parse_date(value):
    return parse_date_strict(value)


def normalize_row_dates(category, row):
    """Normalize date fields in-place to ISO; return issue strings."""
    issues = []
    for column in DATE_FIELDS:
        if column in row and row[column] not in (None, ""):
            parsed = parse_date_strict(row[column])
            if parsed is None:
                issues.append(f"{column}={row[column]!r}")
            else:
                row[column] = parsed.isoformat()
    return issues


def quality_gate(category, row, *, url_checker=None, today=None):
    """Return (passed, issues, completeness 0..1)."""
    schema = category_schema(category)
    issues = []
    for column in REQUIRED[category]:
        if row.get(column) in (None, ""):
            issues.append(f"missing required field: {column}")

    deadline = row.get(schema["deadline"], "")
    deadline_type = row.get("Deadline Type", "")
    if deadline_type and deadline_type not in DEADLINE_TYPES[category]:
        issues.append(f"invalid Deadline Type: {deadline_type!r}")
    if deadline_type == "Fixed Date" and not deadline:
        issues.append("Deadline Type is Fixed Date but deadline is empty")
    parsed = {}
    for column in DATE_FIELDS:
        if column in row and row[column]:
            value = _parse_date(row[column])
            if value is None:
                issues.append(f"unparseable date in {column}: {row[column]!r}")
            else:
                parsed[column] = value
    start = parsed.get("Start Date") or parsed.get("Start Date (required)")
    end = parsed.get("End Date")
    if start and end and end < start:
        issues.append("End Date is before Start Date")

    org_type = row.get("Organization Type", "")
    if org_type and org_type not in ORGANIZATION_TYPES:
        issues.append(f"invalid Organization Type: {org_type!r}")
    method = row.get("Application Method", "")
    if method and method not in APPLICATION_METHODS:
        issues.append(f"invalid Application Method: {method!r}")

    for amount_col, currency_col in AMOUNT_FIELDS[category]:
        amount, currency = row.get(amount_col, ""), row.get(currency_col, "")
        if amount not in (None, ""):
            try:
                if float(str(amount).replace(",", "")) < 0:
                    issues.append(f"negative amount in {amount_col}")
            except ValueError:
                issues.append(f"non-numeric amount in {amount_col}: {amount!r}")
            if currency and currency not in CURRENCIES:
                issues.append(f"invalid currency in {currency_col}: {currency!r}")

    link = row.get(schema["official_link"], "")
    if link:
        parts = urlsplit(str(link))
        if parts.scheme not in {"http", "https"} or not parts.hostname:
            issues.append(f"official link is not a valid URL: {link!r}")
        elif url_checker is not None and not url_checker(link):
            issues.append(f"official link not live: {link}")

    description_col = next((c for c in ("Description", "Description(required)")
                            if c in schema["columns"]), "Description")
    key_fields = [schema["title"], schema["organization"], schema["official_link"],
                  schema["deadline"], description_col]
    present = sum(1 for c in key_fields if row.get(c) not in (None, ""))
    completeness = present / len(key_fields)
    if completeness < 0.6:
        issues.append(f"completeness {completeness:.0%} below 60% threshold")
    return (not issues), issues, completeness

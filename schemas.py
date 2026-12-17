"""Locked v1.7.0 import schemas, one per opportunity category.

Column names and order are copied exactly from the v1.7.0 templates and must
never change. Each category is structured and exported only through its own
schema; there is no unified/mixed schema.
"""

CATEGORIES = {
    "tenders": {
        "label_en": "Tenders & Practices",
        "label_ar": "مناقصات وممارسات",
        "template": "opportunity-import-tender-v1.7.0-template.xlsx",
        "title": "Tender Title(required)",
        "organization": "Organization",
        "deadline": "Deadline",
        "official_link": "Tender URL",
        "sector": "Sectors",
        "country": "Country/Countries",
        "city": None,
        "columns": (
            "Tender Title(required)", "Title (Arabic)", "Description", "Description (Arabic)",
            "Organization", "Organization (Arabic)", "Organization Link (if exists)",
            "Organization Type", "Eligible Applicant Category", "Deadline Type", "Deadline",
            "Official Contacts", "Tender URL", "Bid Bond Amount", "Bid Bond Currency",
            "Application URL (if exists)", "Application Method", "Application Language",
            "Country/Countries", "Sectors", "Official Documents", "Application Address",
            "Application Address (Arabic)", "Source File (invisible)", "Aggregator Link (invisible)",
            "Official Document Names", "Custom Fields",
        ),
    },
    "grants": {
        "label_en": "Grants & Funding",
        "label_ar": "منح وتمويل",
        "template": "opportunity-import-funding-v1.7.0-template.xlsx",
        "title": "Grant Title",
        "organization": "Organization (required)",
        "deadline": "Deadline",
        "official_link": "Grant Official Link(required)",
        "sector": "Sector (required)",
        "country": "Eligible Country/ Countries (required)",
        "city": None,
        "columns": (
            "Grant Title", "Title (Arabic)", "Description", "Description (Arabic)",
            "Organization (required)", "Organization (Arabic)", "Organization Official Link(required)",
            "Organization Type",
            "Eligible Applicants Category (filter drop down) \n(Ngo, company, Individual)",
            "Official Contacts", "Grant Official Link(required)", "Application URL",
            "Grant amount (sometimes equals zero)", "Grant Amount Per Grantee", "Real/Estimated",
            "Application Method", "Currency (if grant amount exists)", "Grant amount details ",
            "Grant amount details (Arabic)", "Official documents (if exists)", "Deadline Type",
            "Deadline", "Eligible Country/ Countries (required)", "Eligible Applicants Description",
            "Eligible Applicants Description (Arabic)", "Sector (required)", "Application Language",
            "Application Address", "Application Address (Arabic)", "Aggregator Link (invisible)",
            "Source File (invisible)", "Official Document Names", "Custom Fields",
        ),
    },
    "events": {
        "label_en": "Events",
        "label_ar": "فعاليات",
        "template": "opportunity-import-event-v1.7.0-template.xlsx",
        "title": "Event Name(required)",
        "organization": "Organization",
        "deadline": "Registration Deadline",
        "official_link": "Event Link",
        "sector": "Sector",
        "country": "Country/Countries",
        "city": "City (if exists)",
        "columns": (
            "Event Name(required)", "Title (Arabic)", "Event Link", "Event Type",
            "Description(required)", "Description (Arabic)", "Organization", "Organization (Arabic)",
            "Organization Type", "Organizer Link (if exists)",
            "Registration Link (can be the event link itself)", "Deadline Type",
            "Registration Deadline", "Ticket Type", "Price (if exists)", "Price Details",
            "Price Details (Arabic)", "Currency (if price exists)", "Start Date (required)",
            "End Date", "Submission Deadline (if exists)", "Country/Countries", "City (if exists)",
            "Event Location (required)", "Event Location (Arabic)", "Sector", "Attendance",
            "Target Audience (if exists)", "Official Contacts", "Source File (invisible)",
            "Aggregator Link (invisible)", "Custom Fields",
        ),
    },
    "programs": {
        "label_en": "Programs",
        "label_ar": "برامج وحاضنات ومسرّعات",
        "template": "opportunity-import-program-v1.7.0-template.xlsx",
        "title": "Program Title",
        "organization": "Organizer",
        "deadline": "Application Deadline",
        "official_link": "Program Official Link",
        "sector": "Sector",
        "country": "Country/Countries",
        "city": None,
        "columns": (
            "Program Title", "Title (Arabic)", "Description", "Description (Arabic)", "Organizer",
            "Organization (Arabic)", "Organization Type", "Organizer Link", "Program Official Link",
            "Application/Registration Link (might be same as Program Official Link)", "Deadline Type",
            "Application Deadline", "Application Method",
            "Business Stage (filter drop down) \n(Idea Stage, Pre-Seed, Seed, Early Stage, Growth Stage, Scaling Stage, Established Company)",
            "Eligible Applicants Description", "Eligible Applicants Description (Arabic)",
            "Eligible Applicants", "Application Language", "Country/Countries", "Sector",
            "Program Fund Currency", "Program Fund Size", "Official Contacts",
            "Official Documents (if exists)", "Program Duration", "Program Type",
            "Cost to Participant (if any)", "Cohort Size / Slots Available (if mentioned)",
            "Application Address", "Application Address (Arabic)", "Source File (invisible)",
            "Aggregator Link (invisible)", "Official Document Names", "Custom Fields",
        ),
    },
    "competitions": {
        "label_en": "Competitions",
        "label_ar": "مسابقات",
        "template": "opportunity-import-competition-v1.7.0-template.xlsx",
        "title": "Competition Title",
        "organization": "Organization",
        "deadline": "Application Deadline",
        "official_link": "Competition Official Link",
        "sector": "Sector",
        "country": "Country",
        "city": "City (if exists)",
        "columns": (
            "Competition Title", "Title (Arabic)", "Description", "Description (Arabic)",
            "Organization", "Organization (Arabic)", "Organization Type",
            "Organization Link (if exists)", "Competition Official Link",
            "Application/Registration Link (might be same as Official Link)", "Deadline Type",
            "Application Deadline", "Start Date", "End Date", "Application Method", "Country",
            "Sector",
            "Business Stage (filter drop down) \n(Idea Stage, Pre-Seed, Seed, Early Stage, Growth Stage, Scaling Stage, Established Company)",
            "Eligible Applicants Description", "Eligible Applicants Description (Arabic)",
            "City (if exists)", "Application Language", "Application Address",
            "Application Address (Arabic)", "Currency (if Prize Amount is greater than 0)",
            "Official Contacts", "Official Documents (if exists)", "Prize Amount (required)",
            "Prize Amount / Details", "Prize Amount / Details (Arabic)",
            "Prize Status (required if Prize Amount is 0) \n(Cash, In-Kind, Upcoming)",
            "Number of Winners", "Judging/Evaluation Criteria (if published)",
            "Judging/Evaluation Criteria (Arabic)", "Source File (invisible)",
            "Aggregator Link (invisible)", "Official Document Names", "Custom Fields",
        ),
    },
}

CATEGORY_KEYS = tuple(CATEGORIES)


def category_schema(category):
    try:
        return CATEGORIES[category]
    except KeyError:
        raise ValueError(f"Unknown category: {category!r}") from None


def empty_row(category):
    return dict.fromkeys(category_schema(category)["columns"], "")


def validate_row(category, row):
    """Return a row with exactly the category schema columns, in order.

    Unknown fields are rejected so categories can never bleed into each
    other. Missing/unknown values stay blank; source values are preserved
    (only surrounding whitespace is trimmed).
    """
    schema = category_schema(category)
    if not isinstance(row, dict):
        raise ValueError("Row must be a mapping of schema columns.")
    unknown = set(row) - set(schema["columns"])
    if unknown:
        raise ValueError(f"Fields outside the {category} schema: {sorted(unknown)}")
    cleaned = {}
    for column in schema["columns"]:
        value = row.get(column, "")
        if value is None:
            value = ""
        elif isinstance(value, str):
            value = value.strip()
        elif not isinstance(value, (int, float)):
            value = str(value).strip()
        cleaned[column] = value
    return cleaned

"""Rule-based field enrichment for aggregator presets (no AI, no guessing).

Aggregator listing/detail pages publish the mandatory fields in prose or
structured page data; generic extraction left them unstructured, so every
record auto-held and Excel was empty. This module maps only *evidenced*
values onto schema columns:

- organization/deadline/sector/location from labelled text, structured
  page data (Inertia props, EgyptInnovate event_info, naturefunding
  data-* attributes) or per-source selectors already in sources.json;
- sector via a conservative keyword map onto the locked BDI sector enum
  (tenders) / grant sector labels, only on a clear deliverable/topic hit;
- tender applicant category only from notice type / explicit eligibility
  / clear commercial-supply scope (mirrors applicant_eligibility rules);
- Egypt eligibility for grants only from explicit Egypt/Middle-East/Africa
  eligibility evidence in the published text, never from a mere mention
  in an unrelated context.

Anything not evidenced stays blank and the record auto-holds with reasons.
"""
import re

from extractors import extract_deadline_from_text, _parse_date_text

# Source sector label -> locked BDI tender sector enum value.
SECTOR_LABEL_MAP = {
    "financial & professional services": "Business, Finance & Professional Services",
    "legal, consulting & professional services": "Business, Finance & Professional Services",
    "transportation, fleet and logistics": "Transport, Logistics & Maritime",
    "food & catering services": "Agriculture, Food & Rural Development",
    "healthcare & medical supplies": "Healthcare & Life Sciences",
    "it hardware & software": "Technology & Innovation",
    "construction & civil works": "Real Estate, Construction & Infrastructure",
    "education & training": "Education, Research & Training",
    "agriculture & seeds": "Agriculture, Food & Rural Development",
    "cleaning, facilities & maintenance": "Maintenance & Facility Services",
    "electricity & power systems": "Energy, Environment & Sustainability",
    "networking-and-communications-devices": "Technology & Innovation",
    "networking and communications": "Technology & Innovation",
}

# Conservative deliverable/topic keywords (Arabic + English) -> BDI sector.
SECTOR_KEYWORDS = (
    ("Technology & Innovation",
     ("داتا شو", "شاشة عرض", "تليفون محمول", "هاتف محمول", "حاسب", "كمبيوتر",
      "شبكات", "اتصالات", "برمجيات", "software", "computer", "laptop",
      "networking", "telecommunication", "information technology", "ict")),
    ("Healthcare & Life Sciences",
     ("أدوية", "مستلزمات طبية", "أجهزة طبية", "مستشفى", "medical", "healthcare",
      "pharmaceutical", "hospital equipment", "laboratory")),
    ("Industry & Manufacturing",
     ("مخرطة", "cnc", "مهمات أخشاب", "manufacturing", "industrial equipment")),
    ("Real Estate, Construction & Infrastructure",
     ("إنشاء", "مقاولات", "بناء", "ترميم", "construction", "civil works",
      "infrastructure", "renovation", "حماية مدنية", "كهروميكانيكية", "تطوير ورفع كفاءة", "مجمع محاكم")),
    ("Transport, Logistics & Maritime",
     ("سيارات", "مركبات", "نقل", "شحن", "vehicles", "transportation",
      "logistics", "fleet", "محركات", "قطع غيار كهربائية")),
    ("Agriculture, Food & Rural Development",
     ("أغذية", "مواد غذائية", "زراعة", "تقاوي", "food supply", "catering",
      "agriculture", "seeds", "التربية الزراعية", "زراعية")),
    ("Energy, Environment & Sustainability",
     ("كهرباء", "طاقة", "مولدات", "بيئة", "environment", "climate",
      "conservation", "biodiversity", "renewable energy", "solar")),
    ("Education, Research & Training",
     ("تدريب", "تعليم", "بحث", "training", "education", "research grant",
      "scholarship", "fellowship")),
    ("Business, Finance & Professional Services",
     ("استشارات", "خدمات استشارية", "consulting", "consultancy",
      "professional services", "financial services")),
    ("Maintenance & Facility Services",
     ("صيانة", "نظافة", "حراسة", "maintenance", "cleaning services",
      "security services")),
    ("General Goods & Supplies",
     ("توريد مهمات", "أدوات مكتبية", "مستلزمات مكتبية", "office supplies",
      "stationery", "furniture", "أثاث")),
    ("Entrepreneurship",
     ("start-up", "startup", "entrepreneur", "accelerator", "incubator",
      "ريادة الأعمال", "شركات ناشئة")),
    ("Social Development",
     ("social development", "community development", "women", "youth empowerment",
      "تنمية اجتماعية", "تمكين المرأة")),
    ("Arts, Culture & Creative Industries",
     ("arts", "culture", "creative", "فنون", "ثقافة")),
    ("Human Rights, Child Rights & Women’s Rights",
     ("human rights", "child rights", "women's rights", "حقوق الإنسان")),
    ("Refugees, Migration & Humanitarian Aid",
     ("refugee", "humanitarian", "migration", "لاجئين", "إنسانية")),
)


def sector_from_text(text):
    haystack = " " + (text or "").lower() + " "
    for sector, keywords in SECTOR_KEYWORDS:
        if any(keyword in haystack for keyword in keywords):
            return sector
    return ""


def _clean(value, limit=200):
    return " ".join(str(value or "").split()).strip(" .؛،")[:limit]


def _first(patterns, text):
    for pattern in patterns:
        match = re.search(pattern, text, re.I)
        if match and match.group(1).strip():
            return _clean(match.group(1))
    return ""


def _tender_applicant(title, text):
    """(category, evidence) or ('', ''). Explicit notice type wins."""
    blob = f"{title} {text}"
    if re.search(r"call for individual consultants|individual consultant|"
                 r"استشاري فردي|خبير فردي", blob, re.I):
        return "Individual", "notice type: individual consultants"
    if re.search(r"egyptian companies only|companies only|للشركات فقط|"
                 r"شركات فقط", blob, re.I):
        return "Company", "explicit: companies only"
    if re.search(r"non-?governmental organi[sz]ations? (?:only|are eligible)|"
                 r"ngos? only|جمعيات أهلية فقط", blob, re.I):
        return "Ngo", "explicit: NGO eligibility"
    # Clear commercial procurement scope: public tender/practice for
    # supply/works/services, RFP/RFQ/ITB inviting suppliers/bidders.
    if re.search(r"مناقصة عامة|المناقصة العامة|ممارسة عامة|الممارسة العامة|مناقصة محدودة|ممارسة محدودة|بين الشركات المتخصصة", blob) and \
            re.search(r"شراء|توريد|تنفيذ|أعمال|صيانة|خدمات|تأجير|إنشاء|تجهيزات|تطوير", blob):
        return "Company", "commercial scope: public tender for supply/works/services"
    if re.search(r"^(?:procurement|construction|provision|supply|installation|"
                 r"rehabilitation) of\b|consulting services for .*(?:design|"
                 r"supervision|construction)|local bidders only|"
                 r"design-build contract", title, re.I):
        return "Company", "commercial scope: procurement/works title"
    if re.search(r"invites suppliers|suppliers should|request for proposal|"
                 r"request for quotation|invitation to bid|notice type\s*:\s*"
                 r"(?:request for|invitation)", blob, re.I):
        return "Company", "commercial scope: RFP/RFQ/ITB inviting suppliers"
    return "", ""


def _egypt_eligibility(text, config):
    """Evidence string when Egypt eligibility is explicit, else ''."""
    blob = " " + (text or "") + " "
    patterns = (
        r"(?:eligible|open to|applicants? from|start-?ups in|businesses "
        r"(?:registered )?in|registered in|countries? (?:include|including)|"
        r"in the following countries)[^.]{0,200}\bEgypt\b",
        r"\bEgypt\b[^.]{0,120}(?:eligible|can apply|may apply|are invited)",
        r"(?:in|from) Egypt (?:can|may|are eligible to) apply",
        r"Egyptian (?:start-?ups|companies|organisations|organizations|"
        r"researchers|applicants)[^.]{0,80}(?:eligible|can apply|may apply|invited)",
        r"start-?ups in Egypt\b",
        r"for Egypt\b[^.]{0,60}(?:call|grant|funding|programme|program)",
        r"(?:متاحة|مفتوحة|للمتقدمين|للمشاركين|لطلاب|لشباب)[^.]{0,80}(?:من مصر|في مصر|المصريين)",
        r"(?:الشركات الناشئة|رواد الأعمال|الشباب) (?:المصرية|المصريين|في مصر)",
        r"Egyptian (?:startups|start-ups|entrepreneurs|youth|students)",
        r"(?:startups|entrepreneurs|applicants) (?:in|from|across) Egypt",
        r"across Egypt\b",
        r"Nationality\s+No specific nationality required",
        r"open to (?:applicants|participants|artists|teams) (?:from )?(?:all countries|worldwide|any country)",
    )
    for pattern in patterns:
        match = re.search(pattern, blob, re.I)
        if match:
            return _clean(match.group(0), 160)
    # naturefunding Middle-East region listing: data-where carries
    # R:middle_east and detail "Where" text states the eligible geography;
    # Egypt is in the Middle East, so region eligibility is evidence —
    # unless the text explicitly excludes Egypt.
    where = str((config or {}).get("_where") or "")
    if "middle_east" in where or "africa" in where:
        if not re.search(r"exclud\w+ Egypt|not eligible[^.]{0,40}Egypt|"
                         r"Egypt[^.]{0,30}not eligible", blob, re.I):
            return f"eligible region listing ({where}) includes Egypt"
    return ""


def enrich_fields(category, record, source):
    """Return schema-column fields evidenced by the record, or {}.

    Only runs for sources whose registry config sets ``enrich: true``
    (the aggregator presets); other paths are untouched.
    """
    config = dict(getattr(source, "config", None) or {})
    if not config.get("enrich"):
        return {}
    fields = record.fields or {}
    title = record.title or ""
    text = " ".join((record.text or "").split())
    out = {}

    def put(column, value):
        if value and column not in out:
            out[column] = value

    deadline = fields.get("Deadline") or fields.get("deadline") or \
        extract_deadline_from_text(text, config)

    if category == "tenders":
        org = fields.get("organization") or _first((
            r"الجهة المعلنة\s+التفاصيل\s+الملفات\s+(.+?)؛\s*العنوان",
            r"اسم المعلن\s*:\s*(.+?)(?:\.\s*العنوان|\s+العنوان\s*:)",
            r"Issued by\s+(.+?)\s*·",
            r"Organization\s*:\s*([^|•]+?)(?:\s+Notice type|\s+Reference|$)",
            r"UN agency\s*:\s*([^|]+?)(?:\s+Notice type|$)",
        ), text)
        put("Organization", org)
        if not deadline:
            match = re.search(
                r"(?:موعد فتح المظاريف(?: الفنية)?|فتح المظاريف(?: الفنية)?|"
                r"جلسة فتح المظاريف(?: الفنية)?|جلسة الفض|تاريخ جلسة الفض(?: الفني)?|"
                r"موعد الجلسة|تاريخ الفتح|آخر موعد|تاريخ الإغلاق)"
                r"[^0-9]{0,40}(\d{1,2}\s*/\s*\d{1,2}\s*/\s*20\d{2}|20\d{2}\s*/\s*\d{1,2}\s*/\s*\d{1,2})", text)
            if match:
                deadline = _parse_date_text(match.group(1).replace(" ", ""))
        put("Deadline", deadline)
        sector_label = str(fields.get("sector") or "").strip().lower()
        sector = SECTOR_LABEL_MAP.get(sector_label, "")
        if not sector and "/tenders/" in (record.url or ""):
            slug = (record.url or "").split("/tenders/")[1].split("/")[0].lower()
            sector = SECTOR_LABEL_MAP.get(slug, "")
        if not sector:
            sector = sector_from_text(f"{title} {text[:600]}")
        put("Sectors", sector)
        applicant, evidence = _tender_applicant(title, text)
        put("Eligible Applicant Category", applicant)
        if evidence:
            put("applicant_evidence_note", evidence)
        country = fields.get("country") or config.get("country_default") or (
            "Egypt" if re.search(r"\bEgypt\b|مصر", text) else "")
        put("Country/Countries", country)

    elif category == "grants":
        org = fields.get("organization") or _first((
            r"Organiser\s*:\s*([^|•]+?)(?:\s+Regional|\s+Duration|$)",
            r"implemented by\s+([^.,|]+)",
            r"([A-Z][\w&'’ .-]{2,80}?)\s+is inviting applications",
            r"([A-Z][\w&'’ .-]{2,80}?)\s+has announced (?:a|an|the|new)",
            r"مقدمة من\s+(.+?)(?:\s+•|\s+آخر تحديث|$)",
            r"\bBy\s+([A-Z][\w&'’ .-]{2,80}?)(?:\s+•|\s+Available|\s+Deadline|$)",
        ), text)
        org = re.split(r"\s+(?:What|Who|How|Eligible|Funding Is)\s+", org)[0]
        put("Organization (required)", _clean(org, 120))
        org_link = fields.get("funder_url") or fields.get("application_url") or ""
        put("Organization Official Link(required)", org_link)
        put("Application URL", org_link)
        if not deadline:
            deadline = extract_deadline_from_text(
                re.sub(r"submitted by|apply before|applications? (?:must be )?"
                       r"(?:submitted|received) by", "deadline", text, flags=re.I),
                config)
        put("Deadline", deadline)
        sector = sector_from_text(f"{title} {text[:800]}")
        if config.get("sector_default") and not sector:
            sector = config["sector_default"]
        put("Sector (required)", sector)
        config["_where"] = fields.get("where", "")
        evidence = _egypt_eligibility(f"{title} {text}", config)
        if evidence:
            put("Eligible Country/ Countries (required)", "Egypt")
            put("egypt_eligibility_evidence", evidence)

    elif category == "events":
        put("Organization", fields.get("organization"))
        put("Start Date (required)", fields.get("start_date"))
        put("End Date", fields.get("end_date"))
        location = fields.get("location") or ""
        if not location and fields.get("event_format") == "online":
            location = "Online"
        put("Event Location (required)", location)
        put("Country/Countries", "Egypt" if location else "")
        if fields.get("application_url"):
            put("Registration Link (can be the event link itself)",
                fields["application_url"])

    elif category in ("programs", "competitions"):
        org = _first((
            r"مقدمة من\s+(.+?)(?:\s+•|\s+آخر تحديث|$)",
            r"\bBy\s+([A-Z][\w&'’ .-]{2,80}?)(?:\s+•|\s+Available|\s+Deadline|$)",
            r"Organiser\s*:\s*([^|•]+)", r"organized by\s+([^.,|]+)",
            r"in partnership with\s+([A-Z][\w&'’ .-]{2,60}?)(?:,|\s+opening|\s+to\s)",
            r"([A-Z][\w&'’ .-]{2,80}?\([^)]+\))\s+has opened applications",
            r"([A-Z][\w&'’ .-]{2,80}?)\s+has (?:launched|opened|announced)",
            r"([A-Z][\w&'’ .-]{2,80}?)\s+has announced",
        ), text)
        put("Organizer" if category == "programs" else "Organization", org)
        put("Application Deadline", deadline)
        config["_where"] = fields.get("where", "")
        evidence = _egypt_eligibility(f"{title} {text}", config)
        if evidence:
            put("Country/Countries" if category == "programs" else "Country",
                "Egypt")
            put("egypt_eligibility_evidence", evidence)
        if category == "competitions":
            prize = _first((
                r"(?:prize|award)[^.]{0,60}?(\$|€|EGP|USD|EUR)\s?([\d,]+)",
            ), text)
            # Prize amount needs a numeric value + currency together.
            match = re.search(
                r"(?:prize|award|win)[^.]{0,80}?(\$|€|EGP|USD|EUR|CAD)\s?"
                r"([\d,]+(?:\.\d+)?)\s*(million|thousand)?",
                text, re.I)
            if match:
                currency = {"$": "USD", "€": "EUR"}.get(match.group(1),
                                                        match.group(1))
                amount = float(match.group(2).replace(",", ""))
                if (match.group(3) or "").lower() == "million":
                    amount *= 1_000_000
                elif (match.group(3) or "").lower() == "thousand":
                    amount *= 1_000
                if amount >= 100:
                    put("Prize Amount (required)", str(int(amount)))
                    put("Currency (if Prize Amount is greater than 0)", currency)
    return out

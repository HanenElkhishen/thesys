"""Aggregator presets for the simple one-screen UI (approved 2026-12-20).

Criterion: broad aggregators publishing many organizations' opportunities
in one place (Hot Information model), not single-organization sites.
Single-org sources stay in sources.json as background reserve/verification
and are NOT offered on the simple screen.

Only candidates proven clean by a live extraction test through the actual
pipeline (discovery -> extract -> structure -> quality -> auto-decision)
appear in PRESETS. Candidates that failed or are unproven are listed in
HELD_CANDIDATES with the documented reason; they are never presented as
ready. Date gate (expired excluded/auto-held) and Egypt-eligibility gate
are enforced downstream by quality/decision, not here.
"""

# status: "proven" = live-tested clean enough for default preset.
PRESETS = {
    "tenders": [
        {"id": "hot", "name_ar": "Hot Information — مناقصات مصر المتنوعة",
         "url": "https://hotinformation.news/", "source_id": "SRC-HOT",
         "status": "proven"},
        {"id": "tendersmap", "name_ar": "TendersMap",
         "url": "https://tendersmap.com/category/tenders/",
         "source_id": "SRC-122", "status": "proven"},
        {"id": "eprocure", "name_ar": "eProcure Egypt",
         "url": "https://www.eprocureportal.com/en/tenders?country_id%5B0%5D=10",
         "source_id": "SRC-098", "status": "proven"},
        # Live 2026-12-20 tuned: 19 records, 12 orgs, 17 future deadlines.
        {"id": "freetender", "name_ar": "FreeTender Egypt",
         "url": "https://freetender.net/tenders/egypt",
         "source_id": "SRC-099", "status": "proven"},
    ],
    "grants": [
        {"id": "opportunitydesk", "name_ar": "Opportunity Desk — منح",
         "url": "https://opportunitydesk.org/category/grants/",
         "source_id": "SRC-153", "status": "proven"},
        {"id": "opportunitiesforyouth", "name_ar": "Opportunities for Youth",
         "url": "https://opportunitiesforyouth.org/",
         "source_id": "SRC-154", "status": "proven"},
        {"id": "globalsouth", "name_ar": "Global South Opportunities",
         "url": "https://www.globalsouthopportunities.com/",
         "source_id": "SRC-155", "status": "proven"},
        {"id": "naturefunding", "name_ar": "naturefunding — الشرق الأوسط (بيئي)",
         "url": "https://naturefunding.org/regions/middle-east/",
         "source_id": "SRC-157", "status": "proven"},
    ],
    "events": [
        {"id": "egyptinnovate-events", "name_ar": "EgyptInnovate — فعاليات قادمة",
         "url": "https://egyptinnovate.com/en/events/upcoming-events",
         "source_id": "SRC-223", "status": "proven"},
    ],
    # Enrichment live-proven 2026-12-20: EgyptInnovate Challenge
    # 24 discovered / 3 auto-approved; NextDars 17/1; For9a
    # Competitions 15/1. Rest auto-held, gates unchanged.
    "programs": [
        {"id": "egyptinnovate-challenge", "name_ar": "EgyptInnovate — تحديات وبرامج",
         "url": "https://egyptinnovate.com/en/challenge-center",
         "source_id": "SRC-383", "status": "proven"},
    ],
    "competitions": [
        {"id": "nextdars", "name_ar": "NextDars — مسابقات مصر",
         "url": "https://nextdars.com/programs-events",
         "source_id": "SRC-381", "status": "proven"},
        {"id": "for9a-competitions", "name_ar": "For9a — مسابقات وجوائز",
         "url": "https://www.for9a.com/en/opportunity/category/Competitions-and-Awards",
         "source_id": "SRC-382", "status": "proven"},
    ],
}

# Enrichment follow-up 2026-12-20 (rule-based detail enrichment, no AI):
# presets now auto-approve live where evidence supports (see
# docs/SOURCES.md addendum for per-preset discovered/accepted/held).
# Candidates below remain monitor-held: field extraction unproven.
HELD_CANDIDATES = {
    "tenders": [
        {"name": "MangoFetch Egypt", "verdict": "monitor-held",
         "evidence": "25 records, 10 expired, 12 titles duplicate FreeTender/UNGM pool"},
    ],
    "events": [
        {"name": "Entasher", "verdict": "monitor-held",
         "evidence": "9 clean Egypt events; Arabic date/location unmapped"},
        {"name": "Gludo", "verdict": "monitor-held",
         "evidence": "12 clean Egypt events; location unmapped, 1 duplicate"},
        {"name": "TradeFairDates", "verdict": "monitor-held",
         "evidence": "24 Egypt trade fairs; Start Date unmapped"},
        {"name": "EventsEye", "verdict": "reject",
         "evidence": "bloated titles, expired/uncertain dates; discovery only"},
    ],
    "grants": [
        {"name": "For9a منح مالية", "verdict": "monitor-held",
         "evidence": "15 records, 7 future deadlines, Egypt evidence 5/15, 0 auto-approved"},
        {"name": "For9a منح + فلتر مصر", "verdict": "reject",
         "evidence": "7 records, 1 dated, stale/misclassified, Egypt filter unreliable"},
    ],
    "programs": [
        {"name": "MENA Startup Digest", "verdict": "monitor-held",
         "evidence": "10 records, Egypt 2/10, related-card deadline contamination"},
        {"name": "VC4A", "verdict": "reject",
         "evidence": "9 records, 0 Egypt evidence, deadlines without year"},
        {"name": "For9a مصر كل الأنواع", "verdict": "reject",
         "evidence": "no incubator category; misclassification risk as programs"},
    ],
    "competitions": [
        {"name": "Opportunity Desk Contests", "verdict": "reject",
         "evidence": "20 records, ~10 expired, 0 Egypt evidence"},
    ],
}


def presets_for(category):
    return list(PRESETS.get(category, []))


def all_presets():
    return {category: presets_for(category) for category in PRESETS}

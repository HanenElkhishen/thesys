# Quality Report — The System

Generated 2026-12-20 by `scripts/quality_report.py` from a real run over `sources.json`, `golden_dataset.json`, and the adapter-verification evidence. Numbers are measured, not estimated; unknowns stay unknown.

## Source registry: tested vs registered-only

Total registered sources: **320** (enabled 102, tested 160, registered-only 160). A source counts as *tested* only when its registry config carries a verification status / verified sample counts from the adapter verification run; the rest are registered but unproven and must not be treated as publish-ready.

| Category | Total | Enabled | Tested | Registered-only | Verification | Authority |
|---|---|---|---|---|---|---|
| competitions | 6 | 2 | 3 | 3 | needs-review:3, unverified:3 | L1:1, L3:2, L4:3 |
| events | 57 | 9 | 15 | 42 | blocked:2, needs-review:8, unverified:42, verified:5 | L1:16, L3:28, L4:8, L5:5 |
| grants | 83 | 34 | 45 | 38 | blocked:2, needs-review:25, unverified:38, verified:18 | L1:4, L2:2, L3:41, L4:23, L5:13 |
| programs | 52 | 10 | 26 | 26 | blocked:7, needs-review:16, unverified:26, verified:3 | L1:10, L3:23, L4:16, L5:3 |
| tenders | 122 | 47 | 71 | 51 | blocked:9, needs-review:31, unverified:51, verified:31 | L1:11, L2:3, L3:51, L4:28, L5:29 |

Authority: official+verified=5, official+needs-review=4, official unverified / aggregator verified=3, aggregator needs-review=2, aggregator unverified / blocked=1.

Adapters: hot_information=1, html_detail=34, html_listing=247, json_api=12, rss=1, wordpress_api=25.

## Golden dataset metrics

Golden items: **53** evidence-reviewed records (competitions=7, events=10, grants=12, programs=10, tenders=14), built only from adapter-verification samples and monthly evidence; unrecorded fields are null, never invented.

| Metric | Result | Scope / honesty note |
|---|---|---|
| Classification accuracy (title+org keywords) | 90.6% (48/53) | Source category is NOT used as a feature; Arabic tender titles without category keywords are the main miss class. |
| Field precision / recall (normalization round-trip) | P=1.000 R=1.000 F1=1.000 (tp=191 fp=0 fn=0) | Measures normalize_value round-trip of evidence values, NOT live extraction accuracy. |
| Duplicate-pair accuracy (all golden pairs) | 100.00% (tp=53 fp=0 tn=1378 fn=0, uncertain auto-held=1) | All golden pairs plus one derived mirror-URL variant per item as expected duplicate (golden has no natural duplicates); differing title numbers/deadlines are never duplicates. |
| Entity resolution | 53 clusters, 0 duplicate, 1 uncertain pair(s) auto-held | Uncertain pairs are held automatically; no manual review task. |
| Gate on minimal golden rows (title/org/url/date only) | NeedsReview=27, Rejected=26 | Expected: minimal rows lack mandatory schema fields/provenance, so they auto-hold or reject (expired) instead of exporting. |

Classification confusion (golden -> predicted): competitions->competitions=5, competitions->events=2, events->None=1, events->competitions=1, events->events=8, grants->grants=11, grants->programs=1, programs->programs=10, tenders->tenders=14.

## Coverage example: adapter verification

| Evidence file | Sources reviewed (discovered) | Processed (non-blocked) | Failed (blocked) | Samples verified | Coverage |
|---|---|---|---|---|---|
| adapter_verification_p1.json | 98 | 91 | 7 | 362 | 92.9% (complete=False) |
| adapter_verification_p2_rest.json | 54 | 41 | 13 | 129 | 75.9% (complete=False) |

Aggregate: discovered=152 processed=132 failed=20 pending=0 coverage=86.8% complete=False — a crawl/verification with any failed item is never reported complete.

## Gate policy (no manual review)

- **Accepted**: all mandatory fields Valid with supporting provenance, no conflicts, score >= threshold, not expired / auction / other-category. Only Accepted is exportable.
- **NeedsReview**: auto-held, excluded from export, re-evaluated automatically on rescan. It is never a human task queue.
- **Rejected**: auction, other-category, expired deadline, or a conflicting mandatory field. A high score can never override a mandatory failure.
- Cross-source conflicts resolve to the most authoritative evidence (authority > verification > recency > completeness), never to a majority of weaker sources; superseded values are kept in field history and every source reference is retained.

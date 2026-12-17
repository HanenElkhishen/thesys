#!/usr/bin/env python3
"""Generate docs/QUALITY_REPORT.md from a real run over the registry,
the golden dataset, and the adapter-verification evidence counts.

Usage: python3 scripts/quality_report.py [--evidence-dir DIR]
Nothing here is estimated: every number comes from sources.json,
golden_dataset.json, or the adapter verification JSON files.  If the
evidence directory is absent, that section says so instead of guessing.
"""
import argparse
import json
import sys
from collections import Counter
from datetime import date
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

from quality_pipeline import (CrawlCoverage, crawl_coverage_metric,
                              evaluate_golden, registry_stats,
                              source_registry_entry)

DEFAULT_EVIDENCE = Path.home() / "workspace/projects/bdi-source-evaluation"


def adapter_coverage(evidence_dir):
    """Coverage example from adapter-verification counts (real files)."""
    coverages, detail = [], []
    for name in ("adapter_verification_p1.json",
                 "adapter_verification_p2_rest.json"):
        path = Path(evidence_dir) / name
        if not path.exists():
            detail.append((name, None))
            continue
        data = json.loads(path.read_text(encoding="utf-8"))
        sources = data.get("sources") or []
        blocked = sum(1 for s in sources if s.get("status") == "blocked")
        samples = sum(len(s.get("samples_verified") or []) for s in sources)
        records = sum(s.get("records_found") or 0 for s in sources)
        # Reviewed sources = discovered; non-blocked = processed;
        # blocked = failed (therefore never "complete").
        coverage = CrawlCoverage(
            discovered=len(sources), processed=len(sources) - blocked,
            failed=blocked, skipped=0, source_id=name)
        coverages.append(coverage)
        detail.append((name, {"sources": len(sources), "blocked": blocked,
                               "samples_verified": samples,
                               "records_found": records,
                               "coverage": coverage.to_dict()}))
    return coverages, detail


def _table(headers, rows):
    lines = ["| " + " | ".join(headers) + " |",
             "|" + "---|" * len(headers)]
    lines += ["| " + " | ".join(str(c) for c in row) + " |" for row in rows]
    return lines


def build_report(evidence_dir=DEFAULT_EVIDENCE):
    sources = json.loads((ROOT / "sources.json").read_text(
        encoding="utf-8"))["sources"]
    stats = registry_stats(sources)
    entries = [source_registry_entry(s) for s in sources]
    golden = evaluate_golden()
    coverages, coverage_detail = adapter_coverage(evidence_dir)

    lines = [
        "# Quality Report — The System",
        "",
        f"Generated {date.today().isoformat()} by `scripts/quality_report.py` "
        "from a real run over `sources.json`, `golden_dataset.json`, and the "
        "adapter-verification evidence. Numbers are measured, not estimated; "
        "unknowns stay unknown.",
        "",
        "## Source registry: tested vs registered-only",
        "",
        f"Total registered sources: **{len(sources)}** "
        f"(enabled {sum(e['enabled'] for e in entries)}, "
        f"tested {sum(e['tested'] for e in entries)}, "
        f"registered-only {sum(not e['tested'] for e in entries)}). "
        "A source counts as *tested* only when its registry config carries a "
        "verification status / verified sample counts from the adapter "
        "verification run; the rest are registered but unproven and must not "
        "be treated as publish-ready.",
        "",
    ]
    rows = []
    for category in sorted(stats):
        s = stats[category]
        rows.append([category, s["total"], s["enabled"], s["tested"],
                     s["registered_only"],
                     ", ".join(f"{k}:{v}" for k, v in s["by_verification"].items()),
                     ", ".join(f"L{k}:{v}" for k, v in s["by_authority"].items())])
    lines += _table(["Category", "Total", "Enabled", "Tested",
                     "Registered-only", "Verification", "Authority"], rows)
    lines += ["", "Authority: official+verified=5, official+needs-review=4, "
              "official unverified / aggregator verified=3, aggregator "
              "needs-review=2, aggregator unverified / blocked=1.", ""]
    adapters = Counter(e["adapter"] for e in entries)
    lines += ["Adapters: " + ", ".join(f"{k}={v}" for k, v in
                                       sorted(adapters.items())) + ".", ""]

    cls = golden["classification"]
    fields = golden["field_normalization"]["overall"]
    dup = golden["duplicates"]
    lines += [
        "## Golden dataset metrics",
        "",
        f"Golden items: **{golden['count']}** evidence-reviewed records "
        f"({', '.join(f'{k}={v}' for k, v in golden['by_category'].items())}), "
        "built only from adapter-verification samples and monthly evidence; "
        "unrecorded fields are null, never invented.",
        "",
    ]
    lines += _table(["Metric", "Result", "Scope / honesty note"], [
        ["Classification accuracy (title+org keywords)",
         f"{cls['accuracy']:.1%} ({cls['correct']}/{cls['total']})",
         "Source category is NOT used as a feature; Arabic tender titles "
         "without category keywords are the main miss class."],
        ["Field precision / recall (normalization round-trip)",
         f"P={fields['precision']:.3f} R={fields['recall']:.3f} "
         f"F1={fields['f1']:.3f} (tp={fields['tp']} fp={fields['fp']} "
         f"fn={fields['fn']})",
         "Measures normalize_value round-trip of evidence values, NOT live "
         "extraction accuracy."],
        ["Duplicate-pair accuracy (all golden pairs)",
         f"{dup['accuracy']:.2%} (tp={dup['tp']} fp={dup['fp']} "
         f"tn={dup['tn']} fn={dup['fn']}, "
         f"uncertain auto-held={dup['uncertain_auto_held']})",
         "All golden pairs plus one derived mirror-URL variant per item "
         "as expected duplicate (golden has no natural duplicates); "
         "differing title numbers/deadlines are never duplicates."],
        ["Entity resolution",
         f"{golden['entity_resolution']['clusters']} clusters, "
         f"{golden['entity_resolution']['duplicate_clusters']} duplicate, "
         f"{golden['entity_resolution']['uncertain_pairs_auto_held']} "
         "uncertain pair(s) auto-held",
         "Uncertain pairs are held automatically; no manual review task."],
        ["Gate on minimal golden rows (title/org/url/date only)",
         ", ".join(f"{k}={v}" for k, v in
                   golden["gate_distribution_minimal_rows"].items()),
         "Expected: minimal rows lack mandatory schema fields/provenance, "
         "so they auto-hold or reject (expired) instead of exporting."],
    ])
    lines += ["", "Classification confusion (golden -> predicted): "
              + ", ".join(f"{k}={v}" for k, v in cls["confusion"].items())
              + ".", ""]

    lines += ["## Coverage example: adapter verification", ""]
    if coverages:
        rows = []
        for name, info in coverage_detail:
            if info is None:
                rows.append([name, "file not found", "-", "-", "-", "-"])
            else:
                c = info["coverage"]
                rows.append([name, info["sources"], c["processed"],
                             c["failed"], info["samples_verified"],
                             f"{c['coverage_ratio']:.1%} "
                             f"(complete={c['complete']})"])
        lines += _table(["Evidence file", "Sources reviewed (discovered)",
                         "Processed (non-blocked)", "Failed (blocked)",
                         "Samples verified", "Coverage"], rows)
        metric = crawl_coverage_metric(coverages)
        agg = metric["aggregate"]
        lines += ["", f"Aggregate: discovered={agg['discovered']} "
                  f"processed={agg['processed']} failed={agg['failed']} "
                  f"pending={agg['pending']} "
                  f"coverage={agg['coverage_ratio']:.1%} "
                  f"complete={agg['complete']} — a crawl/verification with "
                  "any failed item is never reported complete.", ""]
    else:
        lines += ["Adapter-verification evidence files were not found under "
                  f"`{evidence_dir}`; coverage is reported as unknown rather "
                  "than estimated.", ""]

    lines += [
        "## Gate policy (no manual review)",
        "",
        "- **Accepted**: all mandatory fields Valid with supporting "
        "provenance, no conflicts, score >= threshold, not expired / "
        "auction / other-category. Only Accepted is exportable.",
        "- **NeedsReview**: auto-held, excluded from export, re-evaluated "
        "automatically on rescan. It is never a human task queue.",
        "- **Rejected**: auction, other-category, expired deadline, or a "
        "conflicting mandatory field. A high score can never override a "
        "mandatory failure.",
        "- Cross-source conflicts resolve to the most authoritative "
        "evidence (authority > verification > recency > completeness), "
        "never to a majority of weaker sources; superseded values are "
        "kept in field history and every source reference is retained.",
        "",
    ]
    return "\n".join(lines)


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--evidence-dir", default=str(DEFAULT_EVIDENCE))
    parser.add_argument("--out", default=str(ROOT / "docs/QUALITY_REPORT.md"))
    args = parser.parse_args()
    report = build_report(args.evidence_dir)
    out = Path(args.out)
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(report, encoding="utf-8")
    print(f"wrote {out} ({len(report)} chars)")


if __name__ == "__main__":
    main()

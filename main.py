"""End-to-end runner for the Public Procurement & Government Tender Anomaly Detector."""

import argparse
import textwrap
from pathlib import Path

from src.audit_engine import AuditEngine
from src.exceptions import PortalFetchError
from src.extractor import TenderRegexExtractor
from src.scraper import TenderPortalScraper
from src.storage import ComplianceFileStore

PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_RAW_HTML_DIR = PROJECT_ROOT / "data" / "raw_html"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
DEFAULT_SAMPLE_PORTALS_DIR = PROJECT_ROOT / "data" / "sample_portals"


def format_table(
    headers: list[str],
    rows: list[list[object]],
    right_align_cols: set[int] | None = None,
    max_col_widths: dict[int, int] | None = None,
) -> str:
    """Render headers and rows as a clean, aligned ASCII bordered table."""
    right_align = right_align_cols or set()
    max_widths = max_col_widths or {}

    # Convert cells and wrap long text if max_col_widths is set for a column
    wrapped_rows: list[list[list[str]]] = []
    for row in rows:
        wrapped_cells: list[list[str]] = []
        for idx, val in enumerate(row):
            text = str(val)
            limit = max_widths.get(idx)
            if limit and len(text) > limit:
                lines = textwrap.wrap(text, width=limit) or [""]
            else:
                lines = [text]
            wrapped_cells.append(lines)
        wrapped_rows.append(wrapped_cells)

    col_widths = [len(h) for h in headers]
    for wrapped_cells in wrapped_rows:
        for idx, lines in enumerate(wrapped_cells):
            for line in lines:
                if len(line) > col_widths[idx]:
                    col_widths[idx] = len(line)

    border = "+" + "+".join("-" * (w + 2) for w in col_widths) + "+"

    def render_line(values: list[str], is_header: bool = False) -> str:
        padded = []
        for idx, val in enumerate(values):
            w = col_widths[idx]
            if not is_header and idx in right_align:
                padded.append(f" {val:>{w}} ")
            else:
                padded.append(f" {val:<{w}} ")
        return "|" + "|".join(padded) + "|"

    out = [border, render_line(headers, is_header=True), border]
    for wrapped_cells in wrapped_rows:
        height = max(len(lines) for lines in wrapped_cells)
        for line_idx in range(height):
            line_vals = [
                wrapped_cells[col_idx][line_idx] if line_idx < len(wrapped_cells[col_idx]) else ""
                for col_idx in range(len(headers))
            ]
            out.append(render_line(line_vals))
        if height > 1:
            out.append(border)
    if not wrapped_rows or max(len(c) for c in wrapped_rows[-1]) == 1:
        out.append(border)
    return "\n".join(out)


def run_pipeline(
    sources: list[str] | None = None,
    source_mode: str = "live",
    limit: int = 50,
    raw_html_dir: Path | str = DEFAULT_RAW_HTML_DIR,
    output_dir: Path | str = DEFAULT_OUTPUT_DIR,
) -> None:
    """Execute scraping, regex extraction, archiving, and statistical anomaly detection."""
    extractor = TenderRegexExtractor()
    scraper = TenderPortalScraper(extractor=extractor)
    store = ComplianceFileStore(raw_html_dir=raw_html_dir, output_dir=output_dir)
    engine = AuditEngine()

    if sources:
        scraped = scraper.scrape_sources(sources, strict=False)
        active_source_label = f"Custom sources ({len(sources)})"
    elif source_mode == "uk":
        scraped = scraper.scrape_uk_contracts_finder(limit=limit, strict=False)
        active_source_label = "UK Contracts Finder (Live OCDS API)"
    elif source_mode == "india":
        scraped = scraper.scrape_india_tenders(rows=limit, strict=False)
        active_source_label = "India Government Contract Awards (Live World Bank Feed)"
    elif source_mode == "worldbank":
        scraped = scraper.scrape_world_bank_awards(rows=limit, strict=False)
        active_source_label = "World Bank Procurement Notices (Live API)"
    elif source_mode == "live":
        scraped = []
        scraped.extend(scraper.scrape_uk_contracts_finder(limit=limit, strict=False))
        scraped.extend(scraper.scrape_world_bank_awards(rows=limit, strict=False))
        active_source_label = "Live External Portals (UK Contracts Finder + World Bank)"
    else:
        local_files = [str(p) for p in sorted(DEFAULT_SAMPLE_PORTALS_DIR.glob("*.html"))]
        if not local_files:
            raise SystemExit(f"No portal sources provided or found in {DEFAULT_SAMPLE_PORTALS_DIR}.")
        scraped = scraper.scrape_sources(local_files, strict=False)
        active_source_label = "Local Sample Portals (data/sample_portals)"

    tenders = store.archive_scraped_tenders(scraped)
    tenders_path, bids_path = store.save_structured_records(tenders)

    report = engine.run_audit(tenders, extraction_accuracy=extractor.extraction_accuracy)
    flags_path = store.save_audit_flags(report.flags)
    metrics_path = store.save_department_metrics(report.department_metrics)

    om = report.overall_metrics
    print("\n=== PUBLIC PROCUREMENT & TENDER ANOMALY AUDIT REPORT ===")
    print(f"Data Source: {active_source_label}\n")

    print("1. AUDIT EXECUTION SUMMARY")
    summary_rows = [
        ["Tenders Processed", int(om["total_tenders"])],
        ["Bid Rows Analyzed", int(om["total_bids"])],
        ["Anomalies Flagged", int(om["total_flags"])],
        ["Disclosure Errors", len(scraper.disclosure_errors)],
    ]
    print(format_table(["Summary Item", "Count"], summary_rows, right_align_cols={1}))

    print("\n2. 6 CORE EVALUATION METRICS (OVERALL)")
    core_rows = [
        [
            1,
            "Benford's Law Chi-Square",
            f"{om['benford_chi_square_overall']:.4f}",
            f"<= {engine.BENFORD_CHI2_THRESHOLD}",
            "ALERT" if om["benford_chi_square_overall"] > engine.BENFORD_CHI2_THRESHOLD else "OK",
        ],
        [
            2,
            "Max |Bid Spread Z-Score|",
            f"{om['max_abs_bid_spread_z_score']:.3f}",
            f"<= {engine.Z_SCORE_THRESHOLD}",
            "ALERT" if om["max_abs_bid_spread_z_score"] > engine.Z_SCORE_THRESHOLD else "OK",
        ],
        [
            3,
            "Single-Bidder Tender Rate",
            f"{om['single_bidder_tender_rate_pct']:.2f}%",
            "Minimize",
            "ALERT" if om["single_bidder_tender_rate_pct"] > 0 else "OK",
        ],
        [
            4,
            "Financial Extraction Accuracy",
            f"{om['financial_extraction_accuracy_pct']:.2f}%",
            "100.00%",
            "PASS" if om["financial_extraction_accuracy_pct"] == 100.0 else "WARN",
        ],
        [
            5,
            "Avg Repeat-Winner Collusion (HHI)",
            f"{om['avg_department_hhi']:.2f}",
            f"<= {engine.HHI_THRESHOLD:.0f}",
            "ALERT" if om["avg_department_hhi"] > engine.HHI_THRESHOLD else "OK",
        ],
        [
            6,
            "Audit Trail Completeness",
            f"{om['audit_trail_completeness_pct']:.2f}%",
            "100.00%",
            "PASS" if om["audit_trail_completeness_pct"] == 100.0 else "FAIL",
        ],
    ]
    print(
        format_table(
            ["#", "Evaluation Metric", "Measured", "Target / Limit", "Status"],
            core_rows,
            right_align_cols={0, 2},
        )
    )

    print("\n3. DEPARTMENT-LEVEL BREAKDOWN (TOP 15 BY TENDER COUNT)")
    dept_sorted = report.department_metrics.sort_values(
        by=["total_tenders", "repeat_winner_hhi"], ascending=[False, False]
    )
    dept_rows = []
    for r in dept_sorted.head(15).itertuples(index=False):
        dept_rows.append(
            [
                r.department[:36],
                r.total_tenders,
                r.total_bids,
                f"{r.benford_chi_square:.2f}",
                "YES" if r.benford_flagged else "NO",
                f"{r.max_abs_bid_z_score:.3f}",
                f"{r.single_bidder_count} ({r.single_bidder_rate_pct:.1f}%)",
                f"{r.repeat_winner_hhi:.2f}",
                f"{r.top_vendor[:28]} ({r.top_vendor_share_pct:.1f}%)",
            ]
        )
    print(
        format_table(
            [
                "Department",
                "Tenders",
                "Bids",
                "Benford Chi2",
                "Benford Flag",
                "Max |Z|",
                "1-Bidder",
                "HHI",
                "Top Vendor (Share)",
            ],
            dept_rows,
            right_align_cols={1, 2, 3, 5, 7},
        )
    )

    print("\n4. FLAGGED ANOMALIES")
    if report.flags:
        flag_rows = [
            [
                f.severity,
                f.flag_type,
                f.tender_id,
                f.department,
                f"{f.metric_value:.3f} (lim {f.threshold})",
                f.details,
            ]
            for f in report.flags
        ]
        print(
            format_table(
                ["Severity", "Flag Type", "Tender ID", "Department", "Value vs Limit", "Details"],
                flag_rows,
                max_col_widths={5: 50},
            )
        )
    else:
        print("No anomalies detected.")

    print("\n5. GENERATED AUDIT ARTIFACTS")
    artifact_rows = [
        ["Tenders CSV", str(tenders_path)],
        ["Bids CSV", str(bids_path)],
        ["Audit Flags CSV", str(flags_path)],
        ["Department Metrics CSV", str(metrics_path)],
    ]
    print(format_table(["Artifact", "File Path"], artifact_rows))
    print()


def main() -> None:
    parser = argparse.ArgumentParser(
        description="Public Procurement & Government Tender Anomaly Detector"
    )
    parser.add_argument(
        "sources",
        nargs="*",
        help="Optional custom portal URLs or HTML files to audit",
    )
    parser.add_argument(
        "--source",
        choices=["live", "india", "uk", "worldbank", "local"],
        default="live",
        help="External live API or local sample portals (default: live)",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=50,
        help="Number of records to fetch per external portal (default: 50)",
    )
    parser.add_argument("--raw-html-dir", default=str(DEFAULT_RAW_HTML_DIR))
    parser.add_argument("--output-dir", default=str(DEFAULT_OUTPUT_DIR))
    args = parser.parse_args()

    try:
        run_pipeline(
            sources=args.sources or None,
            source_mode=args.source,
            limit=args.limit,
            raw_html_dir=args.raw_html_dir,
            output_dir=args.output_dir,
        )
    except PortalFetchError as exc:
        raise SystemExit(
            f"{exc}\nTip: Check internet access, or run with '--source local' for offline sample portals."
        ) from exc


if __name__ == "__main__":
    main()

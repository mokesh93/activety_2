"""Evidentiary file storage for raw portal HTML and structured CSV audit artifacts."""

import re
from pathlib import Path

import pandas as pd

from src.models import AuditFlag, TenderNotice


class ComplianceFileStore:
    """Persists raw tender HTML snapshots, structured CSV tables, and audit flags."""

    TENDER_COLUMNS = [
        "tender_id",
        "department",
        "category",
        "title",
        "estimated_value_inr",
        "emd_amount_inr",
        "currency",
        "award_date",
        "bid_count",
        "is_single_bidder",
        "winning_bidder",
        "winning_amount_inr",
        "source_url",
        "raw_html_path",
    ]

    BID_COLUMNS = [
        "tender_id",
        "department",
        "category",
        "bidder_name",
        "raw_amount",
        "quoted_amount",
        "currency",
        "amount_inr",
        "is_winner",
        "rank",
        "raw_html_path",
    ]

    FLAG_COLUMNS = [
        "tender_id",
        "department",
        "category",
        "flag_type",
        "severity",
        "metric_value",
        "threshold",
        "details",
        "raw_html_path",
    ]

    def __init__(
        self,
        raw_html_dir: Path | str = "data/raw_html",
        output_dir: Path | str = "output",
    ) -> None:
        self.raw_html_dir = Path(raw_html_dir)
        self.output_dir = Path(output_dir)
        self.raw_html_dir.mkdir(parents=True, exist_ok=True)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    @staticmethod
    def _safe_filename(tender_id: str) -> str:
        sanitized = re.sub(r"[^A-Za-z0-9_.-]+", "_", tender_id.strip())
        return f"{sanitized}.html"

    def save_raw_html(self, tender_id: str, raw_html: str) -> str:
        """Write raw tender HTML disclosure to disk and return the file path."""
        target = self.raw_html_dir / self._safe_filename(tender_id)
        target.write_text(raw_html, encoding="utf-8")
        return str(target.resolve())

    def archive_scraped_tenders(
        self, scraped_items: list[tuple[TenderNotice, str]]
    ) -> list[TenderNotice]:
        """Persist raw HTML for every scraped tender and populate raw_html_path."""
        notices: list[TenderNotice] = []
        for notice, raw_html in scraped_items:
            notice.raw_html_path = self.save_raw_html(notice.tender_id, raw_html)
            notices.append(notice)
        return notices

    def save_structured_records(
        self, tenders: list[TenderNotice]
    ) -> tuple[Path, Path]:
        """Export tenders.csv and bids.csv to output_dir."""
        tender_rows = []
        bid_rows = []

        for t in tenders:
            winner = t.winning_bid
            tender_rows.append(
                {
                    "tender_id": t.tender_id,
                    "department": t.department,
                    "category": t.category,
                    "title": t.title,
                    "estimated_value_inr": t.estimated_value,
                    "emd_amount_inr": t.emd_amount,
                    "currency": t.currency,
                    "award_date": t.award_date,
                    "bid_count": t.bid_count,
                    "is_single_bidder": t.is_single_bidder,
                    "winning_bidder": winner.bidder_name if winner else None,
                    "winning_amount_inr": winner.amount_inr if winner else None,
                    "source_url": t.source_url,
                    "raw_html_path": t.raw_html_path,
                }
            )
            for b in t.bids:
                bid_rows.append(
                    {
                        "tender_id": t.tender_id,
                        "department": t.department,
                        "category": t.category,
                        "bidder_name": b.bidder_name,
                        "raw_amount": b.raw_amount,
                        "quoted_amount": b.quoted_amount,
                        "currency": b.currency,
                        "amount_inr": b.amount_inr,
                        "is_winner": b.is_winner,
                        "rank": b.rank,
                        "raw_html_path": t.raw_html_path,
                    }
                )

        tenders_df = pd.DataFrame(tender_rows, columns=self.TENDER_COLUMNS)
        bids_df = pd.DataFrame(bid_rows, columns=self.BID_COLUMNS)

        tenders_path = self.output_dir / "tenders.csv"
        bids_path = self.output_dir / "bids.csv"
        tenders_df.to_csv(tenders_path, index=False)
        bids_df.to_csv(bids_path, index=False)
        return tenders_path, bids_path

    def save_audit_flags(self, flags: list[AuditFlag]) -> Path:
        """Write detected anomaly flags to output/audit_flags.csv."""
        rows = [
            {
                "tender_id": f.tender_id,
                "department": f.department,
                "category": f.category,
                "flag_type": f.flag_type,
                "severity": f.severity,
                "metric_value": f.metric_value,
                "threshold": f.threshold,
                "details": f.details,
                "raw_html_path": f.raw_html_path,
            }
            for f in flags
        ]
        df = pd.DataFrame(rows, columns=self.FLAG_COLUMNS)
        flags_path = self.output_dir / "audit_flags.csv"
        df.to_csv(flags_path, index=False)
        return flags_path

    def save_department_metrics(self, metrics_df: pd.DataFrame) -> Path:
        """Write department-level evaluation metrics to output/department_metrics.csv."""
        metrics_path = self.output_dir / "department_metrics.csv"
        metrics_df.to_csv(metrics_path, index=False)
        return metrics_path

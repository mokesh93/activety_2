"""Statistical anomaly detection engine using Pandas and NumPy."""

from dataclasses import dataclass
from pathlib import Path

import numpy as np
import pandas as pd

from src.models import AuditFlag, TenderNotice


@dataclass
class AuditReport:
    """Aggregated results and all 6 evaluation metrics from an AuditEngine run."""

    flags: list[AuditFlag]
    department_metrics: pd.DataFrame
    tender_z_scores: pd.DataFrame
    overall_metrics: dict[str, float]


class AuditEngine:
    """Computes Benford's Law, Bid Spread Z-Score, Single-Bidder, HHI, and Completeness metrics."""

    # Critical chi-square value for df=8 (digits 1..9) at alpha=0.05
    BENFORD_CHI2_THRESHOLD = 15.507
    Z_SCORE_THRESHOLD = 2.5
    HHI_THRESHOLD = 2500.0
    MIN_BENFORD_SAMPLE = 20
    MIN_CATEGORY_TENDERS = 3
    MIN_HHI_TENDERS = 3

    BENFORD_EXPECTED_PROBS = np.array(
        [np.log10(1.0 + 1.0 / d) for d in range(1, 10)], dtype=float
    )

    @staticmethod
    def _leading_digit(value: float) -> int | None:
        """Extract the first non-zero significant digit (1-9) of a positive float."""
        if value is None or not np.isfinite(value) or value <= 0:
            return None
        sci = f"{float(value):.12e}"
        first_char = sci[0]
        if first_char.isdigit() and first_char != "0":
            return int(first_char)
        return None

    def compute_benford_chi_square(self, amounts: pd.Series) -> tuple[float, int]:
        """Compute Benford's Law Chi-Square statistic over leading digits of bid amounts."""
        digits = amounts.dropna().map(self._leading_digit).dropna().astype(int)
        n = len(digits)
        if n == 0:
            return 0.0, 0

        observed = np.array([(digits == d).sum() for d in range(1, 10)], dtype=float)
        expected = self.BENFORD_EXPECTED_PROBS * n
        chi_square = float(np.sum(((observed - expected) ** 2) / expected))
        return round(chi_square, 4), n

    @staticmethod
    def compute_hhi(winning_amounts_by_vendor: pd.Series) -> float:
        """Compute Herfindahl-Hirschman Index (0-10000 scale) from vendor award totals."""
        total = float(winning_amounts_by_vendor.sum())
        if total <= 0:
            return 0.0
        shares_pct = (winning_amounts_by_vendor / total) * 100.0
        return round(float(np.sum(np.square(shares_pct))), 2)

    @staticmethod
    def compute_audit_trail_completeness(flags: list[AuditFlag]) -> float:
        """Compute (Flagged Tenders with Saved Raw HTML / Total Flags) * 100."""
        if not flags:
            return 100.0
        verified = sum(
            1 for f in flags if f.raw_html_path and Path(f.raw_html_path).is_file()
        )
        return round((verified / len(flags)) * 100.0, 2)

    def _build_dataframes(
        self, tenders: list[TenderNotice]
    ) -> tuple[pd.DataFrame, pd.DataFrame]:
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
                    "bid_count": t.bid_count,
                    "is_single_bidder": t.is_single_bidder,
                    "winning_bidder": winner.bidder_name if winner else None,
                    "winning_amount_inr": winner.amount_inr if winner else np.nan,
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
                        "quoted_amount": b.quoted_amount,
                        "amount_inr": b.amount_inr,
                        "is_winner": b.is_winner,
                        "raw_html_path": t.raw_html_path,
                    }
                )

        tenders_df = pd.DataFrame(tender_rows)
        bids_df = pd.DataFrame(bid_rows)
        return tenders_df, bids_df

    def run_audit(
        self,
        tenders: list[TenderNotice],
        extraction_accuracy: float = 100.0,
    ) -> AuditReport:
        """Execute all statistical anomaly checks and return an AuditReport."""
        if not tenders:
            empty_df = pd.DataFrame()
            return AuditReport(
                flags=[],
                department_metrics=empty_df,
                tender_z_scores=empty_df,
                overall_metrics={
                    "financial_extraction_accuracy_pct": extraction_accuracy,
                    "audit_trail_completeness_pct": 100.0,
                    "overall_benford_chi_square": 0.0,
                    "overall_single_bidder_rate_pct": 0.0,
                    "total_flags": 0.0,
                },
            )

        tenders_df, bids_df = self._build_dataframes(tenders)
        flags: list[AuditFlag] = []

        # 1. Bid Spread Z-Score per category: (Winning Bid - Category Mean) / Category StdDev
        z_df = tenders_df.copy()
        cat_stats = z_df.groupby("category")["winning_amount_inr"].agg(["count", "mean", "std"])
        z_df = z_df.merge(cat_stats, on="category", how="left")
        z_df["bid_z_score"] = np.where(
            (z_df["count"] >= self.MIN_CATEGORY_TENDERS) & (z_df["std"] > 0),
            (z_df["winning_amount_inr"] - z_df["mean"]) / z_df["std"],
            np.nan,
        )

        for row in z_df.itertuples(index=False):
            z_val = row.bid_z_score
            if pd.notna(z_val) and abs(z_val) > self.Z_SCORE_THRESHOLD:
                direction = "inflated" if z_val > 0 else "predatory/abnormally low"
                flags.append(
                    AuditFlag(
                        tender_id=row.tender_id,
                        department=row.department,
                        category=row.category,
                        flag_type="BID_SPREAD_ZSCORE_OUTLIER",
                        severity="HIGH",
                        metric_value=round(float(z_val), 3),
                        threshold=self.Z_SCORE_THRESHOLD,
                        details=(
                            f"Winning bid ({row.winning_amount_inr:,.2f} INR) by {row.winning_bidder} "
                            f"is {direction} vs category mean {row.mean:,.2f} INR (Z={z_val:.2f})."
                        ),
                        raw_html_path=row.raw_html_path,
                    )
                )

            # 2. Single-Bidder Tender Detection
            if row.is_single_bidder:
                flags.append(
                    AuditFlag(
                        tender_id=row.tender_id,
                        department=row.department,
                        category=row.category,
                        flag_type="SINGLE_BIDDER_TENDER",
                        severity="MEDIUM",
                        metric_value=1.0,
                        threshold=2.0,
                        details=(
                            f"Only 1 vendor ({row.winning_bidder}) submitted a bid; "
                            "potential restrictive tender specification."
                        ),
                        raw_html_path=row.raw_html_path,
                    )
                )

        # 3 & 4. Department-level metrics: Benford Chi-Square, Single-Bidder Rate, HHI
        dept_rows = []
        for dept, dept_tenders in tenders_df.groupby("department"):
            dept_bids = bids_df[bids_df["department"] == dept]
            chi2, bid_n = self.compute_benford_chi_square(dept_bids["quoted_amount"])

            total_tenders = len(dept_tenders)
            single_count = int(dept_tenders["is_single_bidder"].sum())
            single_rate = round((single_count / total_tenders) * 100.0, 2) if total_tenders else 0.0

            vendor_totals = dept_tenders.groupby("winning_bidder")["winning_amount_inr"].sum()
            hhi = self.compute_hhi(vendor_totals)

            top_vendor = vendor_totals.idxmax() if not vendor_totals.empty else ""
            top_share = (
                round(float(vendor_totals.max() / vendor_totals.sum()) * 100.0, 2)
                if not vendor_totals.empty and vendor_totals.sum() > 0
                else 0.0
            )

            # Anchor department-level anomaly flags to the highest-value tender for evidentiary HTML
            anchor_idx = dept_tenders["winning_amount_inr"].idxmax()
            anchor = dept_tenders.loc[anchor_idx]

            if bid_n >= self.MIN_BENFORD_SAMPLE and chi2 > self.BENFORD_CHI2_THRESHOLD:
                flags.append(
                    AuditFlag(
                        tender_id=str(anchor["tender_id"]),
                        department=str(dept),
                        category=str(anchor["category"]),
                        flag_type="BENFORD_LAW_VIOLATION",
                        severity="HIGH",
                        metric_value=chi2,
                        threshold=self.BENFORD_CHI2_THRESHOLD,
                        details=(
                            f"Department '{dept}' leading-digit Chi-Square={chi2:.2f} across "
                            f"{bid_n} bids exceeds critical threshold {self.BENFORD_CHI2_THRESHOLD}."
                        ),
                        raw_html_path=str(anchor["raw_html_path"]),
                    )
                )

            if total_tenders >= self.MIN_HHI_TENDERS and hhi > self.HHI_THRESHOLD:
                flags.append(
                    AuditFlag(
                        tender_id=str(anchor["tender_id"]),
                        department=str(dept),
                        category=str(anchor["category"]),
                        flag_type="REPEAT_WINNER_CONCENTRATION_HHI",
                        severity="HIGH",
                        metric_value=hhi,
                        threshold=self.HHI_THRESHOLD,
                        details=(
                            f"Department '{dept}' HHI={hhi:.2f} indicates high vendor concentration; "
                            f"'{top_vendor}' holds {top_share:.1f}% of award value."
                        ),
                        raw_html_path=str(anchor["raw_html_path"]),
                    )
                )

            dept_z = z_df[z_df["department"] == dept]["bid_z_score"].dropna()
            max_abs_z = round(float(dept_z.abs().max()), 3) if not dept_z.empty else 0.0

            dept_rows.append(
                {
                    "department": dept,
                    "total_tenders": total_tenders,
                    "total_bids": bid_n,
                    "benford_chi_square": chi2,
                    "benford_flagged": bool(bid_n >= self.MIN_BENFORD_SAMPLE and chi2 > self.BENFORD_CHI2_THRESHOLD),
                    "max_abs_bid_z_score": max_abs_z,
                    "single_bidder_count": single_count,
                    "single_bidder_rate_pct": single_rate,
                    "repeat_winner_hhi": hhi,
                    "top_vendor": top_vendor,
                    "top_vendor_share_pct": top_share,
                }
            )

        dept_metrics_df = pd.DataFrame(dept_rows)
        overall_chi2, _ = self.compute_benford_chi_square(bids_df["quoted_amount"])
        overall_single_rate = round(float(tenders_df["is_single_bidder"].mean() * 100.0), 2)
        completeness = self.compute_audit_trail_completeness(flags)

        overall_metrics = {
            "benford_chi_square_overall": overall_chi2,
            "max_abs_bid_spread_z_score": round(float(z_df["bid_z_score"].abs().max()), 3)
            if not z_df["bid_z_score"].dropna().empty
            else 0.0,
            "single_bidder_tender_rate_pct": overall_single_rate,
            "financial_extraction_accuracy_pct": extraction_accuracy,
            "avg_department_hhi": round(float(dept_metrics_df["repeat_winner_hhi"].mean()), 2)
            if not dept_metrics_df.empty
            else 0.0,
            "audit_trail_completeness_pct": completeness,
            "total_tenders": float(len(tenders_df)),
            "total_bids": float(len(bids_df)),
            "total_flags": float(len(flags)),
        }

        return AuditReport(
            flags=flags,
            department_metrics=dept_metrics_df,
            tender_z_scores=z_df,
            overall_metrics=overall_metrics,
        )

"""Integration and unit tests for AuditEngine's 6 core anomaly metrics."""

import tempfile
import unittest
from pathlib import Path

from src.audit_engine import AuditEngine
from src.extractor import TenderRegexExtractor
from src.scraper import TenderPortalScraper
from src.storage import ComplianceFileStore


class TestAuditEngine(unittest.TestCase):
    def test_sample_portals_detect_all_expected_anomalies(self) -> None:
        sample_dir = Path(__file__).resolve().parent.parent / "data" / "sample_portals"
        sample_files = sorted(sample_dir.glob("*.html"))
        self.assertEqual(len(sample_files), 3)

        extractor = TenderRegexExtractor()
        scraper = TenderPortalScraper(extractor=extractor)

        with tempfile.TemporaryDirectory() as tmpdir:
            store = ComplianceFileStore(
                raw_html_dir=Path(tmpdir) / "raw_html",
                output_dir=Path(tmpdir) / "output",
            )
            scraped = scraper.scrape_sources(sample_files, strict=True)
            tenders = store.archive_scraped_tenders(scraped)

            engine = AuditEngine()
            report = engine.run_audit(tenders, extraction_accuracy=extractor.extraction_accuracy)
            flags_path = store.save_audit_flags(report.flags)
            self.assertTrue(flags_path.is_file())

            flag_types = {f.flag_type for f in report.flags}
            self.assertIn("BID_SPREAD_ZSCORE_OUTLIER", flag_types)
            self.assertIn("SINGLE_BIDDER_TENDER", flag_types)
            self.assertIn("BENFORD_LAW_VIOLATION", flag_types)
            self.assertIn("REPEAT_WINNER_CONCENTRATION_HHI", flag_types)

            # Financial Extraction Accuracy & Audit Trail Completeness must be 100%
            self.assertEqual(report.overall_metrics["financial_extraction_accuracy_pct"], 100.0)
            self.assertEqual(report.overall_metrics["audit_trail_completeness_pct"], 100.0)

            # Verify department-specific insights
            dept_df = report.department_metrics.set_index("department")
            self.assertTrue(bool(dept_df.loc["Directorate of Health Services", "benford_flagged"]))
            self.assertGreater(dept_df.loc["Public Works Department", "repeat_winner_hhi"], 2500.0)
            self.assertEqual(dept_df.loc["Department of IT & e-Governance", "single_bidder_count"], 0)
            self.assertFalse(bool(dept_df.loc["Department of IT & e-Governance", "benford_flagged"]))


if __name__ == "__main__":
    unittest.main()

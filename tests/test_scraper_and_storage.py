"""Unit tests for TenderPortalScraper custom exceptions and ComplianceFileStore."""

import tempfile
import unittest
from pathlib import Path

from src.exceptions import MalformedDisclosureError, PortalFetchError
from src.scraper import TenderPortalScraper
from src.storage import ComplianceFileStore


class TestScraperAndStorage(unittest.TestCase):
    def test_missing_local_source_raises_portal_fetch_error(self) -> None:
        scraper = TenderPortalScraper()
        with self.assertRaises(PortalFetchError):
            scraper.fetch_html("non_existent_portal_file.html")

    def test_malformed_disclosure_missing_table_raises_in_strict_mode(self) -> None:
        bad_html = """
        <html><body>
          <section class="tender-notice">
            <h2 class="tender-title">Missing Table Tender</h2>
            <span class="tender-id">2025_PWD_99999_1</span>
            <span class="department">Public Works Department</span>
          </section>
        </body></html>
        """
        scraper = TenderPortalScraper()
        with self.assertRaises(MalformedDisclosureError):
            scraper.parse_portal_html(bad_html, source_label="bad.html", strict=True)

    def test_archive_and_csv_export(self) -> None:
        html = """
        <html><body>
          <section class="tender-notice">
            <h2 class="tender-title">Road Patching</h2>
            <span class="tender-id">2025_PWD_55555_1</span>
            <span class="department">Public Works Department</span>
            <span class="category">Road Construction</span>
            <span class="emd-value">EMD: ₹ 50,000</span>
            <table class="bid-table">
              <thead><tr><th>Bidder</th><th>Quoted Amount</th><th>Status</th></tr></thead>
              <tbody>
                <tr><td>Vendor A</td><td>₹ 24,50,000</td><td>Winner</td></tr>
                <tr><td>Vendor B</td><td>₹ 26,00,000</td><td>Qualified</td></tr>
              </tbody>
            </table>
          </section>
        </body></html>
        """
        scraper = TenderPortalScraper()
        scraped = scraper.parse_portal_html(html, source_label="inline.html", strict=True)
        self.assertEqual(len(scraped), 1)

        with tempfile.TemporaryDirectory() as tmpdir:
            store = ComplianceFileStore(
                raw_html_dir=Path(tmpdir) / "raw_html",
                output_dir=Path(tmpdir) / "output",
            )
            tenders = store.archive_scraped_tenders(scraped)
            self.assertTrue(Path(tenders[0].raw_html_path).is_file())
            t_path, b_path = store.save_structured_records(tenders)
            self.assertTrue(t_path.is_file())
            self.assertTrue(b_path.is_file())


if __name__ == "__main__":
    unittest.main()

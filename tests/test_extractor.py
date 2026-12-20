"""Unit tests for TenderRegexExtractor financial and identifier parsing."""

import unittest

from src.exceptions import FinancialParseError
from src.extractor import TenderRegexExtractor


class TestTenderRegexExtractor(unittest.TestCase):
    def setUp(self) -> None:
        self.extractor = TenderRegexExtractor(usd_to_inr=85.0)

    def test_extract_tender_ids(self) -> None:
        self.assertEqual(
            self.extractor.extract_tender_id("Ref: 2025_PWD_10101_1 (Highway)"),
            "2025_PWD_10101_1",
        )
        self.assertEqual(
            self.extractor.extract_tender_id("Tender ID: GEM/2025/B/410201"),
            "GEM/2025/B/410201",
        )
        self.assertEqual(
            self.extractor.extract_tender_id("NIT-2025-IT-0001"),
            "NIT-2025-IT-0001",
        )
        self.assertIsNone(self.extractor.extract_tender_id("No valid id here"))

    def test_parse_inr_commas_lakhs_and_crores(self) -> None:
        p1 = self.extractor.parse_currency("₹ 1,18,50,000.00")
        self.assertEqual(p1.currency, "INR")
        self.assertEqual(p1.amount, 11850000.0)

        p2 = self.extractor.parse_currency("Rs. 85.40 Lakhs")
        self.assertEqual(p2.currency, "INR")
        self.assertEqual(p2.amount, 8540000.0)

        p3 = self.extractor.parse_currency("INR 2.35 Cr")
        self.assertEqual(p3.currency, "INR")
        self.assertEqual(p3.amount, 23500000.0)

    def test_parse_usd_and_conversion(self) -> None:
        p1 = self.extractor.parse_currency("$104,000.00")
        self.assertEqual(p1.currency, "USD")
        self.assertEqual(p1.amount, 104000.0)
        self.assertEqual(p1.amount_inr, 8840000.0)

        p2 = self.extractor.parse_currency("USD 110K")
        self.assertEqual(p2.currency, "USD")
        self.assertEqual(p2.amount, 110000.0)

    def test_extract_emd(self) -> None:
        emd = self.extractor.extract_emd("Earnest Money Deposit: Rs. 2.50 Lakhs | Due soon")
        self.assertIsNotNone(emd)
        self.assertEqual(emd.amount, 250000.0)

    def test_clean_bidder_name(self) -> None:
        self.assertEqual(
            self.extractor.clean_bidder_name("  Apex Infra Projects Pvt Ltd (L1)  "),
            "Apex Infra Projects Pvt Ltd",
        )

    def test_invalid_currency_tracks_accuracy(self) -> None:
        self.extractor.parse_currency("₹ 50,000")
        with self.assertRaises(FinancialParseError):
            self.extractor.parse_currency("N/A - Disqualified")
        self.assertEqual(self.extractor.total_bid_rows_seen, 2)
        self.assertEqual(self.extractor.exact_currency_rows_parsed, 1)
        self.assertEqual(self.extractor.extraction_accuracy, 50.0)


if __name__ == "__main__":
    unittest.main()

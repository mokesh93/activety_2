"""Unit tests for external UK Contracts Finder OCDS and World Bank HTML parsers."""

import unittest

from src.audit_engine import AuditEngine
from src.extractor import TenderRegexExtractor
from src.scraper import TenderPortalScraper


class TestExternalSources(unittest.TestCase):
    def test_parse_uk_contracts_finder_ocds_payload(self) -> None:
        sample_payload = {
            "releases": [
                {
                    "ocid": "ocds-b5fd17-be0d8a33-fa8f-4608-9729-9ab5edac758b",
                    "date": "2026-12-11T09:14:44Z",
                    "buyer": {"name": "Innovate UK"},
                    "tender": {
                        "id": "ITT For Project 10202110",
                        "title": "Project Supervision Services",
                        "mainProcurementCategory": "services",
                        "procurementMethod": "selective",
                        "value": {"amount": 1000, "currency": "GBP"},
                    },
                    "awards": [
                        {
                            "date": "2026-08-25T00:00:00+01:00",
                            "value": {"amount": 1000, "currency": "GBP"},
                            "suppliers": [{"name": "Tektup Limited"}],
                        }
                    ],
                },
                {
                    "ocid": "ocds-b5fd17-13549c63-7368-4a6e-958d-313f010b2132",
                    "date": "2026-12-11T09:12:20Z",
                    "buyer": {"name": "Defra"},
                    "tender": {
                        "id": "CF-0696700D8d000003VQwdEAG",
                        "title": "Environmental Telemetry",
                        "mainProcurementCategory": "goods",
                        "procurementMethod": "direct",
                        "numberOfTenderers": 1,
                    },
                    "awards": [
                        {
                            "date": "2026-08-24T00:00:00+01:00",
                            "value": {"amount": 271433.51, "currency": "GBP"},
                            "suppliers": [{"name": "Helix Projects Limited"}],
                        }
                    ],
                },
            ]
        }

        extractor = TenderRegexExtractor()
        scraper = TenderPortalScraper(extractor=extractor)
        scraped = scraper.parse_uk_contracts_finder_json(sample_payload, strict=True)

        self.assertEqual(len(scraped), 2)
        n1, html1 = scraped[0]
        n2, _ = scraped[1]

        self.assertEqual(n1.department, "Innovate UK")
        self.assertEqual(n1.bids[0].currency, "GBP")
        self.assertEqual(n1.bids[0].quoted_amount, 1000.0)
        self.assertFalse(n1.is_single_bidder)  # numberOfTenderers omitted
        self.assertIn("raw-source-json", html1)

        self.assertEqual(n2.department, "Defra")
        self.assertTrue(n2.is_single_bidder)  # numberOfTenderers == 1
        self.assertEqual(extractor.extraction_accuracy, 100.0)

    def test_parse_world_bank_html_disclosure(self) -> None:
        sample_wb = {
            "procnotices": [
                {
                    "id": "OP00486524",
                    "noticedate": "09-Dec-2026",
                    "project_ctry_name": "Kenya",
                    "project_name": "Kenya GREEN Program",
                    "bid_reference_no": "KE-KETRACO-493492-CS-CDS",
                    "bid_description": "CONSULTANCY SERVICES",
                    "procurement_group": "CS",
                    "procurement_method_code": "CDS",
                    "notice_text": (
                        "<div class='row'><h4>Contract Award</h4>"
                        "<div class='col-sm-6'><b>MONENCO IRAN CONSULTING ENGINEERS (1039773)</b></div>"
                        "<div class='col-sm-6'><b>Final Evaluation Price</b><br/>EUR 189122.50"
                        "<br/><b>Signed Contract Price</b><br/>EUR 226029.00</div></div>"
                    ),
                }
            ]
        }

        extractor = TenderRegexExtractor()
        scraper = TenderPortalScraper(extractor=extractor)
        scraped = scraper.parse_world_bank_json(sample_wb, strict=True)

        self.assertEqual(len(scraped), 1)
        notice, raw_html = scraped[0]
        self.assertEqual(notice.tender_id, "KE-KETRACO-493492-CS-CDS")
        self.assertEqual(notice.department, "World Bank - Kenya")
        self.assertEqual(notice.category, "Consultancy Services")
        self.assertTrue(notice.is_single_bidder)  # CDS Direct Selection
        self.assertEqual(notice.bids[0].bidder_name, "MONENCO IRAN CONSULTING ENGINEERS")
        self.assertEqual(notice.bids[0].currency, "EUR")
        self.assertEqual(notice.bids[0].quoted_amount, 226029.0)
        self.assertIn("wb-raw-notice", raw_html)

    def test_hhi_guardrail_skips_single_tender_department(self) -> None:
        sample_payload = {
            "releases": [
                {
                    "ocid": "ocds-b5fd17-11111111-1111-1111-1111-111111111111",
                    "buyer": {"name": "Single Contract Agency"},
                    "tender": {"id": "T-1", "title": "One-off Buy", "mainProcurementCategory": "services"},
                    "awards": [{"value": {"amount": 5000, "currency": "GBP"}, "suppliers": [{"name": "Vendor X"}]}],
                }
            ]
        }
        scraper = TenderPortalScraper()
        notices = [n for n, _ in scraper.parse_uk_contracts_finder_json(sample_payload)]
        report = AuditEngine().run_audit(notices)
        flag_types = {f.flag_type for f in report.flags}
        self.assertNotIn("REPEAT_WINNER_CONCENTRATION_HHI", flag_types)

    def test_parse_india_tenders_department_extraction(self) -> None:
        sample_india = {
            "procnotices": [
                {
                    "id": "OP00486408",
                    "noticedate": "09-Dec-2026",
                    "project_ctry_name": "India",
                    "project_name": "Resilient Action for Development",
                    "bid_reference_no": "IN-PWD (HP)-568856-CW-RFB",
                    "bid_description": "Slope Stabilization Work",
                    "procurement_group": "CW",
                    "procurement_method_code": "RFB",
                    "notice_text": (
                        "<div class='row'><b>ABC INFRASTRUCTURE PVT LTD</b>"
                        "<br/>Signed Contract price<br/>INR 6886458.00</div>"
                    ),
                },
                {
                    "id": "OP00486524",
                    "project_ctry_name": "Kenya",
                    "bid_reference_no": "KE-KETRACO-493492-CS-CDS",
                    "notice_text": "<div><b>X</b>Signed Contract price EUR 1000.00</div>",
                },
            ]
        }
        scraper = TenderPortalScraper()
        scraped = scraper.parse_world_bank_json(sample_india, country_filter="India", strict=True)
        self.assertEqual(len(scraped), 1)
        notice, _ = scraped[0]
        self.assertEqual(notice.department, "India - PWD (HP)")
        self.assertEqual(notice.tender_id, "IN-PWD (HP)-568856-CW-RFB")
        self.assertEqual(notice.bids[0].currency, "INR")
        self.assertEqual(notice.bids[0].quoted_amount, 6886458.0)


if __name__ == "__main__":
    unittest.main()

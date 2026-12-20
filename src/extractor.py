"""Regex-based financial and identifier extractor for procurement disclosures."""

import re
from dataclasses import dataclass
from typing import Optional

from src.exceptions import FinancialParseError


@dataclass
class ParsedCurrency:
    """Normalized currency parse result."""

    amount: float
    currency: str
    amount_inr: float
    raw_text: str


class TenderRegexExtractor:
    """Extracts tender IDs, EMDs, bidder names, and international/INR financial amounts."""

    DEFAULT_USD_TO_INR = 85.0

    # Approximate INR conversion rates for normalizing multi-currency tenders
    CURRENCY_TO_INR = {
        "INR": 1.0,
        "USD": 85.0,
        "GBP": 108.0,
        "EUR": 92.0,
        "BDT": 0.71,
        "LKR": 0.29,
        "KES": 0.66,
        "ETB": 0.67,
        "XOF": 0.14,
        "UGX": 0.023,
        "ZMW": 3.10,
        "MDL": 4.70,
        "DJF": 0.48,
        "BIF": 0.029,
        "MZN": 1.33,
        "UZS": 0.0067,
    }

    # Matches patterns like 2025_PWD_10482_1, GEM/2025/B/4920182, NIT-2025-NHAI-0041,
    # KE-KETRACO-493492-CS-CDS, ocds-b5fd17-..., OP00486524
    TENDER_ID_PATTERN = re.compile(
        r"\bocds-[a-z0-9]+-[a-z0-9-]+\b"
        r"|\b[A-Z]{2}-[A-Z0-9]{2,12}-\d{4,8}-[A-Z]{2}-[A-Z]{2,5}\b"
        r"|\b(?:GEM|NIT|TND|RFP|RFQ|PROC|[A-Z]{2,6})[-/_](?:20\d{2}|19\d{2})[-/_][A-Z0-9/_-]{2,24}\b"
        r"|\b20\d{2}[-/_][A-Z]{2,10}[-/_]\d{3,8}(?:[-/_]\d{1,4})?\b"
        r"|\bOP\d{6,10}\b",
        re.IGNORECASE,
    )

    # Matches Earnest Money Deposit phrases followed by a currency expression
    EMD_PATTERN = re.compile(
        r"(?:EMD|Earnest\s+Money(?:\s+Deposit)?)\s*[:\-–]?\s*"
        r"((?:INR|USD|GBP|EUR|Rs\.?|₹|\$|£|€)?\s*[\d,]+(?:\.\d+)?\s*(?:Crores?|Cr\.?|Lakhs?|Lac|Million|M|Billion|B|K)?)",
        re.IGNORECASE,
    )

    # Matches currency values with optional prefix/suffix currency & scale multipliers
    CURRENCY_PATTERN = re.compile(
        r"^\s*(?P<prefix>Rs\.?|₹|\$|£|€|[A-Z]{3})?\s*"
        r"(?P<number>\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
        r"(?P<unit>Crores?|Cr\.?|Lakhs?|Lacs?|Lac|Million|Mn|M|Billion|Bn|B|Thousand|K)?\s*"
        r"(?P<suffix>Rs\.?|₹|\$|£|€|[A-Z]{3})?\s*$",
        re.IGNORECASE,
    )

    SYMBOL_TO_CURRENCY = {
        "₹": "INR",
        "RS": "INR",
        "RS.": "INR",
        "INR": "INR",
        "$": "USD",
        "USD": "USD",
        "£": "GBP",
        "GBP": "GBP",
        "€": "EUR",
        "EUR": "EUR",
    }

    # Cleans rank/status annotations from bidder organization names
    BIDDER_CLEAN_PATTERN = re.compile(
        r"\s*(?:\(\s*(?:L\d+|H\d+|Winner|Qualified|Disqualified|Lowest)\s*\)"
        r"|\[\s*(?:L\d+|H\d+|Winner|Qualified|Disqualified)\s*\])\s*",
        re.IGNORECASE,
    )

    UNIT_MULTIPLIERS = {
        "cr": 1e7,
        "crore": 1e7,
        "crores": 1e7,
        "lakh": 1e5,
        "lakhs": 1e5,
        "lac": 1e5,
        "lacs": 1e5,
        "k": 1e3,
        "thousand": 1e3,
        "m": 1e6,
        "mn": 1e6,
        "million": 1e6,
        "b": 1e9,
        "bn": 1e9,
        "billion": 1e9,
    }

    def __init__(self, usd_to_inr: float = DEFAULT_USD_TO_INR) -> None:
        self.usd_to_inr = usd_to_inr
        self.total_bid_rows_seen = 0
        self.exact_currency_rows_parsed = 0
        self.failed_rows: list[tuple[str, str]] = []

    def reset_stats(self) -> None:
        """Reset financial extraction accuracy counters."""
        self.total_bid_rows_seen = 0
        self.exact_currency_rows_parsed = 0
        self.failed_rows.clear()

    @property
    def extraction_accuracy(self) -> float:
        """Return Financial Extraction Accuracy percentage (0-100)."""
        if self.total_bid_rows_seen == 0:
            return 0.0
        return round((self.exact_currency_rows_parsed / self.total_bid_rows_seen) * 100.0, 2)

    def extract_tender_id(self, text: str) -> Optional[str]:
        """Extract canonical tender ID from text, or None if not found."""
        if not text:
            return None
        match = self.TENDER_ID_PATTERN.search(text.strip())
        return match.group(0).upper() if match else None

    def extract_emd(self, text: str) -> Optional[ParsedCurrency]:
        """Extract and parse Earnest Money Deposit (EMD) from text."""
        if not text:
            return None
        match = self.EMD_PATTERN.search(text)
        if not match:
            return None
        raw_amount = match.group(1).strip()
        return self.parse_currency(raw_amount, track_stats=False)

    def clean_bidder_name(self, raw_name: str) -> str:
        """Normalize vendor organization name by stripping rank tags and extra spaces."""
        if not raw_name:
            return ""
        cleaned = self.BIDDER_CLEAN_PATTERN.sub(" ", raw_name)
        cleaned = re.sub(r"\s+", " ", cleaned).strip(" -,\t\n\r")
        return cleaned

    def parse_currency(self, raw_value: str, track_stats: bool = True) -> ParsedCurrency:
        """Parse INR/USD strings including Indian/Western commas and Lakhs/Crores."""
        if track_stats:
            self.total_bid_rows_seen += 1

        if raw_value is None or not str(raw_value).strip():
            if track_stats:
                self.failed_rows.append((str(raw_value), "Empty financial string"))
            raise FinancialParseError(str(raw_value), "Empty financial string")

        text = str(raw_value).strip()
        match = self.CURRENCY_PATTERN.match(text)
        if not match:
            if track_stats:
                self.failed_rows.append((text, "Does not match currency pattern"))
            raise FinancialParseError(text, "Does not match currency pattern")

        prefix = (match.group("prefix") or "").upper()
        suffix = (match.group("suffix") or "").upper()
        number_str = match.group("number").replace(",", "")
        unit_str = (match.group("unit") or "").lower().rstrip(".")

        prefix_curr = self.SYMBOL_TO_CURRENCY.get(prefix, prefix) if prefix else ""
        suffix_curr = self.SYMBOL_TO_CURRENCY.get(suffix, suffix) if suffix else ""

        if prefix_curr and suffix_curr and prefix_curr != suffix_curr:
            if track_stats:
                self.failed_rows.append((text, "Conflicting currency symbols"))
            raise FinancialParseError(text, "Conflicting currency symbols")

        currency = prefix_curr or suffix_curr or "INR"

        try:
            base_number = float(number_str)
        except ValueError as exc:
            if track_stats:
                self.failed_rows.append((text, str(exc)))
            raise FinancialParseError(text, "Invalid numeric value") from exc

        if base_number <= 0:
            if track_stats:
                self.failed_rows.append((text, "Amount must be positive"))
            raise FinancialParseError(text, "Amount must be positive")

        multiplier = self.UNIT_MULTIPLIERS.get(unit_str, 1.0)
        amount = round(base_number * multiplier, 2)
        if currency == "USD":
            fx_rate = self.usd_to_inr
        else:
            fx_rate = self.CURRENCY_TO_INR.get(currency, 1.0)
        amount_inr = round(amount * fx_rate, 2)

        if track_stats:
            self.exact_currency_rows_parsed += 1

        return ParsedCurrency(
            amount=amount,
            currency=currency,
            amount_inr=amount_inr,
            raw_text=text,
        )

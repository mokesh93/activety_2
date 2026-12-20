"""Custom exceptions for procurement portal scraping, parsing, and auditing."""


class ProcurementAuditError(Exception):
    """Base exception for all procurement audit pipeline errors."""


class PortalFetchError(ProcurementAuditError):
    """Raised when an e-procurement portal page cannot be fetched or read."""

    def __init__(self, source: str, message: str) -> None:
        self.source = source
        super().__init__(f"Failed to fetch portal source '{source}': {message}")


class MalformedDisclosureError(ProcurementAuditError):
    """Raised when a portal HTML disclosure lacks required fields or structure."""

    def __init__(self, source: str, reason: str, raw_snippet: str = "") -> None:
        self.source = source
        self.reason = reason
        self.raw_snippet = raw_snippet[:200]
        super().__init__(f"Malformed disclosure in '{source}': {reason}")


class FinancialParseError(ProcurementAuditError):
    """Raised when a currency, EMD, or bid amount string cannot be parsed."""

    def __init__(self, raw_value: str, reason: str = "Unrecognized financial format") -> None:
        self.raw_value = raw_value
        self.reason = reason
        super().__init__(f"Cannot parse financial value '{raw_value}': {reason}")

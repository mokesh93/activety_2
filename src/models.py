"""Domain models for government tender notices, bid submissions, and audit flags."""

from dataclasses import dataclass, field
from typing import Optional

from src.exceptions import MalformedDisclosureError


@dataclass
class BidSubmission:
    """Represents a single vendor's bid submission for a tender."""

    tender_id: str
    bidder_name: str
    raw_amount: str
    quoted_amount: float
    currency: str = "INR"
    amount_inr: float = 0.0
    is_winner: bool = False
    rank: Optional[int] = None

    def __post_init__(self) -> None:
        if not self.tender_id or not self.tender_id.strip():
            raise MalformedDisclosureError("bid_submission", "Missing tender_id on bid")
        if not self.bidder_name or not self.bidder_name.strip():
            raise MalformedDisclosureError(self.tender_id, "Missing bidder_name on bid")
        if self.quoted_amount <= 0:
            raise MalformedDisclosureError(
                self.tender_id, f"Bid amount must be positive, got {self.quoted_amount}"
            )
        if self.amount_inr <= 0:
            self.amount_inr = self.quoted_amount


@dataclass
class TenderNotice:
    """Represents a scraped and parsed government tender notice with bids."""

    tender_id: str
    department: str
    category: str
    title: str
    estimated_value: Optional[float] = None
    emd_amount: Optional[float] = None
    currency: str = "INR"
    source_url: str = ""
    raw_html_path: str = ""
    award_date: str = ""
    disclosed_bid_count: Optional[int] = None
    bid_count_disclosed: bool = True
    bids: list[BidSubmission] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.tender_id or not self.tender_id.strip():
            raise MalformedDisclosureError(self.source_url or "unknown", "Missing tender_id")
        if not self.department or not self.department.strip():
            raise MalformedDisclosureError(self.tender_id, "Missing department")
        if not self.category or not self.category.strip():
            self.category = "General"

    @property
    def bid_count(self) -> int:
        """Total number of bids submitted (disclosed count or parsed bid rows)."""
        if self.disclosed_bid_count is not None:
            return self.disclosed_bid_count
        return len(self.bids)

    @property
    def is_single_bidder(self) -> bool:
        """True when portal discloses that only one vendor bid on the tender."""
        if not self.bid_count_disclosed:
            return False
        return self.bid_count == 1

    @property
    def winning_bid(self) -> Optional[BidSubmission]:
        """Return the flagged winning bid, or lowest quoted bid if none marked."""
        for bid in self.bids:
            if bid.is_winner:
                return bid
        if not self.bids:
            return None
        return min(self.bids, key=lambda b: b.amount_inr)


@dataclass
class AuditFlag:
    """Represents a statistical or procedural anomaly detected by AuditEngine."""

    tender_id: str
    department: str
    category: str
    flag_type: str
    severity: str
    metric_value: float
    threshold: float
    details: str
    raw_html_path: str = ""

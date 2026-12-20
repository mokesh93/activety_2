# Public Procurement & Government Tender Anomaly Detector — Project Documentation

## 1. System Overview & Architecture

This project automates public procurement auditing by crawling multi-department e-procurement disclosures, extracting financial values and identifiers via regular expressions, archiving raw HTML evidence alongside structured CSV datasets, and detecting statistical bidding anomalies using Pandas and NumPy.

```text
[1. E-PROCUREMENT CRAWLER]  src/scraper.py (TenderPortalScraper + Session Retry)
            │
            ▼  (Tender HTML Disclosures & Bid Award Tables)
[2. FINANCIAL REGEX]        src/extractor.py (TenderRegexExtractor: IDs, EMD, INR/USD)
            │
            ▼  (TenderNotice & BidSubmission Objects — src/models.py)
[3. COMPLIANCE ARCHIVE]     src/storage.py (ComplianceFileStore -> Raw HTML + CSVs)
            │
            ▼  (Department & Bid DataFrames)
[4. ANOMALY ENGINE]         src/audit_engine.py (NumPy Z-Score, Benford Chi-Square, HHI)
            │
            ▼
[5. CLI TABLE REPORT]       main.py (Formatted Tables + output/*.csv)
```

---

## 2. File-by-File Breakdown & Important Code Excerpts

### 2.1 `src/exceptions.py` — Custom Exception Hierarchy
**What was done:**
- Defined a dedicated exception hierarchy rooted at `ProcurementAuditError` so portal network failures, malformed HTML disclosures, and invalid currency strings are caught, logged, or raised explicitly rather than failing silently.

**Important Code:**
```python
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
```

**Simple Explanation of Important Lines:**
- `class ProcurementAuditError(Exception):` — Creates one main parent error type so the whole program can catch any audit-related problem in one place.
- `class PortalFetchError(ProcurementAuditError):` — Triggers when a website or local HTML file fails to load or cannot be found.
- `self.raw_snippet = raw_snippet[:200]` — Inside `MalformedDisclosureError`, saves only the first 200 characters of broken HTML so error logs stay short and readable.
- `class FinancialParseError(ProcurementAuditError):` — Triggers when a price or deposit string (like `"N/A"`) cannot be turned into a valid number.

---

### 2.2 `src/models.py` — OOP Domain Models
**What was done:**
- Implemented three dataclasses: `BidSubmission`, `TenderNotice`, and `AuditFlag`.
- Added `__post_init__` validation to enforce positive bid amounts and non-empty `tender_id`, `bidder_name`, and `department` fields (raising `MalformedDisclosureError` when violated).
- Added computed properties on `TenderNotice` (`bid_count`, `is_single_bidder`, and `winning_bid`).

**Important Code:**
```python
@dataclass
class BidSubmission:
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
```

```python
@dataclass
class TenderNotice:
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
    bids: list[BidSubmission] = field(default_factory=list)

    @property
    def is_single_bidder(self) -> bool:
        """True when exactly one vendor bid on the tender."""
        return len(self.bids) == 1

    @property
    def winning_bid(self) -> Optional[BidSubmission]:
        """Return the flagged winning bid, or lowest quoted bid if none marked."""
        for bid in self.bids:
            if bid.is_winner:
                return bid
        if not self.bids:
            return None
        return min(self.bids, key=lambda b: b.amount_inr)
```

**Simple Explanation of Important Lines:**
- `def __post_init__(self):` — Runs automatically right after an object is created to check that the tender ID, vendor name, and bid amount are valid and positive.
- `if self.amount_inr <= 0: self.amount_inr = self.quoted_amount` — If an INR-converted amount wasn't given separately, defaults it to the quoted amount.
- `return len(self.bids) == 1` (`is_single_bidder`) — Quickly checks whether only one company bid on a tender (a major red flag for rigged specifications).
- `for bid in self.bids: if bid.is_winner: return bid` — Returns the officially marked winner; if none is marked, picks the lowest-priced bid using `min(...)`.

---

### 2.3 `src/extractor.py` — Financial & Identifier Regex Engine
**What was done:**
- Built `TenderRegexExtractor` to extract canonical tender IDs (`2025_PWD_...`, `GEM/2025/...`, `NIT-2025-...`), Earnest Money Deposits (`extract_emd`), and normalized bidder names (`clean_bidder_name`).
- Implemented `parse_currency` to parse INR (`₹`, `Rs.`, `INR`) and USD (`$`, `USD`) strings with Indian/Western commas and scale suffixes (`Lakhs`, `Crores`, `K`, `M`, `B`), converting USD values into INR (`amount_inr`) for cross-currency statistical comparisons.
- Added row-level accuracy counters (`total_bid_rows_seen`, `exact_currency_rows_parsed`, `extraction_accuracy`) to measure **Financial Extraction Accuracy**.

**Important Code:**
```python
class TenderRegexExtractor:
    DEFAULT_USD_TO_INR = 85.0

    TENDER_ID_PATTERN = re.compile(
        r"\b(?:GEM|NIT|TND|RFP|RFQ|PROC|[A-Z]{2,6})[-/_](?:20\d{2}|19\d{2})[-/_][A-Z0-9/_-]{2,24}\b"
        r"|\b20\d{2}[-/_][A-Z]{2,10}[-/_]\d{3,8}(?:[-/_]\d{1,4})?\b",
        re.IGNORECASE,
    )

    CURRENCY_PATTERN = re.compile(
        r"^\s*(?P<prefix>INR|USD|Rs\.?|₹|\$)?\s*"
        r"(?P<number>\d{1,3}(?:,\d{2,3})*(?:\.\d+)?|\d+(?:\.\d+)?)\s*"
        r"(?P<unit>Crores?|Cr\.?|Lakhs?|Lacs?|Lac|Million|Mn|M|Billion|Bn|B|Thousand|K)?\s*"
        r"(?P<suffix>INR|USD|Rs\.?|₹|\$)?\s*$",
        re.IGNORECASE,
    )

    UNIT_MULTIPLIERS = {
        "cr": 1e7, "crore": 1e7, "crores": 1e7,
        "lakh": 1e5, "lakhs": 1e5, "lac": 1e5, "lacs": 1e5,
        "k": 1e3, "thousand": 1e3,
        "m": 1e6, "mn": 1e6, "million": 1e6,
        "b": 1e9, "bn": 1e9, "billion": 1e9,
    }
```

```python
    def parse_currency(self, raw_value: str, track_stats: bool = True) -> ParsedCurrency:
        if track_stats:
            self.total_bid_rows_seen += 1
        ...
        multiplier = self.UNIT_MULTIPLIERS.get(unit_str, 1.0)
        amount = round(base_number * multiplier, 2)
        amount_inr = round(amount * self.usd_to_inr, 2) if currency == "USD" else amount

        if track_stats:
            self.exact_currency_rows_parsed += 1
        return ParsedCurrency(amount=amount, currency=currency, amount_inr=amount_inr, raw_text=text)
```

**Simple Explanation of Important Lines:**
- `TENDER_ID_PATTERN = re.compile(...)` — A regex pattern that finds official tender codes like `2025_PWD_10101_1`, `GEM/2025/B/410201`, or `NIT-2025-IT-0001` inside text.
- `CURRENCY_PATTERN = re.compile(...)` — Splits a messy price string into 4 parts: currency prefix (`₹`, `Rs.`, `$`), number (`1,18,50,000.00`), scale word (`Lakhs`, `Crores`, `K`), and currency suffix.
- `UNIT_MULTIPLIERS = { "cr": 1e7, "lakh": 1e5, ... }` — Lookup table that multiplies `1.25 Cr` by 10 million (`1e7`) or `85.40 Lakhs` by 100,000 (`1e5`).
- `self.total_bid_rows_seen += 1` / `self.exact_currency_rows_parsed += 1` — Counts how many bid prices were attempted vs. successfully parsed so we can calculate **Financial Extraction Accuracy %**.
- `amount_inr = round(amount * self.usd_to_inr, 2) if currency == "USD" else amount` — Converts USD bids into INR so all bids can be compared fairly on the same scale.

---

### 2.4 `src/scraper.py` — E-Procurement Crawler & HTML Parser
**What was done:**
- Implemented `TenderPortalScraper` with a `requests.Session` configured with `HTTPAdapter` and `urllib3.util.retry.Retry` (retrying `429`, `500`, `502`, `503`, `504` with exponential backoff).
- Supported both live HTTP/HTTPS URLs and local HTML files (`fetch_html`), enabling deterministic offline testing and demos.
- Parsed tender disclosure containers (`section.tender-notice`, `div.tender-notice`, `article.tender-notice`) and bid award tables (`table.bid-table`), dynamically resolving columns while preventing `"bid"` from colliding with `"bidder"`.

**Important Code:**
```python
    @staticmethod
    def _build_retry_session(max_retries: int, backoff_factor: float) -> requests.Session:
        session = requests.Session()
        retry = Retry(
            total=max_retries,
            read=max_retries,
            connect=max_retries,
            status_forcelist=(429, 500, 502, 503, 504),
            backoff_factor=backoff_factor,
            allowed_methods=("GET", "HEAD"),
            raise_on_status=False,
        )
        adapter = HTTPAdapter(max_retries=retry)
        session.mount("http://", adapter)
        session.mount("https://", adapter)
        session.headers.update(TenderPortalScraper.DEFAULT_HEADERS)
        return session
```

```python
        bidder_idx = self._find_col_index(headers, ("bidder", "vendor", "organization", "firm"), default=0)
        amount_idx = self._find_col_index(
            headers,
            ("quoted", "amount", "value", "price", "bid amount", "bid value"),
            default=1,
            exclude={bidder_idx},
        )
        status_idx = self._find_col_index(
            headers,
            ("status", "rank", "result", "award"),
            default=2,
            exclude={bidder_idx, amount_idx},
        )
```

**Simple Explanation of Important Lines:**
- `Retry(total=max_retries, status_forcelist=(429, 500, 502, 503, 504), backoff_factor=backoff_factor)` — Tells the crawler to wait and automatically retry if a government server is busy or temporarily down.
- `session.mount("http://", adapter)` / `session.mount("https://", adapter)` — Attaches that retry rule to every web request made by the scraper.
- `exclude={bidder_idx}` — Ensures the `"Quoted Amount"` column search skips the `"Bidder Organization"` column (because the word `"bid"` appears inside `"bidder"`!).

---

### 2.5 `src/storage.py` — Evidentiary Archive & CSV Persistence
**What was done:**
- Built `ComplianceFileStore` to archive each tender's raw HTML block under `data/raw_html/<sanitized_tender_id>.html` and attach the verified path to `TenderNotice.raw_html_path`.
- Exported structured Pandas DataFrames to `output/tenders.csv`, `output/bids.csv`, `output/audit_flags.csv`, and `output/department_metrics.csv`.

**Important Code:**
```python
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
```

**Simple Explanation of Important Lines:**
- `target = self.raw_html_dir / self._safe_filename(tender_id)` — Replaces unsafe symbols like `/` in a tender ID with `_` so it becomes a valid filename (e.g., `GEM_2025_B_410201.html`).
- `target.write_text(raw_html, encoding="utf-8")` — Saves the exact raw HTML proof to disk before any analysis happens.
- `notice.raw_html_path = self.save_raw_html(...)` — Stores that saved file's path inside the `TenderNotice` object so every future anomaly flag links directly back to its HTML evidence.

---

### 2.6 `src/audit_engine.py` — Statistical Anomaly Detection Engine
**What was done:**
- Implemented `AuditEngine` using Pandas and NumPy to evaluate all **6 Core Metrics**:
  1. **Benford's Law Chi-Square** (`compute_benford_chi_square`): Tests leading non-zero digits `1..9` against expected Benford counts $E_d = N \cdot \log_{10}(1 + 1/d)$ and flags departments with $N \ge 20$ and $\chi^2 > 15.507$.
  2. **Bid Spread Z-Score**: Computes $( \text{Winning Bid} - \mu_{\text{category}} ) / \sigma_{\text{category}}$ per category (with guardrails `count >= 3` and `std > 0`) and flags $|Z| > 2.5$.
  3. **Single-Bidder Tender Rate**: Computes $(\text{Single-Bidder Tenders} / \text{Total Tenders}) \times 100$ per department and flags individual single-bidder awards.
  4. **Financial Extraction Accuracy**: Uses the extraction success percentage tracked by `TenderRegexExtractor`.
  5. **Repeat-Winner Collusion Index (HHI)** (`compute_hhi`): Computes $\sum s_i^2$ on a $0\text{–}10000$ scale over vendor award value shares per department and flags $\text{HHI} > 2500$.
  6. **Audit Trail Completeness** (`compute_audit_trail_completeness`): Verifies on disk (`Path.is_file()`) that every flagged item has a saved raw HTML evidence file.

**Important Code:**
```python
    BENFORD_EXPECTED_PROBS = np.array(
        [np.log10(1.0 + 1.0 / d) for d in range(1, 10)], dtype=float
    )

    def compute_benford_chi_square(self, amounts: pd.Series) -> tuple[float, int]:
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
        total = float(winning_amounts_by_vendor.sum())
        if total <= 0:
            return 0.0
        shares_pct = (winning_amounts_by_vendor / total) * 100.0
        return round(float(np.sum(np.square(shares_pct))), 2)
```

```python
        cat_stats = z_df.groupby("category")["winning_amount_inr"].agg(["count", "mean", "std"])
        z_df = z_df.merge(cat_stats, on="category", how="left")
        z_df["bid_z_score"] = np.where(
            (z_df["count"] >= self.MIN_CATEGORY_TENDERS) & (z_df["std"] > 0),
            (z_df["winning_amount_inr"] - z_df["mean"]) / z_df["std"],
            np.nan,
        )
```

**Simple Explanation of Important Lines:**
- `BENFORD_EXPECTED_PROBS = np.array([np.log10(1.0 + 1.0 / d) ...])` — Calculates Benford's natural probability for each leading digit `1` through `9` (in real financial data, `1` appears ~30.1% of the time while `9` appears only ~4.6%).
- `chi_square = float(np.sum(((observed - expected) ** 2) / expected))` — Measures how far a department's actual leading digits drift from Benford's expected counts; values above `15.507` signal suspicious number manipulation.
- `shares_pct = (winning_amounts_by_vendor / total) * 100.0` then `np.sum(np.square(shares_pct))` — Computes the **HHI (Herfindahl-Hirschman Index)** by squaring each vendor's market share percentage; if one vendor dominates, HHI shoots past `2500`.
- `(z_df["winning_amount_inr"] - z_df["mean"]) / z_df["std"]` — Computes the **Bid Spread Z-Score** (how many standard deviations a winning bid is above or below the category average); `|Z| > 2.5` flags an abnormally expensive or predatory bid.
- `(z_df["count"] >= self.MIN_CATEGORY_TENDERS) & (z_df["std"] > 0)` — Safety check so we never divide by zero or flag categories with fewer than 3 tenders.

---

### 2.7 `main.py` — CLI Runner & Table Formatter
**What was done:**
- Anchored default directory paths (`DEFAULT_SAMPLE_PORTALS_DIR`, `DEFAULT_RAW_HTML_DIR`, `DEFAULT_OUTPUT_DIR`) to `PROJECT_ROOT = Path(__file__).resolve().parent` so the script executes properly from any working directory.
- Added `format_table()` using pure Python + `textwrap` to display neat, aligned ASCII bordered tables for:
  1. Audit Execution Summary
  2. 6 Core Evaluation Metrics (Overall)
  3. Department-Level Breakdown
  4. Flagged Anomalies (with wrapped details)
  5. Generated Audit Artifacts

**Important Code:**
```python
PROJECT_ROOT = Path(__file__).resolve().parent
DEFAULT_RAW_HTML_DIR = PROJECT_ROOT / "data" / "raw_html"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "output"
DEFAULT_SAMPLE_PORTALS_DIR = PROJECT_ROOT / "data" / "sample_portals"
```

```python
def format_table(
    headers: list[str],
    rows: list[list[object]],
    right_align_cols: set[int] | None = None,
    max_col_widths: dict[int, int] | None = None,
) -> str:
    """Render headers and rows as a clean, aligned ASCII bordered table."""
    ...
    border = "+" + "+".join("-" * (w + 2) for w in col_widths) + "+"
    ...
```

**Simple Explanation of Important Lines:**
- `PROJECT_ROOT = Path(__file__).resolve().parent` — Finds the exact folder where `main.py` lives so the script finds `data/` and `output/` even if you run it from a different folder like `C:\Users\lagslayer`.
- `format_table(...)` — Measures the longest text in each column, wraps long sentences (`textwrap.wrap`), and draws `+---+` and `|` borders so terminal reports look like neat tables.

---

### 2.8 Multi-Department Portal Fixtures (`data/sample_portals/`)
**What was done:**
- Created three realistic portal HTML files (`32` tenders, `99` bid rows total) to simulate real procurement anomalies and a healthy baseline:
  - `data/sample_portals/pwd_roads.html` — Public Works Department (`12` tenders): Indian comma/`Lakhs`/`Crores` formats, `3` single-bidder tenders (`25.0%`), `1` inflated winning bid outlier (`2025_PWD_10108_1`, `Z = 2.665`), and repeat-winner concentration (`HHI = 6638.94`).
  - `data/sample_portals/health_medical.html` — Directorate of Health Services (`10` tenders): Mixed USD & INR quotes and leading-digit skew (`Benford Chi2 = 199.38`).
  - `data/sample_portals/it_egov.html` — Department of IT & e-Governance (`10` tenders): Competitive baseline (`Benford Chi2 = 10.83`, `0` single-bidder tenders, `HHI = 1013.42`).

---

### 2.9 Automated Test Suite (`tests/`)
**What was done:**
- `tests/test_extractor.py`: Verifies tender ID patterns, INR commas/`Lakhs`/`Crores`, USD-to-INR conversion, EMD extraction, bidder name normalization, and accuracy degradation on malformed rows (`FinancialParseError`).
- `tests/test_scraper_and_storage.py`: Verifies `PortalFetchError` on missing files, `MalformedDisclosureError` on missing bid tables, raw HTML archiving, and CSV generation.
- `tests/test_audit_engine.py`: End-to-end integration test across all 3 sample portals verifying all 4 flag types (`BID_SPREAD_ZSCORE_OUTLIER`, `SINGLE_BIDDER_TENDER`, `BENFORD_LAW_VIOLATION`, `REPEAT_WINNER_CONCENTRATION_HHI`), `100.0%` extraction accuracy, and `100.0%` audit trail completeness.

---

## 3. Running the Project & Tests

```powershell
# Run the full audit pipeline (with neat table output)
python -u "c:\Users\lagslayer\Downloads\activety\main.py"

# Run the unit and integration test suite
python -m unittest discover -s tests -v
```

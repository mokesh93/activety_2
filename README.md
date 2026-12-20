# Public Procurement & Government Tender Anomaly Detector

An automated Python crawler, regex financial parser, evidentiary archive, and statistical anomaly detection pipeline for auditing public procurement tenders and contract awards.

---

## System Architecture

```text
[1. E-PROCUREMENT CRAWLER]  src/scraper.py (TenderPortalScraper + Session Retry)
            │
            ▼  (Live UK OCDS / World Bank / India APIs or Local HTML Portals)
[2. FINANCIAL REGEX]        src/extractor.py (TenderRegexExtractor: IDs, EMD, Multi-Currency)
            │
            ▼  (TenderNotice & BidSubmission Objects — src/models.py)
[3. COMPLIANCE ARCHIVE]     src/storage.py (ComplianceFileStore -> Raw HTML + CSVs)
            │
            ▼  (Department & Bid DataFrames)
[4. ANOMALY ENGINE]         src/audit_engine.py (NumPy Z-Score, Benford Chi-Square, HHI)
            │
            ▼
[5. CLI TABLE REPORT]       main.py (Formatted ASCII Tables + output/*.csv)
```

---

## Key Features

- **Multi-Source Data Collection (`TenderPortalScraper`):**
  - **Live External Websites:** Fetches real public contract awards from **UK Contracts Finder (OCDS API)** and **World Bank Procurement Notices** (including a dedicated **`--source india`** mode for Indian government agencies such as `PWD (HP)`, `DOE (HP)`, `DRINKING WATER`, and `DOF`).
  - **Local / Custom HTML Portals:** Parses multi-department HTML tender disclosures using `BeautifulSoup` with `requests.Session` + exponential retry backoff.
- **Regex Financial & Identifier Extraction (`TenderRegexExtractor`):**
  - Extracts canonical tender IDs, Earnest Money Deposits (EMD), and cleaned vendor organization names.
  - Parses `INR` (`₹`, `Rs.`, Indian commas, `Lakhs`, `Crores`), `USD`, `GBP`, `EUR`, and other ISO-4217 currencies into normalized values for cross-currency comparison.
- **Custom Exception Handling (`src/exceptions.py`):**
  - Structured error hierarchy (`ProcurementAuditError`, `PortalFetchError`, `MalformedDisclosureError`, `FinancialParseError`) supporting both `strict=False` batch auditing and `strict=True` validation.
- **Evidentiary Archiving (`ComplianceFileStore`):**
  - Persists raw HTML snapshots per tender in `data/raw_html/` and exports structured CSV reports (`tenders.csv`, `bids.csv`, `audit_flags.csv`, `department_metrics.csv`) in `output/`.
- **Neat CLI Reporting (`main.py`):**
  - Displays aligned bordered tables for the Audit Summary, 6 Core Evaluation Metrics, Department-Level Breakdown, Flagged Anomalies, and Generated Artifacts.

---

## 6 Core Evaluation Metrics

| # | Metric | Formula / Method | Threshold / Target | Purpose |
| :-: | :--- | :--- | :--- | :--- |
| 1 | **Benford's Law Chi-Square** | $\sum_{d=1}^{9} \frac{(O_d - E_d)^2}{E_d}$, $E_d = N \log_{10}(1 + 1/d)$ | $\le 15.507$ ($N \ge 20$) | Flags unnatural leading-digit distributions in bid amounts |
| 2 | **Bid Spread Z-Score** | $(\text{Winning Bid} - \mu_{\text{cat}}) / \sigma_{\text{cat}}$ | $\|Z\| \le 2.5$ ($\text{count} \ge 3$) | Detects inflated or predatory winning bids |
| 3 | **Single-Bidder Tender Rate** | $(\text{1-Bid Tenders} / \text{Total Tenders}) \times 100$ | Minimize | Highlights potential restrictive specifications or direct awards |
| 4 | **Financial Extraction Accuracy** | $(\text{Exact Values Parsed} / \text{Total Bid Rows}) \times 100$ | `100.00%` | Validates regex handling of commas, `Lakhs`/`Crores`, and currencies |
| 5 | **Repeat-Winner Collusion (HHI)** | $\sum s_i^2$ (vendor award value share %) | $\le 2500$ ($\text{tenders} \ge 3$) | Measures vendor concentration within departments |
| 6 | **Audit Trail Completeness** | $(\text{Flags with Saved Raw HTML} / \text{Total Flags}) \times 100$ | `100.00%` | Ensures evidentiary traceability to raw HTML on disk |

---

## Project Structure

```text
activety/
├── main.py                        # CLI runner and ASCII table report formatter
├── requirements.txt               # Python dependencies
├── PROJECT_DOCUMENTATION.md       # Detailed code walkthrough and line explanations
├── src/
│   ├── __init__.py
│   ├── exceptions.py              # Custom exception hierarchy
│   ├── models.py                  # TenderNotice, BidSubmission, AuditFlag dataclasses
│   ├── extractor.py               # TenderRegexExtractor (IDs, EMD, INR/USD/GBP/EUR)
│   ├── scraper.py                 # TenderPortalScraper (live APIs + HTML parser)
│   ├── storage.py                 # ComplianceFileStore (raw HTML + CSV exports)
│   └── audit_engine.py            # AuditEngine (Benford, Z-score, HHI, 6 metrics)
├── data/
│   ├── sample_portals/            # Offline multi-department HTML fixtures (32 tenders)
│   └── raw_html/                  # Archived raw tender HTML disclosures
├── output/
│   ├── tenders.csv
│   ├── bids.csv
│   ├── audit_flags.csv
│   └── department_metrics.csv
└── tests/
    ├── test_extractor.py
    ├── test_scraper_and_storage.py
    ├── test_audit_engine.py
    └── test_external_sources.py
```

---

## Installation

Requires Python 3.10+ (tested on Python 3.13).

```powershell
pip install -r requirements.txt
```

---

## Usage

### Run Live External Audits (Default)
```powershell
# Live UK Contracts Finder + World Bank Contract Awards
python main.py

# Live Indian Government Contract Awards (World Bank India Feed)
python main.py --source india --limit 60

# Live UK Contracts Finder only
python main.py --source uk --limit 50

# Live World Bank global awards only
python main.py --source worldbank --limit 50
```

### Run Offline Demo Portals
```powershell
python main.py --source local
```

### Run Custom URLs or HTML Files
```powershell
python main.py https://example.gov/tenders.html
python main.py path\to\portal_page.html
```

### CLI Options
- `--source {live,india,uk,worldbank,local}` (default: `live`)
- `--limit <N>` — Number of records to fetch per external source (default: `50`)
- `--raw-html-dir <PATH>` — Output directory for raw HTML snapshots (default: `data/raw_html`)
- `--output-dir <PATH>` — Output directory for generated CSVs (default: `output`)

---

## Running Tests

```powershell
python -m unittest discover -s tests -v
```

All `14` unit and integration tests run offline without requiring network access.

---

## Live External Data Sources

- **UK Contracts Finder (OCDS API):** https://www.contractsfinder.service.gov.uk/
- **World Bank Procurement Notices (Global & India):** https://projects.worldbank.org/en/projects-operations/procurement

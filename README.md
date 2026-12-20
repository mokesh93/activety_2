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

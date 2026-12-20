"""E-procurement portal crawler with retry session and HTML/API disclosure parsers."""

import html as html_lib
import json
import re
from pathlib import Path
from typing import Any, Iterable, Optional, Union
from urllib.parse import urlparse

import requests
from bs4 import BeautifulSoup, Tag
from requests.adapters import HTTPAdapter
from urllib3.util.retry import Retry

from src.exceptions import (
    FinancialParseError,
    MalformedDisclosureError,
    PortalFetchError,
)
from src.extractor import TenderRegexExtractor
from src.models import BidSubmission, TenderNotice


class TenderPortalScraper:
    """Crawls government e-procurement portals (HTTP or local HTML) into TenderNotice objects."""

    DEFAULT_HEADERS = {
        "User-Agent": "PublicProcurementAuditBot/1.0 (+compliance-audit)",
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,application/json;q=0.8,*/*;q=0.8",
    }

    UK_CONTRACTS_FINDER_URL = (
        "https://www.contractsfinder.service.gov.uk/Published/Notices/OCDS/Search"
    )
    WORLD_BANK_NOTICES_URL = "https://search.worldbank.org/api/v2/procnotices"

    WB_GROUP_MAP = {
        "CS": "Consultancy Services",
        "GO": "Goods",
        "CW": "Civil Works",
        "NC": "Non-Consulting Services",
    }

    WB_SIGNED_PRICE_PATTERN = re.compile(
        r"Signed\s+Contract\s+price\s*[:\-]?\s*(?:<[^>]+>\s*)*([A-Z]{3}\s*[\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    WB_PRICE_PATTERN = re.compile(
        r"(?:Final\s+Evaluation\s+Price|Evaluated\s+Bid\s+Price|Bid\s+Price\s+at\s+Opening)\s*[:\-]?\s*"
        r"(?:<[^>]+>\s*)*([A-Z]{3}\s*[\d,]+(?:\.\d+)?)",
        re.IGNORECASE,
    )
    WB_ANY_CURRENCY_PATTERN = re.compile(r"\b([A-Z]{3}\s+[\d,]+(?:\.\d+)?)\b")

    def __init__(
        self,
        extractor: Optional[TenderRegexExtractor] = None,
        timeout: int = 15,
        max_retries: int = 3,
        backoff_factor: float = 0.5,
    ) -> None:
        self.extractor = extractor or TenderRegexExtractor()
        self.timeout = timeout
        self.session = self._build_retry_session(max_retries=max_retries, backoff_factor=backoff_factor)
        self.disclosure_errors: list[str] = []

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

    def fetch_html(self, source: Union[str, Path]) -> str:
        """Fetch raw HTML from an HTTP/HTTPS URL or a local file path."""
        source_str = str(source)
        parsed = urlparse(source_str)
        if parsed.scheme in {"http", "https"}:
            try:
                response = self.session.get(source_str, timeout=self.timeout)
                response.raise_for_status()
                return response.text
            except requests.RequestException as exc:
                raise PortalFetchError(source_str, str(exc)) from exc

        path = Path(source_str)
        if not path.is_file():
            raise PortalFetchError(source_str, "Local HTML file does not exist")
        try:
            return path.read_text(encoding="utf-8")
        except OSError as exc:
            raise PortalFetchError(source_str, str(exc)) from exc

    def fetch_json(self, url: str, params: Optional[dict[str, Any]] = None) -> dict[str, Any]:
        """Fetch JSON payload from an external HTTP/HTTPS procurement API."""
        try:
            response = self.session.get(url, params=params, timeout=self.timeout)
            response.raise_for_status()
            return response.json()
        except (requests.RequestException, ValueError) as exc:
            raise PortalFetchError(url, str(exc)) from exc

    def scrape_uk_contracts_finder(
        self,
        limit: int = 50,
        stages: str = "award",
        url: Optional[str] = None,
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Crawl live UK government contract awards via Contracts Finder OCDS API."""
        target_url = url or self.UK_CONTRACTS_FINDER_URL
        params = None if url and "?" in url else {"stages": stages, "limit": min(max(limit, 1), 100)}
        payload = self.fetch_json(target_url, params=params)
        return self.parse_uk_contracts_finder_json(payload, source_url=target_url, strict=strict)

    def parse_uk_contracts_finder_json(
        self,
        payload: dict[str, Any],
        source_url: str = UK_CONTRACTS_FINDER_URL,
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Parse UK Contracts Finder OCDS release package into (TenderNotice, snapshot_html)."""
        releases = payload.get("releases") or []
        results: list[tuple[TenderNotice, str]] = []

        for rel in releases:
            try:
                tender = rel.get("tender") or {}
                awards = rel.get("awards") or []
                if not awards:
                    continue

                award = awards[0]
                val = award.get("value") or tender.get("value") or {}
                raw_num = val.get("amount")
                curr = (val.get("currency") or "GBP").upper()
                if raw_num is None:
                    raise MalformedDisclosureError(
                        rel.get("ocid") or source_url, "Missing award value amount"
                    )

                raw_amount_str = f"{curr} {raw_num}"
                parsed_amt = self.extractor.parse_currency(raw_amount_str, track_stats=True)

                tender_id = str(rel.get("ocid") or tender.get("id") or rel.get("id") or "").strip()
                buyer_name = str((rel.get("buyer") or {}).get("name") or "UK Public Sector").strip()
                category = str(
                    tender.get("mainProcurementCategory")
                    or (tender.get("classification") or {}).get("description")
                    or "General"
                ).strip().title()
                title = str(tender.get("title") or tender_id).strip()
                award_date = str(award.get("date") or rel.get("date") or "")[:10]

                suppliers = award.get("suppliers") or []
                if suppliers and suppliers[0].get("name"):
                    bidder_name = self.extractor.clean_bidder_name(str(suppliers[0]["name"]))
                else:
                    bidder_name = "Undisclosed Supplier"

                est_val_obj = tender.get("value") or {}
                est_inr: Optional[float] = None
                if est_val_obj.get("amount") is not None:
                    try:
                        est_curr = (est_val_obj.get("currency") or curr).upper()
                        est_inr = self.extractor.parse_currency(
                            f"{est_curr} {est_val_obj['amount']}", track_stats=False
                        ).amount_inr
                    except FinancialParseError:
                        est_inr = None

                num_tenderers = tender.get("numberOfTenderers")
                proc_method = str(tender.get("procurementMethod") or "").lower()
                if isinstance(num_tenderers, int) and num_tenderers >= 1:
                    disclosed_count: Optional[int] = num_tenderers
                    count_disclosed = True
                elif proc_method in {"direct", "limited"}:
                    disclosed_count = 1
                    count_disclosed = True
                else:
                    disclosed_count = None
                    count_disclosed = False

                bid = BidSubmission(
                    tender_id=tender_id,
                    bidder_name=bidder_name,
                    raw_amount=raw_amount_str,
                    quoted_amount=parsed_amt.amount,
                    currency=parsed_amt.currency,
                    amount_inr=parsed_amt.amount_inr,
                    is_winner=True,
                    rank=1,
                )
                notice = TenderNotice(
                    tender_id=tender_id,
                    department=buyer_name,
                    category=category,
                    title=title,
                    estimated_value=est_inr,
                    currency=parsed_amt.currency,
                    source_url=source_url,
                    award_date=award_date,
                    disclosed_bid_count=disclosed_count,
                    bid_count_disclosed=count_disclosed,
                    bids=[bid],
                )
                snapshot_html = (
                    f"<section class='tender-notice' data-source='uk-contracts-finder'>\n"
                    f"  <h2>{html_lib.escape(title)}</h2>\n"
                    f"  <p><b>OCID:</b> {html_lib.escape(tender_id)} | "
                    f"<b>Buyer:</b> {html_lib.escape(buyer_name)} | "
                    f"<b>Category:</b> {html_lib.escape(category)} | "
                    f"<b>Supplier:</b> {html_lib.escape(bidder_name)} | "
                    f"<b>Award:</b> {html_lib.escape(raw_amount_str)}</p>\n"
                    f"  <pre class='raw-source-json'>{html_lib.escape(json.dumps(rel, indent=2))}</pre>\n"
                    f"</section>"
                )
                results.append((notice, snapshot_html))
            except (MalformedDisclosureError, FinancialParseError) as exc:
                if strict:
                    raise
                self.disclosure_errors.append(str(exc))

        return results

    def scrape_world_bank_awards(
        self,
        rows: int = 50,
        country: Optional[str] = None,
        qterm: Optional[str] = None,
        url: Optional[str] = None,
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Crawl live World Bank Contract Award HTML disclosures."""
        target_url = url or self.WORLD_BANK_NOTICES_URL
        params: Optional[dict[str, Any]] = None
        if not (url and "?" in url):
            params = {
                "format": "json",
                "rows": rows,
                "notice_type": "Contract Award",
            }
            if qterm:
                params["qterm"] = qterm
        payload = self.fetch_json(target_url, params=params)
        return self.parse_world_bank_json(
            payload, source_url=target_url, country_filter=country, strict=strict
        )

    def scrape_india_tenders(
        self,
        rows: int = 60,
        url: Optional[str] = None,
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Crawl live Indian government contract awards (PWD, Water, Fisheries, etc.)."""
        return self.scrape_world_bank_awards(
            rows=rows,
            country="India",
            qterm="India",
            url=url,
            strict=strict,
        )

    @staticmethod
    def _extract_indian_department(ref_no: str, project_name: str) -> str:
        """Derive Indian department/agency name from reference code or project name."""
        # Matches codes like IN-PWD (HP)-568856-CW-RFB or IN-DRINKING WATER-553106-CW-RFB
        match = re.match(r"^IN-([A-Za-z0-9 ()&/._-]+?)-\d{4,8}-", ref_no)
        if match:
            agency = match.group(1).strip()
            return f"India - {agency}"
        if project_name:
            short_proj = project_name[:32].strip()
            return f"India - {short_proj}"
        return "India - Central/State Agency"

    def parse_world_bank_json(
        self,
        payload: dict[str, Any],
        source_url: str = WORLD_BANK_NOTICES_URL,
        country_filter: Optional[str] = None,
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Parse World Bank procnotices JSON containing HTML notice_text disclosures."""
        notices = payload.get("procnotices") or []
        results: list[tuple[TenderNotice, str]] = []

        for rec in notices:
            try:
                country = str(rec.get("project_ctry_name") or "Global").strip()
                if country_filter and country.lower() != country_filter.lower():
                    continue

                raw_notice_html = str(rec.get("notice_text") or "").strip()
                if not raw_notice_html:
                    raise MalformedDisclosureError(
                        str(rec.get("id") or source_url), "Empty notice_text HTML"
                    )

                ref_no = str(rec.get("bid_reference_no") or "").strip()
                tender_id = (
                    ref_no
                    or str(rec.get("id") or "").strip()
                )
                project_name = str(rec.get("project_name") or "").strip()
                if country.lower() == "india":
                    department = self._extract_indian_department(ref_no, project_name)
                else:
                    department = f"World Bank - {country}"
                proc_group = str(rec.get("procurement_group") or "").upper()
                category = self.WB_GROUP_MAP.get(proc_group, "General")
                title = str(
                    rec.get("bid_description") or project_name or tender_id
                ).strip()
                award_date = str(rec.get("noticedate") or "")

                soup = BeautifulSoup(raw_notice_html, "html.parser")
                bidder_name = self._extract_wb_bidder(soup)
                raw_amount_str = self._extract_wb_price(raw_notice_html, soup)
                if not raw_amount_str:
                    raise MalformedDisclosureError(tender_id, "No currency amount found in notice_text")

                parsed_amt = self.extractor.parse_currency(raw_amount_str, track_stats=True)
                method_code = str(rec.get("procurement_method_code") or "").upper()
                is_direct = method_code in {"DIR", "CDS", "SSS"}

                bid = BidSubmission(
                    tender_id=tender_id,
                    bidder_name=bidder_name,
                    raw_amount=raw_amount_str,
                    quoted_amount=parsed_amt.amount,
                    currency=parsed_amt.currency,
                    amount_inr=parsed_amt.amount_inr,
                    is_winner=True,
                    rank=1,
                )
                notice = TenderNotice(
                    tender_id=tender_id,
                    department=department,
                    category=category,
                    title=title,
                    currency=parsed_amt.currency,
                    source_url=source_url,
                    award_date=award_date,
                    disclosed_bid_count=1 if is_direct else None,
                    bid_count_disclosed=is_direct,
                    bids=[bid],
                )
                full_snapshot = (
                    f"<section class='tender-notice' data-source='world-bank' data-id='{html_lib.escape(str(rec.get('id', '')))}'>\n"
                    f"  <h2>{html_lib.escape(title)}</h2>\n"
                    f"  <div class='wb-raw-notice'>{raw_notice_html}</div>\n"
                    f"</section>"
                )
                results.append((notice, full_snapshot))
            except (MalformedDisclosureError, FinancialParseError) as exc:
                if strict:
                    raise
                self.disclosure_errors.append(str(exc))

        return results

    def _extract_wb_bidder(self, soup: BeautifulSoup) -> str:
        """Extract awarded firm/bidder name from World Bank HTML disclosure."""
        skip_terms = (
            "project:",
            "loan/",
            "bid/contract",
            "procurement method",
            "scope of contract",
            "notice version",
            "date notification",
            "duration",
            "awarded firm",
            "awarded bidder",
            "final evaluation",
            "signed contract",
            "price:",
            "minimum qualifying",
            "qualifying score",
            "technical score",
            "financial score",
            "evaluated",
            "shortlisted",
            "rejected",
        )
        for bold in soup.select("b"):
            txt = bold.get_text(" ", strip=True)
            if not txt:
                continue
            lower = txt.lower()
            if any(skip in lower for skip in skip_terms):
                continue
            cleaned = re.sub(r"\(\s*\d{4,10}\s*\)$", "", txt).strip()
            cleaned = self.extractor.clean_bidder_name(cleaned)
            if cleaned:
                return cleaned
        return "Undisclosed Awarded Firm"

    def _extract_wb_price(self, raw_html: str, soup: BeautifulSoup) -> Optional[str]:
        """Extract signed or evaluated contract amount from World Bank HTML."""
        for pattern in (self.WB_SIGNED_PRICE_PATTERN, self.WB_PRICE_PATTERN):
            match = pattern.search(raw_html)
            if match:
                return re.sub(r"\s+", " ", match.group(1)).strip()
        text = soup.get_text(" ", strip=True)
        fallback = self.WB_ANY_CURRENCY_PATTERN.search(text)
        if fallback:
            return re.sub(r"\s+", " ", fallback.group(1)).strip()
        return None

    def parse_portal_html(
        self,
        html: str,
        source_label: str = "portal",
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Parse a portal HTML page into (TenderNotice, raw_tender_html) pairs."""
        if not html or not html.strip():
            raise MalformedDisclosureError(source_label, "Empty HTML document")

        soup = BeautifulSoup(html, "html.parser")
        containers = soup.select("section.tender-notice, div.tender-notice, article.tender-notice")
        if not containers:
            raise MalformedDisclosureError(
                source_label,
                "No tender-notice containers found in HTML",
                raw_snippet=html,
            )

        results: list[tuple[TenderNotice, str]] = []
        for container in containers:
            try:
                notice = self._parse_tender_container(container, source_label=source_label, strict=strict)
                results.append((notice, str(container)))
            except MalformedDisclosureError as exc:
                if strict:
                    raise
                self.disclosure_errors.append(str(exc))
        return results

    def scrape_sources(
        self,
        sources: Iterable[Union[str, Path]],
        strict: bool = False,
    ) -> list[tuple[TenderNotice, str]]:
        """Crawl multiple URLs, live OCDS/World Bank APIs, or local HTML files."""
        all_tenders: list[tuple[TenderNotice, str]] = []
        for source in sources:
            source_str = str(source)
            if "contractsfinder.service.gov.uk/Published/Notices/OCDS" in source_str:
                all_tenders.extend(self.scrape_uk_contracts_finder(url=source_str, strict=strict))
                continue
            if "search.worldbank.org/api/v2/procnotices" in source_str:
                all_tenders.extend(self.scrape_world_bank_awards(url=source_str, strict=strict))
                continue

            html = self.fetch_html(source)
            parsed = self.parse_portal_html(html, source_label=source_str, strict=strict)
            all_tenders.extend(parsed)
        return all_tenders

    def _parse_tender_container(
        self,
        container: Tag,
        source_label: str,
        strict: bool,
    ) -> TenderNotice:
        tender_id_el = container.select_one(".tender-id")
        raw_id_text = tender_id_el.get_text(" ", strip=True) if tender_id_el else container.get_text(" ", strip=True)
        tender_id = self.extractor.extract_tender_id(raw_id_text)
        if not tender_id:
            raise MalformedDisclosureError(
                source_label,
                "Could not extract valid tender ID",
                raw_snippet=str(container),
            )

        department = self._extract_required_text(container, ".department", tender_id, "department")
        title = self._extract_required_text(container, ".tender-title", tender_id, "title")
        category_el = container.select_one(".category")
        category = category_el.get_text(" ", strip=True) if category_el else "General"
        date_el = container.select_one(".award-date")
        award_date = date_el.get_text(" ", strip=True) if date_el else ""

        # Parse EMD & estimated value
        emd_el = container.select_one(".emd-value")
        emd_text = emd_el.get_text(" ", strip=True) if emd_el else container.get_text(" ", strip=True)
        emd_amount: Optional[float] = None
        currency = "INR"
        try:
            emd_parsed = self.extractor.extract_emd(emd_text)
            if emd_parsed:
                emd_amount = emd_parsed.amount_inr
                currency = emd_parsed.currency
        except FinancialParseError as exc:
            if strict:
                raise MalformedDisclosureError(tender_id, f"Invalid EMD format: {exc}") from exc

        est_el = container.select_one(".estimated-value")
        estimated_value: Optional[float] = None
        if est_el:
            try:
                est_parsed = self.extractor.parse_currency(
                    est_el.get_text(" ", strip=True), track_stats=False
                )
                estimated_value = est_parsed.amount_inr
                currency = est_parsed.currency
            except FinancialParseError as exc:
                if strict:
                    raise MalformedDisclosureError(tender_id, f"Invalid estimated value: {exc}") from exc

        table = container.select_one("table.bid-table")
        if table is None:
            raise MalformedDisclosureError(tender_id, "Missing bid-table element")

        bids = self._parse_bid_table(table, tender_id=tender_id, strict=strict)
        if not bids:
            raise MalformedDisclosureError(tender_id, "Bid table contains no valid bid rows")

        return TenderNotice(
            tender_id=tender_id,
            department=department,
            category=category,
            title=title,
            estimated_value=estimated_value,
            emd_amount=emd_amount,
            currency=currency,
            source_url=source_label,
            award_date=award_date,
            bids=bids,
        )

    def _parse_bid_table(self, table: Tag, tender_id: str, strict: bool) -> list[BidSubmission]:
        headers = [th.get_text(" ", strip=True).lower() for th in table.select("thead th, tr th")]
        rows = table.select("tbody tr") or table.select("tr")[1:]
        if not rows:
            raise MalformedDisclosureError(tender_id, "Bid table has no data rows")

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

        bids: list[BidSubmission] = []
        for idx, row in enumerate(rows, start=1):
            cells = [td.get_text(" ", strip=True) for td in row.select("td")]
            if len(cells) < 2:
                continue

            raw_bidder = cells[bidder_idx] if bidder_idx < len(cells) else ""
            raw_amount = cells[amount_idx] if amount_idx < len(cells) else ""
            raw_status = cells[status_idx] if status_idx < len(cells) else ""

            bidder_name = self.extractor.clean_bidder_name(raw_bidder)
            if not bidder_name:
                if strict:
                    raise MalformedDisclosureError(tender_id, f"Empty bidder name in row {idx}")
                continue

            try:
                parsed_amt = self.extractor.parse_currency(raw_amount, track_stats=True)
            except FinancialParseError as exc:
                if strict:
                    raise
                self.disclosure_errors.append(f"{tender_id} row {idx}: {exc}")
                continue

            status_lower = raw_status.lower()
            is_winner = any(tok in status_lower for tok in ("winner", "awarded", "l1", "selected"))
            rank = 1 if is_winner else idx

            bids.append(
                BidSubmission(
                    tender_id=tender_id,
                    bidder_name=bidder_name,
                    raw_amount=raw_amount,
                    quoted_amount=parsed_amt.amount,
                    currency=parsed_amt.currency,
                    amount_inr=parsed_amt.amount_inr,
                    is_winner=is_winner,
                    rank=rank,
                )
            )
        return bids

    @staticmethod
    def _extract_required_text(container: Tag, selector: str, tender_id: str, field_name: str) -> str:
        el = container.select_one(selector)
        text = el.get_text(" ", strip=True) if el else ""
        if not text:
            raise MalformedDisclosureError(tender_id, f"Missing required '{field_name}' field")
        return text

    @staticmethod
    def _find_col_index(
        headers: list[str],
        keywords: tuple[str, ...],
        default: int,
        exclude: Optional[set[int]] = None,
    ) -> int:
        excluded = exclude or set()
        for i, h in enumerate(headers):
            if i in excluded:
                continue
            if any(k in h for k in keywords):
                return i
        return default

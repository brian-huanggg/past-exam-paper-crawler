"""Navigation and row parsing for master.get.com.tw/exam/List.aspx."""

from __future__ import annotations

import hashlib
import logging
import re
from dataclasses import dataclass
from typing import Iterator
from urllib.parse import urljoin

from bs4 import BeautifulSoup, Tag

from .aspnet import FormState
from .config import Targets, normalize, roc_to_ad
from .models import PaperRef
from .net import Session

log = logging.getLogger(__name__)

LIST_URL = "https://master.get.com.tw/exam/List.aspx"

# A download link is either a direct file or a handler that streams one.
DOWNLOAD_HREF_RE = re.compile(
    r"(\.pdf(\?|$)|/download|download\.aspx|getfile|showfile|file=|attach)",
    re.IGNORECASE,
)
DOWNLOAD_TEXT_RE = re.compile(r"下載|試題|題目|檔案|PDF", re.IGNORECASE)

YEAR_SELECT_RE = re.compile(r"year|年度|學年", re.IGNORECASE)
SCHOOL_SELECT_RE = re.compile(r"school|大學|學校|校名", re.IGNORECASE)
DEPT_SELECT_RE = re.compile(r"dep|dept|系所|研究所", re.IGNORECASE)
SUBJECT_SELECT_RE = re.compile(r"subject|sub|科目", re.IGNORECASE)
SEARCH_SUBMIT_RE = re.compile(r"search|query|btnQ|送出|查詢|搜尋", re.IGNORECASE)

PAGER_ARG_RE = re.compile(r"Page\$(\d+)|^(\d+)$", re.IGNORECASE)
PAGER_TARGET_RE = re.compile(r"pager|gridview|gv|repeater|dl", re.IGNORECASE)

# ROC academic years are 2-3 digits; Gregorian are 4.  \b is useless here: it
# does not fire between a digit and a CJK character, so guard with lookarounds.
ROC_YEAR_RE = re.compile(r"(?<!\d)(9\d|1[0-2]\d)(?!\d)")
AD_YEAR_RE = re.compile(r"(?<!\d)(?:19|20)\d{2}(?!\d)")
LABELLED_YEAR_RE = re.compile(r"(?<!\d)(\d{2,3})\s*(?:學年度|學年|年度)")
YEAR_HEADER_RE = re.compile(r"年度|學年|年份|year", re.IGNORECASE)


def uid_for(url: str) -> str:
    return hashlib.sha1(url.encode("utf-8")).hexdigest()[:16]


def extract_year(text: str) -> tuple[int | None, int | None]:
    """Return (roc_year, ad_year) parsed from a row or label.

    A year written next to 學年度/年度 wins over a bare number, so a row id or a
    page number cannot be mistaken for the year.
    """
    norm = normalize(text)
    if match := LABELLED_YEAR_RE.search(norm):
        roc = int(match.group(1))
        return roc, roc_to_ad(roc)
    if match := AD_YEAR_RE.search(norm):
        ad = int(match.group(0))
        return ad - 1911, ad
    if match := ROC_YEAR_RE.search(norm):
        roc = int(match.group(0))
        return roc, roc_to_ad(roc)
    return None, None


@dataclass
class ResultPage:
    html: str
    url: str
    state: FormState


class ListingSite:
    """Stateful client for the exam listing page."""

    def __init__(self, session: Session, targets: Targets, list_url: str = LIST_URL) -> None:
        self.session = session
        self.targets = targets
        self.list_url = list_url
        self.state: FormState | None = None

    # -- navigation -------------------------------------------------------

    def open(self) -> FormState:
        response = self.session.get(self.list_url)
        self.state = FormState.parse(response.text, str(response.url))
        return self.state

    def _require_state(self) -> FormState:
        if self.state is None:
            return self.open()
        return self.state

    def postback(
        self,
        target: str,
        argument: str = "",
        overrides: dict[str, str] | None = None,
        submit: str | None = None,
    ) -> ResultPage:
        state = self._require_state()
        payload = state.payload(
            event_target=target,
            event_argument=argument,
            overrides=overrides,
            submit=submit,
        )
        response = self.session.post(
            state.action, data=payload, headers={"Referer": state.url}
        )
        self.state = FormState.parse(response.text, str(response.url))
        return ResultPage(html=response.text, url=str(response.url), state=self.state)

    def select_by_label(self, pattern: re.Pattern[str], label_pattern: re.Pattern[str]) -> bool:
        """Pick the option matching `label_pattern` in the dropdown matching
        `pattern`, firing a postback when the control auto-posts back.

        Returns False (without raising) when the control or option is absent, so
        callers can fall back to client-side filtering.
        """
        state = self._require_state()
        control = state.find_select(pattern)
        if control is None:
            return False
        found = control.find(label_pattern)
        if found is None:
            return False
        value, label = found
        log.debug("select %s = %r (%s)", control.name, label, value)
        state.set_select(control.name, value)
        if control.auto_postback:
            self.postback(control.name, overrides={control.name: value})
        return True

    def submit_search(self) -> ResultPage:
        state = self._require_state()
        if name := state.find_submit(SEARCH_SUBMIT_RE):
            return self.postback("", submit=name)
        for text, target, arg in state.postback_links():
            if SEARCH_SUBMIT_RE.search(text) or SEARCH_SUBMIT_RE.search(target):
                return self.postback(target, arg)
        # Nothing search-like: the page already lists rows.
        response = self.session.get(state.url)
        self.state = FormState.parse(response.text, str(response.url))
        return ResultPage(html=response.text, url=str(response.url), state=self.state)

    # -- pagination -------------------------------------------------------

    def iter_pages(self, first: ResultPage, max_pages: int = 200) -> Iterator[ResultPage]:
        """Yield result pages, following the WebForms pager."""
        page = first
        seen_signatures: set[str] = set()
        for index in range(max_pages):
            signature = hashlib.sha1(page.html.encode("utf-8", "ignore")).hexdigest()
            if signature in seen_signatures:
                log.debug("pager repeated a page, stopping at %d", index + 1)
                return
            seen_signatures.add(signature)
            yield page

            nxt = self._next_pager(page.state, index + 2)
            if nxt is None:
                return
            target, argument = nxt
            log.debug("pager -> %s %s", target, argument)
            page = self.postback(target, argument)

    @staticmethod
    def _next_pager(state: FormState, wanted: int) -> tuple[str, str] | None:
        candidates = state.postback_links()
        # Prefer an explicit "next page" control.
        for text, target, arg in candidates:
            if text in {">", "»", "下一頁", "下頁", "Next"} and PAGER_TARGET_RE.search(target):
                return target, arg
        # Otherwise look for the numbered link for the page we want.
        for text, target, arg in candidates:
            if not PAGER_TARGET_RE.search(target):
                continue
            match = PAGER_ARG_RE.search(arg)
            if match:
                number = match.group(1) or match.group(2)
                if number and int(number) == wanted:
                    return target, arg
            if text.isdigit() and int(text) == wanted:
                return target, arg
        return None

    # -- row parsing ------------------------------------------------------

    def parse_rows(self, page: ResultPage) -> list[PaperRef]:
        soup = BeautifulSoup(page.html, "lxml")
        refs: list[PaperRef] = []
        seen: set[str] = set()

        for table in soup.find_all("table"):
            headers = _table_headers(table)
            for row in table.find_all("tr"):
                for anchor in row.find_all("a"):
                    href = anchor.get("href") or ""
                    text = anchor.get_text(strip=True)
                    if not _is_download(href, text):
                        continue
                    url = urljoin(page.url, href)
                    if url in seen:
                        continue
                    seen.add(url)
                    refs.append(self._build_ref(row, url, headers, page.url))

        # Some skins render rows as <div>/<li> instead of a table.
        if not refs:
            for anchor in soup.find_all("a"):
                href = anchor.get("href") or ""
                text = anchor.get_text(strip=True)
                if not _is_download(href, text):
                    continue
                url = urljoin(page.url, href)
                if url in seen:
                    continue
                seen.add(url)
                container = anchor.find_parent(["li", "div", "tr"]) or anchor
                refs.append(self._build_ref(container, url, {}, page.url))

        return refs

    def _build_ref(
        self, row: Tag, url: str, headers: dict[int, str], listing_url: str
    ) -> PaperRef:
        cells_list = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
        cells = {headers.get(i, f"col{i}"): value for i, value in enumerate(cells_list)}
        row_text = row.get_text(" ", strip=True)

        school = self.targets.match_school(row_text)
        department = school.match_department(row_text) if school else None
        subject = self.targets.match_subject(row_text)

        # A column explicitly headed "年度" is far more reliable than scanning
        # the whole row, which also contains ids, counts and file names.
        roc = ad = None
        for header, value in cells.items():
            if YEAR_HEADER_RE.search(header):
                roc, ad = extract_year(value)
                if ad is not None:
                    break
        if ad is None:
            roc, ad = extract_year(row_text)

        return PaperRef(
            uid=uid_for(url),
            url=url,
            year_roc=roc,
            year_ad=ad,
            school=school.name if school else None,
            department=department.name if department else None,
            subject=subject.name if subject else None,
            row_text=row_text[:500],
            listing_url=listing_url,
            cells={k: v for k, v in cells.items() if v},
        )


def _is_download(href: str, text: str) -> bool:
    if not href or href.startswith("#") or href.lower().startswith("javascript:void"):
        return False
    if DOWNLOAD_HREF_RE.search(href):
        return True
    return bool(DOWNLOAD_TEXT_RE.search(text)) and not href.lower().startswith("javascript:")


def _table_headers(table: Tag) -> dict[int, str]:
    header_row = table.find("tr")
    if header_row is None:
        return {}
    cells = header_row.find_all(["th", "td"])
    if not cells:
        return {}
    labels = [c.get_text(" ", strip=True) for c in cells]
    if not any(labels):
        return {}
    return {i: label or f"col{i}" for i, label in enumerate(labels)}

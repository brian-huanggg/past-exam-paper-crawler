"""Crawl driver: discovery, filtering, downloading and manifest bookkeeping."""

from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterable

from .config import Department, School, Subject, Targets, normalize
from .models import DownloadedPaper, PaperRef
from .net import Session
from .site import (
    DEPT_SELECT_RE,
    SCHOOL_SELECT_RE,
    YEAR_SELECT_RE,
    ListingSite,
    ResultPage,
)

log = logging.getLogger(__name__)

PDF_MAGIC = b"%PDF-"


@dataclass
class CrawlStats:
    pages_visited: int = 0
    rows_seen: int = 0
    rows_matched: int = 0
    downloaded: int = 0
    skipped_existing: int = 0
    failed: int = 0
    reasons: dict[str, int] = field(default_factory=dict)

    def note(self, reason: str) -> None:
        self.reasons[reason] = self.reasons.get(reason, 0) + 1


@dataclass
class MatchedRef:
    ref: PaperRef
    school: School
    department: Department | None
    subject: Subject | None


class Crawler:
    def __init__(
        self,
        session: Session,
        targets: Targets,
        output_dir: Path,
        *,
        list_url: str | None = None,
        max_pages: int = 200,
    ) -> None:
        self.session = session
        self.targets = targets
        self.output = output_dir
        self.pdf_dir = output_dir / "pdf"
        self.meta_dir = output_dir / "meta"
        self.max_pages = max_pages
        self.site = ListingSite(session, targets, list_url) if list_url else ListingSite(
            session, targets
        )
        self.stats = CrawlStats()

    # -- discovery --------------------------------------------------------

    def discover(self) -> dict[str, object]:
        state = self.site.open()
        schema = state.schema()
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        path = self.meta_dir / "form_schema.json"
        path.write_text(json.dumps(schema, ensure_ascii=False, indent=2), encoding="utf-8")
        log.info("wrote %s (%d dropdowns)", path, len(schema.get("selects", {})))
        return schema

    # -- listing ----------------------------------------------------------

    def collect_refs(self, *, use_filters: bool = True) -> list[PaperRef]:
        """Walk the listing and return every download row we can reach.

        Filter dropdowns are used when they can be located, because that keeps
        the number of pages down; when they cannot, we sweep every page and
        filter client-side.  Either way the returned rows are unfiltered — the
        config-based match happens in `select_targets`.
        """
        refs: dict[str, PaperRef] = {}
        self.site.open()

        combos = list(self._filter_combos()) if use_filters else []
        if not combos:
            combos = [({}, "sweep")]

        for overrides, label in combos:
            applied = True
            if overrides:
                self.site.open()  # fresh VIEWSTATE per combination
                for select_re, value_re in overrides.items():
                    if not self.site.select_by_label(select_re, value_re):
                        applied = False
                        break
            if not applied:
                log.info("filter combo %s unavailable, falling back to sweep", label)
                self.site.open()
                overrides = {}

            first = self.site.submit_search()
            for page in self.site.iter_pages(first, max_pages=self.max_pages):
                self.stats.pages_visited += 1
                found = self.site.parse_rows(page)
                self.stats.rows_seen += len(found)
                for ref in found:
                    refs.setdefault(ref.uid, ref)
                log.info(
                    "%s: page %d -> %d rows (%d unique so far)",
                    label,
                    self.stats.pages_visited,
                    len(found),
                    len(refs),
                )
            if not overrides:
                # A sweep already covers everything; no point repeating it.
                break

        return list(refs.values())

    def _filter_combos(self) -> Iterable[tuple[dict[re.Pattern[str], re.Pattern[str]], str]]:
        """Cartesian product of (year, school) filters expressed as label regexes."""
        state = self.site.state
        if state is None or not state.selects:
            return
        has_year = state.find_select(YEAR_SELECT_RE) is not None
        has_school = state.find_select(SCHOOL_SELECT_RE) is not None
        if not (has_year or has_school):
            return

        for school in self.targets.schools:
            for ad in self.targets.years:
                roc = ad - 1911
                overrides: dict[re.Pattern[str], re.Pattern[str]] = {}
                if has_year:
                    overrides[YEAR_SELECT_RE] = re.compile(rf"(^|\D){roc}(\D|$)|{ad}")
                if has_school:
                    overrides[SCHOOL_SELECT_RE] = school.pattern
                yield overrides, f"{school.key}/{ad}"

    # -- matching ---------------------------------------------------------

    def select_targets(self, refs: Iterable[PaperRef]) -> list[MatchedRef]:
        matched: list[MatchedRef] = []
        wanted_years = set(self.targets.years)

        for ref in refs:
            haystack = normalize(f"{ref.row_text} {ref.url}")
            school = self.targets.match_school(haystack)
            if school is None:
                self.stats.note("no-school-match")
                continue
            department = school.match_department(haystack)
            if school.departments and department is None:
                self.stats.note("no-department-match")
                continue
            subject = self.targets.match_subject(haystack)
            if self.targets.subject_required() and subject is None:
                self.stats.note("no-subject-match")
                continue
            if ref.year_ad is None:
                self.stats.note("no-year")
                continue
            if ref.year_ad not in wanted_years:
                self.stats.note("year-out-of-range")
                continue

            ref.school = school.name
            ref.department = department.name if department else ref.department
            ref.subject = subject.name if subject else ref.subject
            matched.append(MatchedRef(ref=ref, school=school, department=department, subject=subject))
            self.stats.rows_matched += 1

        return matched

    # -- downloading ------------------------------------------------------

    def target_path(self, item: MatchedRef) -> Path:
        dept = item.department.key if item.department else "misc"
        subject = item.subject.key if item.subject else "unknown"
        year = item.ref.year_ad or 0
        # "__" separates fields because the keys themselves contain "_"
        # (e.g. dept "ntu_ee" + subject "engineering_math").
        name = f"{dept}__{subject}__{year}__{item.ref.uid}.pdf"
        return self.pdf_dir / item.school.key / str(year) / name

    def download(self, items: list[MatchedRef], *, overwrite: bool = False) -> list[DownloadedPaper]:
        results: list[DownloadedPaper] = []
        for index, item in enumerate(items, start=1):
            dest = self.target_path(item)
            if dest.exists() and not overwrite and dest.stat().st_size > 0:
                self.stats.skipped_existing += 1
                results.append(self._record(item, dest, None))
                continue
            log.info("[%d/%d] %s", index, len(items), dest.name)
            try:
                size, ctype = self.session.stream_to_file(
                    item.ref.url,
                    dest,
                    headers={"Referer": item.ref.listing_url or self.site.list_url},
                )
            except Exception as exc:  # noqa: BLE001 - report and continue
                self.stats.failed += 1
                self.stats.note(f"download-error:{type(exc).__name__}")
                log.warning("failed %s: %s", item.ref.url, exc)
                continue

            if not _looks_like_pdf(dest):
                self.stats.failed += 1
                self.stats.note("not-a-pdf")
                log.warning(
                    "%s did not return a PDF (%s, %d bytes) - removing",
                    item.ref.url,
                    ctype,
                    size,
                )
                dest.unlink(missing_ok=True)
                continue

            self.stats.downloaded += 1
            results.append(self._record(item, dest, ctype))
        return results

    def _record(self, item: MatchedRef, path: Path, ctype: str | None) -> DownloadedPaper:
        return DownloadedPaper(
            ref=item.ref,
            path=str(path.relative_to(self.output)) if path.is_relative_to(self.output) else str(path),
            bytes=path.stat().st_size,
            sha256=sha256_file(path),
            content_type=ctype,
        )

    # -- manifest ---------------------------------------------------------

    def write_manifest(self, papers: list[DownloadedPaper]) -> Path:
        self.meta_dir.mkdir(parents=True, exist_ok=True)
        path = self.meta_dir / "manifest.json"
        payload = {
            "count": len(papers),
            "stats": {
                "pages_visited": self.stats.pages_visited,
                "rows_seen": self.stats.rows_seen,
                "rows_matched": self.stats.rows_matched,
                "downloaded": self.stats.downloaded,
                "skipped_existing": self.stats.skipped_existing,
                "failed": self.stats.failed,
                "reasons": self.stats.reasons,
            },
            "papers": [p.model_dump() for p in papers],
        }
        path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        return path


def _looks_like_pdf(path: Path) -> bool:
    try:
        with path.open("rb") as fh:
            return fh.read(5) == PDF_MAGIC
    except OSError:
        return False


def sha256_file(path: Path, chunk: int = 1 << 20) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as fh:
        while block := fh.read(chunk):
            digest.update(block)
    return digest.hexdigest()

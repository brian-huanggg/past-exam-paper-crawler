from __future__ import annotations

from pathlib import Path

from exam_crawler.config import HttpSettings, load_targets
from exam_crawler.crawler import Crawler
from exam_crawler.net import Session
from exam_crawler.site import extract_year

from .fake_site import FakeSite

CONFIG = Path(__file__).resolve().parents[1] / "config" / "targets.yaml"


def _targets():
    targets = load_targets(CONFIG)
    # No politeness delay against a loopback fixture.
    targets.http = HttpSettings(request_delay=0.0, max_retries=2, timeout=10.0)
    return targets


def test_extract_year_handles_roc_and_ad():
    assert extract_year("114學年度") == (114, 2025)
    assert extract_year("2025 年") == (114, 2025)
    assert extract_year("109") == (109, 2020)
    assert extract_year("no year here") == (None, None)


def test_discover_dumps_form_schema(tmp_path: Path):
    targets = _targets()
    with FakeSite() as site, Session(targets.http) as session:
        crawler = Crawler(session, targets, tmp_path, list_url=site.list_url)
        schema = crawler.discover()

    assert "ddlYear" in schema["selects"]
    assert schema["selects"]["ddlYear"]["auto_postback"] is True
    assert "__VIEWSTATE" in schema["hidden_state"]
    assert "btnQuery" in schema["submits"]
    assert (tmp_path / "meta" / "form_schema.json").exists()


def test_sweep_collects_every_row_across_pages(tmp_path: Path):
    targets = _targets()
    with FakeSite() as site, Session(targets.http) as session:
        crawler = Crawler(session, targets, tmp_path, list_url=site.list_url)
        refs = crawler.collect_refs(use_filters=False)

    # 11 fixture rows spread over two pages.
    assert len(refs) == 11
    assert crawler.stats.pages_visited == 2
    assert all(ref.url.endswith(tuple(f"id={i}" for i in range(1, 12))) for ref in refs)


def test_matching_applies_school_department_subject_and_year(tmp_path: Path):
    targets = _targets()
    with FakeSite() as site, Session(targets.http) as session:
        crawler = Crawler(session, targets, tmp_path, list_url=site.list_url)
        matched = crawler.select_targets(crawler.collect_refs(use_filters=False))

    subjects = sorted(m.ref.subject or "" for m in matched)
    years = sorted({m.ref.year_ad for m in matched})

    # Row 10 is 108 (2019, out of range) and row 11 is a law paper: both dropped.
    assert len(matched) == 9
    assert years == [2020, 2021, 2022, 2023, 2024, 2025]
    assert "民法" not in subjects
    assert crawler.stats.reasons.get("year-out-of-range") == 1
    assert crawler.stats.reasons.get("no-department-match") == 1


def test_download_writes_valid_pdfs_and_manifest(tmp_path: Path):
    targets = _targets()
    with FakeSite() as site, Session(targets.http) as session:
        crawler = Crawler(session, targets, tmp_path, list_url=site.list_url)
        matched = crawler.select_targets(crawler.collect_refs(use_filters=False))
        papers = crawler.download(matched)
        manifest = crawler.write_manifest(papers)

    assert len(papers) == 9
    assert crawler.stats.downloaded == 9
    for paper in papers:
        path = tmp_path / paper.path
        assert path.read_bytes().startswith(b"%PDF-")
        assert path.stat().st_size == paper.bytes
    assert manifest.exists()

    # Filenames encode school / department / subject / year for later grouping.
    names = {Path(p.path).name for p in papers}
    assert any(name.startswith("ntu_ee__engineering_math__2025__") for name in names)
    assert any("/ncku/2023/" in p.path.replace("\\", "/") for p in papers)  # ROC 112


def test_second_run_skips_existing_downloads(tmp_path: Path):
    targets = _targets()
    with FakeSite() as site, Session(targets.http) as session:
        first = Crawler(session, targets, tmp_path, list_url=site.list_url)
        first.download(first.select_targets(first.collect_refs(use_filters=False)))

        second = Crawler(session, targets, tmp_path, list_url=site.list_url)
        papers = second.download(second.select_targets(second.collect_refs(use_filters=False)))

    assert second.stats.downloaded == 0
    assert second.stats.skipped_existing == 9
    assert len(papers) == 9


def test_filter_mode_uses_dropdowns_and_still_finds_papers(tmp_path: Path):
    targets = _targets()
    with FakeSite() as site, Session(targets.http) as session:
        crawler = Crawler(session, targets, tmp_path, list_url=site.list_url)
        matched = crawler.select_targets(crawler.collect_refs(use_filters=True))

    # Filtering per (school, year) visits many more pages than a sweep but must
    # converge on the same set of in-scope papers.
    assert crawler.stats.pages_visited > 2
    assert len(matched) == 9

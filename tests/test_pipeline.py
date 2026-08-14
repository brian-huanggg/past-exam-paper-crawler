"""End-to-end pipeline tests over a generated exam paper.

These need a CJK-capable TrueType font to build the fixture (see
tests/make_fixture.py); without one they skip rather than fail, so the rest of
the suite still runs on a bare machine.
"""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from exam_crawler.models import ExamPaper
from exam_crawler.pipeline import meta_from_manifest, meta_from_path, process_pdf

from .make_fixture import build_exam_pdf, build_scanned_pdf, find_cjk_font

pytestmark = pytest.mark.skipif(
    find_cjk_font() is None,
    reason="no CJK font available; set EXAM_CJK_FONT to build the fixture",
)


@pytest.fixture(scope="module")
def digital_pdf(tmp_path_factory) -> Path:
    font = find_cjk_font()
    assert font is not None
    out = tmp_path_factory.mktemp("papers") / "digital.pdf"
    return build_exam_pdf(out, font)


@pytest.fixture(scope="module")
def scanned_pdf(digital_pdf: Path) -> Path:
    return build_scanned_pdf(digital_pdf, digital_pdf.with_name("scanned.pdf"))


@pytest.fixture(scope="module")
def digital_paper(digital_pdf: Path) -> ExamPaper:
    return process_pdf(digital_pdf)


@pytest.fixture(scope="module")
def scanned_paper(scanned_pdf: Path) -> ExamPaper:
    return process_pdf(scanned_pdf)


# -- text-layer path -------------------------------------------------------


def test_digital_pdf_uses_the_text_layer(digital_paper: ExamPaper):
    assert digital_paper.quality.pages_text_layer == 2
    assert digital_paper.quality.pages_ocred == 0
    assert digital_paper.quality.mean_confidence == 1.0


def test_all_questions_and_subquestions_are_found(digital_paper: ExamPaper):
    ids = [q.id for q in digital_paper.questions]
    assert ids == [
        "1", "1.1", "1.2", "1.3",
        "2", "2.1", "2.2",
        "3", "3.1", "3.2", "3.3",
        "4", "4.1", "4.2", "4.3",
    ]


def test_points_are_read_from_the_top_level_questions(digital_paper: ExamPaper):
    points = {q.id: q.points for q in digital_paper.questions if q.level == 0}
    assert points == {"1": 25.0, "2": 20.0, "3": 30.0, "4": 25.0}


def test_figure_labels_are_kept_out_of_the_question_text(digital_paper: ExamPaper):
    # The labels drawn inside the circuit are recorded as figure content...
    masked = [b.text for page in digital_paper.pages for b in page.blocks if b.kind == "figure"]
    assert set(masked) == {"VDD", "vout", "RD", "vin"}

    # ...and none of them leaks into the page prose as a standalone line.
    # (The same strings do appear inside real sentences, e.g. "電源電壓 VDD =
    # 1.8 V", so only stray label-only lines are a bug.)
    page_one = digital_paper.pages[0]
    lines = {line.strip() for line in page_one.text.splitlines()}
    assert not lines & {"VDD", "vout", "RD", "vin"}


def test_the_circuit_is_detected_once_and_owned_by_its_question(digital_paper: ExamPaper):
    assert digital_paper.quality.figure_count == 1
    with_figure = {q.id for q in digital_paper.questions if q.has_figure}
    assert "1" in with_figure  # 一、 says "考慮下圖"
    assert "3" not in with_figure and "4" not in with_figure


def test_formulas_are_flagged_and_page_furniture_dropped(digital_paper: ExamPaper):
    formulas = [f for q in digital_paper.questions for f in q.formulas]
    assert any("Av" in f for f in formulas)
    assert any("Pdyn" in f for f in formulas)
    assert all("共 2 頁" not in q.text for q in digital_paper.questions)


def test_captions_are_tagged_separately(digital_paper: ExamPaper):
    captions = [
        b.text for page in digital_paper.pages for b in page.blocks if b.kind == "caption"
    ]
    assert captions == ["圖一、共源極放大器"]


# -- OCR path --------------------------------------------------------------


def test_scanned_pdf_falls_back_to_ocr(scanned_paper: ExamPaper):
    assert scanned_paper.quality.pages_ocred == 2
    assert scanned_paper.quality.pages_text_layer == 0
    assert scanned_paper.quality.mean_confidence > 0.8


def test_ocr_recovers_the_question_structure(scanned_paper: ExamPaper):
    ids = [q.id for q in scanned_paper.questions]
    assert ids.count("1") == 1
    assert len(ids) >= 13  # 15 in the original; OCR may drop a marker or two
    assert {"1", "2", "3", "4"} <= set(ids)


def test_ocr_finds_the_circuit_and_masks_its_labels(scanned_paper: ExamPaper):
    assert scanned_paper.quality.figure_count >= 1
    masked = {b.text for page in scanned_paper.pages for b in page.blocks if b.kind == "figure"}
    assert "VDD" in masked


def test_ocr_output_is_traditional_chinese(scanned_paper: ExamPaper):
    pytest.importorskip("opencc")
    text = "\n".join(page.text for page in scanned_paper.pages)
    # Simplified forms PP-OCRv4 emits for these characters must be converted.
    for simplified in ("硕", "组", "别", "极"):
        assert simplified not in text


def test_ocr_accuracy_against_the_text_layer(digital_paper: ExamPaper, scanned_paper: ExamPaper):
    import sys

    sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "scripts"))
    from evaluate_ocr import cer  # noqa: PLC0415

    reference = "\n".join(p.text for p in digital_paper.pages)
    hypothesis = "\n".join(p.text for p in scanned_paper.pages)
    assert cer(reference, hypothesis) < 0.08


# -- rotation robustness ---------------------------------------------------


@pytest.mark.parametrize("rotation", [90, 180, 270])
def test_rotated_scans_are_straightened(digital_pdf: Path, tmp_path: Path, rotation: int):
    rotated = build_scanned_pdf(
        digital_pdf, tmp_path / f"rot{rotation}.pdf", rotate=rotation
    )
    paper = process_pdf(rotated)
    ids = {q.id for q in paper.questions}
    # Without orientation recovery a sideways or flipped page yields almost
    # nothing usable; with it the top-level structure survives.
    assert len(ids) >= 8
    assert "1" in ids


# -- serialisation and metadata -------------------------------------------


def test_paper_serialises_to_json(digital_paper: ExamPaper, tmp_path: Path):
    path = tmp_path / "paper.json"
    path.write_text(
        json.dumps(digital_paper.model_dump(), ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    restored = ExamPaper.model_validate(json.loads(path.read_text(encoding="utf-8")))
    assert restored.quality.question_count == digital_paper.quality.question_count
    assert restored.schema_version == "1.0"


def test_meta_is_recovered_from_the_crawler_layout():
    meta = meta_from_path(Path("output/pdf/ntu/2025/ntu_ee__electronics__2025__abc123.pdf"))
    assert meta.school == "ntu"
    assert meta.year_ad == 2025
    assert meta.year_roc == 114
    assert meta.department == "ntu_ee"
    assert meta.subject == "electronics"


def test_meta_prefers_the_manifest(tmp_path: Path):
    manifest = tmp_path / "manifest.json"
    manifest.write_text(
        json.dumps(
            {
                "papers": [
                    {
                        "path": "pdf/ntu/2025/paper.pdf",
                        "sha256": "deadbeef",
                        "ref": {
                            "school": "國立臺灣大學",
                            "department": "電子工程學研究所",
                            "subject": "電子學",
                            "year_roc": 114,
                            "year_ad": 2025,
                            "url": "https://example.invalid/a.pdf",
                        },
                    }
                ]
            }
        ),
        encoding="utf-8",
    )
    meta = meta_from_manifest(Path("output/pdf/ntu/2025/paper.pdf"), manifest)
    assert meta is not None
    assert meta.school == "國立臺灣大學"
    assert meta.subject == "電子學"
    assert meta.sha256 == "deadbeef"

"""PDF -> structured JSON pipeline."""

from __future__ import annotations

import json
import logging
import re
from pathlib import Path

import numpy as np

from .models import (
    ExamPaper,
    FigureRegion,
    PageResult,
    PaperMeta,
    Quality,
    TextBlock,
)
from .ocr import DEFAULT_DPI, ESCALATION_DPI, LOW_CONFIDENCE, ocr_page_image, repair_text
from .pdfio import (
    dedupe_figures,
    figures_from_raster,
    inside_any,
    open_document,
    read_page,
    render_page,
)
from .segment import (
    formula_score,
    is_caption,
    is_formula,
    merge_line_fragments,
    order_blocks,
    segment_questions,
)

log = logging.getLogger(__name__)

# Below this many characters a "text layer" is just stray metadata, and the
# page really needs OCR.
MIN_TEXT_LAYER_CHARS = 60


def _build_blocks(
    lines: list[tuple[str, tuple[float, float, float, float], float]],
    figures: list[FigureRegion],
    page_width: float,
    *,
    math_repair: bool,
) -> list[TextBlock]:
    """Raw recognised lines -> ordered, merged, classified blocks.

    Order matters: fragments are stitched back into full lines *before*
    anything is classified, because a fragment like "率" is neither prose nor a
    formula on its own.
    """
    raw = [
        TextBlock(text=text.strip(), bbox=bbox, confidence=confidence)
        for text, bbox, confidence in lines
        if text.strip()
    ]
    blocks = merge_line_fragments(order_blocks(raw, page_width))

    classified: list[TextBlock] = []
    for block in blocks:
        if inside_any(block.bbox, figures):
            block.kind = "figure"
            classified.append(block)
            continue
        if math_repair:
            block.text = repair_text(
                block.text, math_context=formula_score(block.text) >= 0.4
            )
        if not block.text:
            continue
        if is_caption(block.text, block.bbox, figures):
            block.kind = "caption"
        else:
            block.kind = "formula" if is_formula(block.text) else "text"
        classified.append(block)
    return classified


def process_pdf(
    path: str | Path,
    *,
    dpi: int = DEFAULT_DPI,
    force_ocr: bool = False,
    meta: PaperMeta | None = None,
    escalate: bool = True,
    repair: bool = True,
) -> ExamPaper:
    """Extract text, figures and questions from one exam PDF."""
    path = Path(path)
    paper = ExamPaper(
        source_pdf=str(path),
        meta=meta or PaperMeta(),
        engine={
            "text_layer": "pypdfium2",
            "ocr": "rapidocr-onnxruntime (PP-OCRv4)",
        },
    )
    page_blocks: list[tuple[int, list[TextBlock]]] = []
    figures_by_page: dict[int, list[FigureRegion]] = {}

    with open_document(path) as doc:
        for index in range(len(doc)):
            page = doc[index]
            assets = read_page(page, index)
            number = index + 1
            use_text_layer = (
                not force_ocr and assets.char_count >= MIN_TEXT_LAYER_CHARS
            )

            if use_text_layer:
                lines = [(line.text, line.bbox, 1.0) for line in assets.lines]
                figures = assets.figures
                blocks = _build_blocks(lines, figures, assets.width, math_repair=False)
                result = PageResult(
                    page=number,
                    width=assets.width,
                    height=assets.height,
                    rotation=assets.rotation,
                    method="text-layer",
                    mean_confidence=1.0,
                )
            else:
                image = render_page(page, dpi)
                ocr = ocr_page_image(image, dpi=dpi, try_rotations=escalate)

                # A weak page is worth one more, more expensive, look.
                if (
                    escalate
                    and ocr.mean_confidence < LOW_CONFIDENCE
                    and dpi < ESCALATION_DPI
                ):
                    log.info(
                        "page %d weak at %d dpi (%.2f) - retrying at %d",
                        number,
                        dpi,
                        ocr.mean_confidence,
                        ESCALATION_DPI,
                    )
                    hi_image = render_page(page, ESCALATION_DPI)
                    hi = ocr_page_image(hi_image, dpi=ESCALATION_DPI, try_rotations=True)
                    if hi.score() > ocr.score():
                        ocr, image = hi, hi_image

                # When a rotation won, the recognised page is the rotated one:
                # a sideways scan becomes upright, so width and height swap.
                if ocr.rotation in (90, 270):
                    page_width, page_height = assets.height, assets.width
                    image = np.rot90(image, k=ocr.rotation // 90)
                else:
                    page_width, page_height = assets.width, assets.height
                    if ocr.rotation == 180:
                        image = np.rot90(image, k=2)

                scale = ocr.dpi / 72.0
                lines = [
                    (
                        line.text,
                        (
                            line.bbox[0] / scale,
                            line.bbox[1] / scale,
                            line.bbox[2] / scale,
                            line.bbox[3] / scale,
                        ),
                        line.confidence,
                    )
                    for line in ocr.lines
                ]
                raster = figures_from_raster(
                    image,
                    dpi=ocr.dpi,
                    text_boxes=[bbox for _, bbox, _ in lines],
                    page_width=page_width,
                    page_height=page_height,
                )
                # Vector figures were found in the unrotated frame; once a
                # rotation wins they no longer describe this page.
                figures = dedupe_figures(
                    (raster if ocr.rotation else assets.figures + raster)
                )
                blocks = _build_blocks(lines, figures, page_width, math_repair=repair)
                result = PageResult(
                    page=number,
                    width=page_width,
                    height=page_height,
                    rotation=ocr.rotation or assets.rotation,
                    method="ocr",
                    dpi=ocr.dpi,
                    mean_confidence=round(ocr.mean_confidence, 4),
                )

            result.blocks = blocks
            result.figures = figures
            result.text = "\n".join(b.text for b in blocks if b.kind != "figure")
            paper.pages.append(result)
            page_blocks.append((number, blocks))
            figures_by_page[number] = figures

    paper.questions = segment_questions(page_blocks, figures_by_page)
    paper.quality = _quality(paper)
    return paper


def _quality(paper: ExamPaper) -> Quality:
    all_blocks = [b for page in paper.pages for b in page.blocks]
    prose = [b for b in all_blocks if b.kind != "figure"]
    confidences = [b.confidence for b in prose] or [1.0]
    mean = sum(confidences) / len(confidences)

    reasons: list[str] = []
    if not paper.questions:
        reasons.append("no-questions-detected")
    if mean < LOW_CONFIDENCE:
        reasons.append("low-mean-confidence")
    if not prose:
        reasons.append("no-text-extracted")

    return Quality(
        mean_confidence=round(mean, 4),
        low_confidence_blocks=sum(1 for c in confidences if c < LOW_CONFIDENCE),
        total_blocks=len(all_blocks),
        pages_ocred=sum(1 for p in paper.pages if p.method == "ocr"),
        pages_text_layer=sum(1 for p in paper.pages if p.method == "text-layer"),
        figure_count=sum(len(p.figures) for p in paper.pages),
        formula_count=sum(1 for b in all_blocks if b.kind == "formula"),
        question_count=len(paper.questions),
        needs_review=bool(reasons) or any(q.needs_review for q in paper.questions),
        review_reasons=reasons,
    )


# --------------------------------------------------------------------------
# Metadata recovery
# --------------------------------------------------------------------------

FILENAME_RE = re.compile(r"^(?P<dept>[^_]+(?:_[^_]+)*?)__(?P<subject>.+?)__(?P<year>\d{4})__")


def meta_from_manifest(pdf: Path, manifest_path: Path) -> PaperMeta | None:
    """Recover crawl metadata for a downloaded PDF, if a manifest exists."""
    if not manifest_path.exists():
        return None
    try:
        data = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    for entry in data.get("papers", []):
        stored = Path(str(entry.get("path", "")))
        if stored.name != pdf.name:
            continue
        ref = entry.get("ref", {})
        return PaperMeta(
            school=ref.get("school"),
            department=ref.get("department"),
            subject=ref.get("subject"),
            year_roc=ref.get("year_roc"),
            year_ad=ref.get("year_ad"),
            source_url=ref.get("url"),
            sha256=entry.get("sha256"),
        )
    return None


def meta_from_path(pdf: Path) -> PaperMeta:
    """Fall back to the layout the crawler writes: <school>/<year>/<name>.pdf."""
    meta = PaperMeta()
    parts = pdf.parts
    if len(parts) >= 2 and parts[-2].isdigit():
        meta.year_ad = int(parts[-2])
        meta.year_roc = meta.year_ad - 1911
    if len(parts) >= 3:
        meta.school = parts[-3]
    if match := FILENAME_RE.match(pdf.name):
        meta.department = match.group("dept")
        meta.subject = match.group("subject")
        if meta.year_ad is None:
            meta.year_ad = int(match.group("year"))
            meta.year_roc = meta.year_ad - 1911
    return meta

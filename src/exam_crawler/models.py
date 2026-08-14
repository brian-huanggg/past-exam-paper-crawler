"""Pydantic schemas shared by the crawler and the OCR pipeline."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION = "1.0"


def _utcnow() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


# --------------------------------------------------------------------------
# Crawl side
# --------------------------------------------------------------------------


class PaperRef(Strict):
    """One downloadable past-paper row discovered on the listing page."""

    uid: str = Field(description="Stable id derived from the download URL")
    url: str
    year_roc: int | None = Field(default=None, description="Republic-of-China year, e.g. 114")
    year_ad: int | None = Field(default=None, description="Gregorian year, e.g. 2025")
    school: str | None = None
    department: str | None = None
    subject: str | None = None
    row_text: str = ""
    listing_url: str | None = None
    cells: dict[str, str] = Field(default_factory=dict)


class DownloadedPaper(Strict):
    ref: PaperRef
    path: str
    bytes: int
    sha256: str
    content_type: str | None = None
    downloaded_at: str = Field(default_factory=_utcnow)


# --------------------------------------------------------------------------
# OCR side
# --------------------------------------------------------------------------

BBox = tuple[float, float, float, float]  # x0, y0, x1, y1 in PDF-page points, y down


class TextBlock(Strict):
    text: str
    bbox: BBox
    confidence: float = 1.0
    column: int = 0
    kind: Literal["text", "formula", "figure", "caption"] = "text"


class FigureRegion(Strict):
    bbox: BBox
    kind: Literal["image", "vector"] = "image"
    area_ratio: float = 0.0


class PageResult(Strict):
    page: int = Field(description="1-based page number")
    width: float
    height: float
    rotation: int = 0
    method: Literal["text-layer", "ocr"] = "ocr"
    dpi: int | None = None
    mean_confidence: float = 1.0
    blocks: list[TextBlock] = Field(default_factory=list)
    figures: list[FigureRegion] = Field(default_factory=list)
    text: str = ""


class Question(Strict):
    id: str = Field(description="Dotted path, e.g. '1.2' for 一、 -> (二)")
    number: str = Field(description="Raw label as printed, e.g. '一、' or '(2)'")
    level: int = 0
    text: str
    points: float | None = None
    page_start: int
    page_end: int
    has_figure: bool = False
    figures: list[FigureRegion] = Field(default_factory=list)
    formulas: list[str] = Field(default_factory=list)
    confidence: float = 1.0
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class PaperMeta(Strict):
    school: str | None = None
    department: str | None = None
    subject: str | None = None
    year_roc: int | None = None
    year_ad: int | None = None
    source_url: str | None = None
    sha256: str | None = None


class Quality(Strict):
    mean_confidence: float = 1.0
    low_confidence_blocks: int = 0
    total_blocks: int = 0
    pages_ocred: int = 0
    pages_text_layer: int = 0
    figure_count: int = 0
    formula_count: int = 0
    question_count: int = 0
    needs_review: bool = False
    review_reasons: list[str] = Field(default_factory=list)


class ExamPaper(Strict):
    schema_version: str = SCHEMA_VERSION
    generated_at: str = Field(default_factory=_utcnow)
    source_pdf: str
    meta: PaperMeta = Field(default_factory=PaperMeta)
    engine: dict[str, str] = Field(default_factory=dict)
    quality: Quality = Field(default_factory=Quality)
    pages: list[PageResult] = Field(default_factory=list)
    questions: list[Question] = Field(default_factory=list)

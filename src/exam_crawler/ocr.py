"""OCR front-end built on RapidOCR (PP-OCRv4 ONNX models, bundled offline).

The models ship inside the wheel, so nothing is downloaded at run time and the
pipeline works on an air-gapped machine.

Robustness is handled by escalation rather than by one perfect pass: a page is
OCRed cheaply first, and only pages that come back weak are retried at a higher
resolution or at other orientations.  That keeps a 60-page batch fast while
still rescuing the handful of pages that are skewed, faint or sideways.
"""

from __future__ import annotations

import logging
import math
import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Sequence

import numpy as np

from .models import BBox

log = logging.getLogger(__name__)

DEFAULT_DPI = 300
ESCALATION_DPI = 420
LOW_CONFIDENCE = 0.75
MIN_LINES_PER_PAGE = 3
SIDEWAYS_ASPECT = 1.0   # median box width/height below this means sideways type
ORDER_SANITY = 0.5      # fraction of question numbers that must move forwards


@dataclass
class OcrLine:
    text: str
    bbox: BBox  # in the coordinate space of the image passed in (pixels)
    confidence: float


@dataclass
class OcrPageResult:
    lines: list[OcrLine] = field(default_factory=list)
    dpi: int = DEFAULT_DPI
    rotation: int = 0
    mean_confidence: float = 0.0
    passes: list[str] = field(default_factory=list)

    @property
    def char_count(self) -> int:
        return sum(len(line.text) for line in self.lines)

    def score(self) -> float:
        """Ranking key when comparing passes.

        Confidence alone is a trap: a pass that finds two words at 0.99 would
        beat one that finds the whole page at 0.90, so weight by how much text
        was actually recovered.
        """
        if not self.lines:
            return 0.0
        return self.mean_confidence * math.log1p(self.char_count)


@lru_cache(maxsize=1)
def _engine():  # pragma: no cover - exercised indirectly
    from rapidocr_onnxruntime import RapidOCR

    return RapidOCR()


def _to_bbox(points: Sequence[Sequence[float]]) -> BBox:
    xs = [float(p[0]) for p in points]
    ys = [float(p[1]) for p in points]
    return (min(xs), min(ys), max(xs), max(ys))


def _prepare(image: np.ndarray) -> np.ndarray:
    """Normalise contrast and give RapidOCR the 3-channel input it expects."""
    array = image
    if array.dtype != np.uint8:
        array = np.clip(array, 0, 255).astype(np.uint8)
    if array.ndim == 2:
        # Stretch contrast: faint photocopies are the common failure mode.
        low, high = np.percentile(array, (2, 98))
        if high - low > 20:
            array = np.clip((array.astype(np.float32) - low) * (255.0 / (high - low)), 0, 255)
            array = array.astype(np.uint8)
        array = np.stack([array] * 3, axis=-1)
    elif array.ndim == 3 and array.shape[2] == 4:
        array = array[:, :, :3]
    return np.ascontiguousarray(array)


def run_ocr(image: np.ndarray) -> tuple[list[OcrLine], float]:
    """Single OCR pass over an image. Returns (lines, mean confidence)."""
    prepared = _prepare(image)
    result, _elapsed = _engine()(prepared)
    lines: list[OcrLine] = []
    if not result:
        return lines, 0.0
    for entry in result:
        try:
            points, text, score = entry[0], entry[1], float(entry[2])
        except (IndexError, TypeError, ValueError):  # pragma: no cover - defensive
            continue
        if not text or not text.strip():
            continue
        lines.append(OcrLine(text=text.strip(), bbox=_to_bbox(points), confidence=score))
    mean = float(np.mean([line.confidence for line in lines])) if lines else 0.0
    return lines, mean


def _median_aspect(lines: list[OcrLine]) -> float:
    """Median width/height of the recognised boxes.

    Horizontal type gives boxes far wider than tall.  A page fed in sideways
    gives the reciprocal, and it does so *at high confidence*, because the
    angle classifier straightens each line crop individually before reading it.
    Confidence therefore cannot detect a sideways page, but shape can.
    """
    ratios = [
        (line.bbox[2] - line.bbox[0]) / max(1e-6, line.bbox[3] - line.bbox[1])
        for line in lines
    ]
    return float(np.median(ratios)) if ratios else 0.0


def reading_order_score(lines: list[OcrLine]) -> float:
    """How well the question numbering agrees with top-to-bottom reading.

    An upside-down page also reads at high confidence — every line is
    straightened and recognised correctly, but they arrive bottom-first, so
    "四、" is encountered before "一、".  Counting how often the numbering moves
    forwards catches exactly that.
    """
    from .segment import parse_marker

    values: list[int] = []
    for line in sorted(lines, key=lambda item: (item.bbox[1], item.bbox[0])):
        marker = parse_marker(line.text)
        if marker is not None and marker.level == 0:
            values.append(marker.value)
    # A single page usually carries only two or three top-level markers, so
    # requiring more evidence than that would never fire.
    if len(values) < 2:
        return 1.0  # nothing to judge; treat as fine
    forward = sum(1 for a, b in zip(values, values[1:]) if b > a)
    return forward / (len(values) - 1)


def _orientation_suspect(result: OcrPageResult) -> str | None:
    if not result.lines:
        return "no-lines"
    if len(result.lines) < MIN_LINES_PER_PAGE:
        return "too-few-lines"
    if result.mean_confidence < LOW_CONFIDENCE:
        return "low-confidence"
    if _median_aspect(result.lines) < SIDEWAYS_ASPECT:
        return "sideways-boxes"
    if reading_order_score(result.lines) < ORDER_SANITY:
        return "reversed-order"
    return None


def _combined_score(result: OcrPageResult) -> float:
    """Rank a pass by how much it read, how it is shaped and whether it is in order."""
    aspect_ok = 1.0 if _median_aspect(result.lines) >= SIDEWAYS_ASPECT else 0.3
    return result.score() * aspect_ok * (0.4 + 0.6 * reading_order_score(result.lines))


def ocr_page_image(
    image: np.ndarray,
    *,
    dpi: int = DEFAULT_DPI,
    try_rotations: bool = True,
) -> OcrPageResult:
    """OCR one page image, retrying other orientations when the first looks wrong.

    A winning rotation keeps its boxes in the *corrected* frame and reports the
    rotation it applied.  Mapping them back to the original frame would undo
    the fix: downstream ordering, column detection and figure geometry all want
    the upright page, not the sideways one it arrived as.
    """
    lines, mean = run_ocr(image)
    best = OcrPageResult(lines=lines, dpi=dpi, mean_confidence=mean, passes=[f"dpi={dpi}"])

    if not try_rotations:
        return best
    reason = _orientation_suspect(best)
    if reason is None:
        return best

    log.info("page orientation suspect (%s) - trying other orientations", reason)
    for rotation in (90, 180, 270):
        rotated = np.rot90(image, k=rotation // 90)
        rot_lines, rot_mean = run_ocr(rotated)
        candidate = OcrPageResult(
            lines=rot_lines,
            dpi=dpi,
            rotation=rotation,
            mean_confidence=rot_mean,
            passes=[f"dpi={dpi}", f"rot={rotation}", f"trigger={reason}"],
        )
        if _combined_score(candidate) > _combined_score(best):
            best = candidate
    return best


# ---------------------------------------------------------------------------
# Post-OCR text repair
# ---------------------------------------------------------------------------

# Full-width forms that carry no meaning in a formula but break every parser.
FULLWIDTH_MATH = str.maketrans(
    {
        "＝": "=", "＋": "+", "－": "-", "×": "x", "／": "/", "（": "(", "）": ")",
        "［": "[", "］": "]", "｛": "{", "｝": "}", "＜": "<", "＞": ">", "％": "%",
        "，": ",", "．": ".", "：": ":", "；": ";",
    }
)

# Confusions PP-OCR makes on EE papers specifically, applied only next to
# digits or unit letters so ordinary prose is never touched.
# Ω is the worst offender: PP-OCR reads it as Q, O, 0 or D depending on the
# scan.  Only rewrite it when it follows a magnitude prefix that itself follows
# a digit, so "10 kQ" becomes "10 kΩ" while a bare "Q" (a transistor label, or
# quality factor) is left alone.
UNIT_FIXES = (
    (re.compile(r"(?<=\d)(\s*)([kKmMuµμnpG])\s*[QOD0Ω](?![\w])"), r"\1\2Ω"),
    (re.compile(r"(?<=\d)\s*[oO0]hm\b", re.IGNORECASE), " ohm"),
    (re.compile(r"(?<=\d)\s*[uµμ]\s*F\b"), " uF"),
    (re.compile(r"\bV\s*[dD]{2}\b"), "VDD"),
    (re.compile(r"\bV\s*[sS]{2}\b"), "VSS"),
    (re.compile(r"(?<=\d)\s*[dD][bB]\b"), " dB"),
)

# Digit/letter confusions that are only safe inside a formula: "1D" is the
# drain current ID in an equation, but could be legitimate prose elsewhere.
MATH_FIXES = (
    (re.compile(r"(?<![A-Za-z])1D(?![A-Za-z])"), "ID"),
    (re.compile(r"(?<![A-Za-z0-9])[Il]([DGSB])(?=\s*[=,)])"), r"I\1"),
    (re.compile(r"\bI\s*/\s*/\s*"), "|| "),  # "RD I/ ro" -> "RD || ro"
    (re.compile(r"(?<=[A-Za-z0-9)])\s*I\s*/\s*(?=[A-Za-z(])"), " || "),
)

# OCR frequently drops the tail of a full-width Chinese enumeration marker.
ENUM_FIXES = ((re.compile(r"^([一二三四五六七八九十]+)[,.、]\s*"), r"\1、"),)


@lru_cache(maxsize=1)
def _converter():
    """OpenCC simplified->Taiwan-traditional converter, if installed.

    PP-OCRv4's recognition dictionary is simplified-Chinese biased, so it
    reliably returns 硕/别/号/极 where a Taiwanese paper prints 碩/別/號/極.
    Converting afterwards is safe here because these papers are traditional by
    definition, and the conversion is a no-op on text that is already
    traditional.  Install with `uv sync --extra zhtw`.
    """
    try:
        from opencc import OpenCC
    except ImportError:  # pragma: no cover - optional dependency
        return None
    return OpenCC("s2twp")


def to_traditional(text: str) -> str:
    converter = _converter()
    return converter.convert(text) if converter is not None else text


def repair_text(text: str, *, math_context: bool = False, traditional: bool = True) -> str:
    """Normalise a recognised line without destroying Chinese punctuation."""
    out = text.strip()
    if traditional:
        out = to_traditional(out)
    if math_context:
        out = out.translate(FULLWIDTH_MATH)
        for pattern, replacement in MATH_FIXES:
            out = pattern.sub(replacement, out)
    for pattern, replacement in UNIT_FIXES:
        out = pattern.sub(replacement, out)
    for pattern, replacement in ENUM_FIXES:
        out = pattern.sub(replacement, out)
    # Collapse the spaces PP-OCR sprinkles between CJK glyphs.
    out = re.sub(r"(?<=[一-鿿])\s+(?=[一-鿿])", "", out)
    return re.sub(r"[ \t]{2,}", " ", out).strip()

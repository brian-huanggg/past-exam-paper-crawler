"""PDF access: text layer, figure regions and page rasterisation.

Every bounding box leaving this module uses the same convention: PDF points
with a **top-left origin** (y grows downward), matching how the OCR boxes are
reported after scaling.  pdfium natively uses a bottom-left origin, so the
conversion happens here, once.
"""

from __future__ import annotations

import contextlib
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Iterator

import numpy as np
import pypdfium2 as pdfium
import pypdfium2.raw as pdfium_c

from .models import BBox, FigureRegion

log = logging.getLogger(__name__)

# A cluster of vector paths is only called a figure when it is big enough and
# solid enough to be a diagram rather than a rule, underline or table border.
FIGURE_MIN_AREA_RATIO = 0.01
FIGURE_MIN_PATHS = 3
FIGURE_MIN_SIDE = 40.0  # points
FIGURE_CLUSTER_GAP = 12.0  # points; paths closer than this join one figure
FULL_PAGE_IMAGE_RATIO = 0.7  # an image this big *is* the scanned page


@dataclass
class TextLine:
    text: str
    bbox: BBox


@dataclass
class PageAssets:
    index: int  # 0-based
    width: float
    height: float
    rotation: int
    lines: list[TextLine] = field(default_factory=list)
    figures: list[FigureRegion] = field(default_factory=list)
    char_count: int = 0

    @property
    def has_text_layer(self) -> bool:
        return self.char_count > 0


@contextlib.contextmanager
def open_document(path: str | Path) -> Iterator[pdfium.PdfDocument]:
    doc = pdfium.PdfDocument(str(path))
    try:
        yield doc
    finally:
        doc.close()


def _flip(bbox: tuple[float, float, float, float], height: float) -> BBox:
    """pdfium (left, bottom, right, top), y-up -> (x0, y0, x1, y1), y-down."""
    left, bottom, right, top = bbox
    return (
        float(min(left, right)),
        float(height - max(bottom, top)),
        float(max(left, right)),
        float(height - min(bottom, top)),
    )


def read_page(page: pdfium.PdfPage, index: int) -> PageAssets:
    width, height = page.get_size()
    assets = PageAssets(
        index=index,
        width=float(width),
        height=float(height),
        rotation=int(page.get_rotation()),
    )

    textpage = page.get_textpage()
    try:
        assets.char_count = textpage.count_chars()
        for i in range(textpage.count_rects()):
            rect = textpage.get_rect(i)
            text = textpage.get_text_bounded(*rect)
            if not text or not text.strip():
                continue
            assets.lines.append(TextLine(text=text.strip(), bbox=_flip(rect, height)))
    finally:
        textpage.close()

    assets.figures = detect_figures(page, width=float(width), height=float(height))
    return assets


def detect_figures(page: pdfium.PdfPage, *, width: float, height: float) -> list[FigureRegion]:
    """Find diagram/photo regions so their contents never pollute the prose.

    Images are figures on their own.  Vector art is not: a single stroked path
    is usually a rule or a table border, so paths are clustered by proximity and
    a cluster only counts once it is large and busy enough to be a diagram.
    """
    page_area = max(width * height, 1.0)
    images: list[BBox] = []
    paths: list[BBox] = []

    for obj in page.get_objects():
        try:
            bounds = obj.get_bounds()
        except Exception:  # noqa: BLE001 - malformed objects are common in scans
            continue
        box = _flip(bounds, height)
        if obj.type == pdfium_c.FPDF_PAGEOBJ_IMAGE:
            images.append(box)
        elif obj.type == pdfium_c.FPDF_PAGEOBJ_PATH:
            paths.append(box)

    figures: list[FigureRegion] = []
    for box in _merge_boxes(images, gap=2.0):
        area_ratio = _area(box) / page_area
        if area_ratio <= 0.0005:  # bullet glyphs, hairline spacers
            continue
        if area_ratio >= FULL_PAGE_IMAGE_RATIO:
            # A scanned page is one page-sized image: that is the paper itself,
            # not a figure on it.  Real figures are found from the raster later.
            continue
        figures.append(FigureRegion(bbox=box, kind="image", area_ratio=area_ratio))

    for box, count in _cluster_paths(paths):
        area_ratio = _area(box) / page_area
        wide = box[2] - box[0]
        tall = box[3] - box[1]
        if count < FIGURE_MIN_PATHS:
            continue
        if area_ratio < FIGURE_MIN_AREA_RATIO:
            continue
        if min(wide, tall) < FIGURE_MIN_SIDE:
            continue
        figures.append(FigureRegion(bbox=box, kind="vector", area_ratio=area_ratio))

    return figures


def _area(box: BBox) -> float:
    return max(0.0, box[2] - box[0]) * max(0.0, box[3] - box[1])


def _overlaps(a: BBox, b: BBox, gap: float) -> bool:
    return not (
        a[2] + gap < b[0] or b[2] + gap < a[0] or a[3] + gap < b[1] or b[3] + gap < a[1]
    )


def _union(a: BBox, b: BBox) -> BBox:
    return (min(a[0], b[0]), min(a[1], b[1]), max(a[2], b[2]), max(a[3], b[3]))


def _merge_boxes(boxes: list[BBox], *, gap: float) -> list[BBox]:
    return [box for box, _ in _cluster(boxes, gap=gap)]


def _cluster_paths(boxes: list[BBox]) -> list[tuple[BBox, int]]:
    return _cluster(boxes, gap=FIGURE_CLUSTER_GAP)


def _cluster(boxes: list[BBox], *, gap: float) -> list[tuple[BBox, int]]:
    """Greedy agglomeration of overlapping/nearby boxes."""
    clusters: list[tuple[BBox, int]] = []
    for box in boxes:
        merged_box, merged_count = box, 1
        rest: list[tuple[BBox, int]] = []
        for other, count in clusters:
            if _overlaps(merged_box, other, gap):
                merged_box = _union(merged_box, other)
                merged_count += count
            else:
                rest.append((other, count))
        rest.append((merged_box, merged_count))
        clusters = rest

    # One pass is not always enough: merging can bring two clusters into contact.
    changed = True
    while changed:
        changed = False
        output: list[tuple[BBox, int]] = []
        for box, count in clusters:
            for i, (other, other_count) in enumerate(output):
                if _overlaps(box, other, gap):
                    output[i] = (_union(box, other), count + other_count)
                    changed = True
                    break
            else:
                output.append((box, count))
        clusters = output
    return clusters


def render_page(page: pdfium.PdfPage, dpi: int, *, grayscale: bool = True) -> np.ndarray:
    """Rasterise a page to a numpy array at the requested DPI."""
    scale = dpi / 72.0
    bitmap = page.render(scale=scale, grayscale=grayscale)
    array = bitmap.to_numpy()
    if array.ndim == 3 and array.shape[2] == 1:
        array = array[:, :, 0]
    return array


def figures_from_raster(
    image: np.ndarray,
    *,
    dpi: int,
    text_boxes: list[BBox],
    page_width: float,
    page_height: float,
    cell_points: float = 8.0,
) -> list[FigureRegion]:
    """Find diagrams on a *scanned* page, where there are no path objects.

    Ink that no OCR box claims is either a diagram or noise.  The page is
    reduced to a coarse grid of ink/no-ink cells, cells covered by recognised
    text are cleared, and what survives is grouped into connected regions.
    Working on a grid rather than raw pixels keeps this fast and stops
    speckle from fragmenting a figure.
    """
    if image.ndim == 3:
        image = image.mean(axis=2)
    scale = dpi / 72.0
    cell_px = max(2, int(round(cell_points * scale)))
    rows = image.shape[0] // cell_px
    cols = image.shape[1] // cell_px
    if rows < 4 or cols < 4:
        return []

    cropped = image[: rows * cell_px, : cols * cell_px]
    blocks = cropped.reshape(rows, cell_px, cols, cell_px)
    ink = (blocks < 160).mean(axis=(1, 3)) > 0.03

    for box in text_boxes:
        c0 = max(0, int(box[0] * scale) // cell_px - 1)
        r0 = max(0, int(box[1] * scale) // cell_px - 1)
        c1 = min(cols, int(box[2] * scale) // cell_px + 2)
        r1 = min(rows, int(box[3] * scale) // cell_px + 2)
        ink[r0:r1, c0:c1] = False

    regions: list[FigureRegion] = []
    page_area = max(page_width * page_height, 1.0)
    seen = np.zeros_like(ink, dtype=bool)
    for r in range(rows):
        for c in range(cols):
            if not ink[r, c] or seen[r, c]:
                continue
            stack = [(r, c)]
            seen[r, c] = True
            cells = []
            while stack:
                cr, cc = stack.pop()
                cells.append((cr, cc))
                for dr in (-1, 0, 1):
                    for dc in (-1, 0, 1):
                        nr, nc = cr + dr, cc + dc
                        if 0 <= nr < rows and 0 <= nc < cols and ink[nr, nc] and not seen[nr, nc]:
                            seen[nr, nc] = True
                            stack.append((nr, nc))
            ys = [cell[0] for cell in cells]
            xs = [cell[1] for cell in cells]
            box = (
                min(xs) * cell_px / scale,
                min(ys) * cell_px / scale,
                (max(xs) + 1) * cell_px / scale,
                (max(ys) + 1) * cell_px / scale,
            )
            area_ratio = _area(box) / page_area
            if area_ratio < FIGURE_MIN_AREA_RATIO:
                continue
            if min(box[2] - box[0], box[3] - box[1]) < FIGURE_MIN_SIDE:
                continue
            regions.append(FigureRegion(bbox=box, kind="vector", area_ratio=area_ratio))
    return dedupe_figures(regions)


def dedupe_figures(regions: list[FigureRegion], *, coverage: float = 0.8) -> list[FigureRegion]:
    """Drop regions that are mostly inside a larger one.

    A boxed diagram is found twice: once as its border and once as the artwork
    inside it.  Reporting both would double-count figures and mask the same
    text twice.
    """
    ordered = sorted(regions, key=lambda r: _area(r.bbox), reverse=True)
    kept: list[FigureRegion] = []
    for region in ordered:
        area = _area(region.bbox)
        if area <= 0:
            continue
        contained = False
        for other in kept:
            box, r = region.bbox, other.bbox
            inter = (
                max(0.0, min(box[2], r[2]) - max(box[0], r[0]))
                * max(0.0, min(box[3], r[3]) - max(box[1], r[1]))
            )
            if inter / area >= coverage:
                contained = True
                break
        if not contained:
            kept.append(region)
    return sorted(kept, key=lambda r: (r.bbox[1], r.bbox[0]))


def inside_any(box: BBox, regions: list[FigureRegion], *, coverage: float = 0.6) -> bool:
    """True when `box` sits mostly within one of `regions`."""
    box_area = _area(box)
    if box_area <= 0:
        return False
    for region in regions:
        r = region.bbox
        inter = (
            max(0.0, min(box[2], r[2]) - max(box[0], r[0]))
            * max(0.0, min(box[3], r[3]) - max(box[1], r[1]))
        )
        if inter / box_area >= coverage:
            return True
    return False

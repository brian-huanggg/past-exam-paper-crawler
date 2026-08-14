"""Turn recognised lines into ordered blocks and then into questions."""

from __future__ import annotations

import re
from dataclasses import dataclass

from .models import BBox, FigureRegion, Question, TextBlock

# --------------------------------------------------------------------------
# Formula detection
# --------------------------------------------------------------------------

MATH_SYMBOLS = set("=+-±×÷*/^_<>≤≥≠≈∈∑∏∫√∞∂∇|()[]{}")
GREEK = set("αβγδεζηθικλμνξοπρστυφχψωΩΔΦΓΛΠΣΘΞΨ")
CJK_RE = re.compile(r"[㐀-䶿一-鿿]")
# Variable-with-subscript patterns that are near-conclusive evidence of maths.
VAR_SUB_RE = re.compile(r"\b[A-Za-z]{1,3}\s*_?\s*(?:[a-z0-9]{1,3})\b\s*=")
UNIT_RE = re.compile(r"\d+\s*(?:[kKmMuµnpG]?(?:Ω|F|H|V|A|W|Hz|dB|s)\b)")


def formula_score(text: str) -> float:
    """0..1 confidence that a line is a formula rather than prose."""
    stripped = text.strip()
    if not stripped:
        return 0.0

    letters = [c for c in stripped if not c.isspace()]
    if not letters:
        return 0.0

    cjk = len(CJK_RE.findall(stripped))
    symbols = sum(1 for c in letters if c in MATH_SYMBOLS)
    greek = sum(1 for c in letters if c in GREEK)
    digits = sum(1 for c in letters if c.isdigit())

    cjk_ratio = cjk / len(letters)
    symbol_ratio = (symbols + greek) / len(letters)
    digit_ratio = digits / len(letters)

    score = 0.0
    if "=" in stripped:
        score += 0.45
    score += min(0.35, symbol_ratio * 1.6)
    score += min(0.15, digit_ratio * 0.5)
    if greek:
        score += 0.1
    if VAR_SUB_RE.search(stripped):
        score += 0.15
    # Chinese prose is the strongest counter-evidence; a formula embedded in a
    # sentence is a sentence, not a display equation.
    score -= cjk_ratio * 1.2
    if UNIT_RE.search(stripped) and cjk_ratio > 0.2:
        score -= 0.1
    return max(0.0, min(1.0, score))


def is_formula(text: str, threshold: float = 0.55) -> bool:
    return formula_score(text) >= threshold


# --------------------------------------------------------------------------
# Reading order
# --------------------------------------------------------------------------


def detect_columns(boxes: list[BBox], page_width: float) -> list[float]:
    """Return x cut positions splitting the page into columns.

    Exam papers are overwhelmingly single-column, so a split is only accepted
    when a genuinely empty vertical gutter exists near the middle of the page
    and both sides carry a real share of the lines.
    """
    if len(boxes) < 8:
        return []
    centre = page_width / 2
    band = page_width * 0.08
    crossing = sum(1 for b in boxes if b[0] < centre + band and b[2] > centre - band)
    if crossing > max(1, len(boxes) * 0.05):
        return []
    left = sum(1 for b in boxes if b[2] <= centre)
    right = sum(1 for b in boxes if b[0] >= centre)
    if min(left, right) < len(boxes) * 0.25:
        return []
    return [centre]


def order_blocks(blocks: list[TextBlock], page_width: float) -> list[TextBlock]:
    """Sort blocks into human reading order, column by column."""
    if not blocks:
        return []
    cuts = detect_columns([b.bbox for b in blocks], page_width)
    for block in blocks:
        block.column = sum(1 for cut in cuts if block.bbox[0] >= cut)
    # Round y so that two halves of one visual line do not swap places.
    return sorted(blocks, key=lambda b: (b.column, round(b.bbox[1] / 4.0), b.bbox[0]))


def _join(left: str, right: str) -> str:
    if not left:
        return right
    if not right:
        return left
    if CJK_RE.search(left[-1]) or CJK_RE.search(right[0]):
        return left + right
    if left.endswith(" ") or right.startswith(" "):
        return left + right
    return f"{left} {right}"


def merge_line_fragments(blocks: list[TextBlock]) -> list[TextBlock]:
    """Stitch pieces of one printed line back together.

    A PDF text layer splits a line at every font change, so a sentence that
    switches between Chinese and italic maths comes back as five fragments.
    Left unmerged they become five "lines", and a question body turns into
    confetti.  Blocks are merged when they overlap vertically and sit close
    enough horizontally to be the same line of type.
    """
    if not blocks:
        return []

    merged: list[TextBlock] = []
    for block in blocks:  # assumed already in reading order
        if not merged:
            merged.append(block)
            continue
        prev = merged[-1]
        prev_height = prev.bbox[3] - prev.bbox[1]
        height = block.bbox[3] - block.bbox[1]
        overlap = min(prev.bbox[3], block.bbox[3]) - max(prev.bbox[1], block.bbox[1])
        gap = block.bbox[0] - prev.bbox[2]
        same_line = (
            prev.column == block.column
            and overlap > 0.5 * min(prev_height, height)
            and -2.0 <= gap <= max(prev_height, height) * 1.5
        )
        if not same_line:
            merged.append(block)
            continue
        prev.text = _join(prev.text, block.text)
        prev.bbox = (
            min(prev.bbox[0], block.bbox[0]),
            min(prev.bbox[1], block.bbox[1]),
            max(prev.bbox[2], block.bbox[2]),
            max(prev.bbox[3], block.bbox[3]),
        )
        prev.confidence = min(prev.confidence, block.confidence)
    return merged


# Running headers and footers: page numbers, "共 N 頁", exam-room notices.
FURNITURE_RE = re.compile(
    # "第 1 頁，共 2 頁" and the forms OCR leaves behind when it drops a 頁.
    r"^(?:第?\s*\d+\s*[頁页]?\s*[，,、]\s*共\s*\d+\s*[頁页]?"
    r"|第?\s*\d+\s*[頁页]"
    r"|共\s*\d+\s*[頁页]"
    r"|[-–—]\s*\d+\s*[-–—]"
    r"|page\s*\d+"
    r"|\d+\s*/\s*\d+)"
    r"(?:\s*[，,、]?\s*(?:共\s*\d+\s*[頁页]|第?\s*\d+\s*[頁页]))?\s*$",
    re.IGNORECASE,
)


# 圓/圈 are what PP-OCR commonly returns for 圖; the positional check below
# keeps the looser pattern from matching ordinary prose.
CAPTION_RE = re.compile(
    r"^\s*(?:圖|图|圓|圈|Fig(?:ure)?\.?|表|Table)\s*[一二三四五六七八九十\d]",
    re.IGNORECASE,
)
CAPTION_GAP = 36.0  # points below a figure


def is_caption(text: str, bbox: BBox, figures: list[FigureRegion]) -> bool:
    """A figure caption: "圖一、共源極放大器" printed just under a diagram."""
    if not CAPTION_RE.match(text.strip()):
        return False
    for figure in figures:
        below = 0 <= bbox[1] - figure.bbox[3] <= CAPTION_GAP
        overlaps_x = bbox[0] < figure.bbox[2] and bbox[2] > figure.bbox[0]
        if below and overlaps_x:
            return True
    return False


def is_page_furniture(text: str) -> bool:
    """True for page numbers and similar running text carrying no question."""
    stripped = text.strip()
    if not stripped or len(stripped) > 30:
        return False
    return bool(FURNITURE_RE.match(stripped))


# --------------------------------------------------------------------------
# Question segmentation
# --------------------------------------------------------------------------

CJK_NUMERALS = "一二三四五六七八九十"
CJK_VALUES = {c: i + 1 for i, c in enumerate(CJK_NUMERALS[:9])}

LEVEL_PATTERNS: tuple[tuple[int, re.Pattern[str]], ...] = (
    # 一、  二.  三 、
    (0, re.compile(rf"^\s*([{CJK_NUMERALS}]{{1,3}})\s*[、,.．]\s*")),
    # (一) (二)
    (1, re.compile(rf"^\s*[（(]\s*([{CJK_NUMERALS}]{{1,3}})\s*[）)]\s*")),
    # (1) (2)
    (1, re.compile(r"^\s*[（(]\s*(\d{1,2})\s*[）)]\s*")),
    # 1. 2.  — only with a following space, so "1.5 V" is not a question
    (0, re.compile(r"^\s*(\d{1,2})\s*[.、．]\s+")),
    # (a) (b)
    (2, re.compile(r"^\s*[（(]\s*([a-hA-H])\s*[）)]\s*")),
)

POINTS_RE = re.compile(r"[（(]?\s*(\d{1,3}(?:\.\d)?)\s*分")


def _numeral_value(token: str) -> int | None:
    if token.isdigit():
        return int(token)
    if token.isalpha() and len(token) == 1 and token.lower() in "abcdefgh":
        return ord(token.lower()) - ord("a") + 1
    # Chinese numerals up to 三十九, which is well past any real paper.
    if all(c in CJK_NUMERALS for c in token):
        if token == "十":
            return 10
        if len(token) == 1:
            return CJK_VALUES.get(token)
        if token.startswith("十"):
            return 10 + (CJK_VALUES.get(token[1], 0))
        if "十" in token:
            tens, _, ones = token.partition("十")
            return CJK_VALUES.get(tens, 0) * 10 + (CJK_VALUES.get(ones, 0) if ones else 0)
    return None


@dataclass
class Marker:
    level: int
    value: int
    label: str
    rest: str


def parse_marker(text: str) -> Marker | None:
    for level, pattern in LEVEL_PATTERNS:
        match = pattern.match(text)
        if not match:
            continue
        value = _numeral_value(match.group(1))
        if value is None:
            continue
        return Marker(
            level=level,
            value=value,
            label=match.group(0).strip(),
            rest=text[match.end():].strip(),
        )
    return None


@dataclass
class _Open:
    marker: Marker
    lines: list[str]
    page_start: int
    page_end: int
    confidences: list[float]
    formulas: list[str]
    counter: int
    # (page, y_top) of the first block, used to attach figures positionally.
    anchor: tuple[int, float]
    last_anchor: tuple[int, float]
    inferred: bool = False


def _attach_figures(
    questions: list[tuple[list[int], _Open]],
    figures_by_page: dict[int, list[FigureRegion]],
) -> list[tuple[tuple[int, ...], FigureRegion]]:
    """Work out which question each figure belongs to.

    Assigning every figure on a page to every question on that page would mark
    a whole page of unrelated questions as having a diagram.  Exam papers print
    a figure below the question that introduces it, so the owner is the last
    question to start above it.  The caller also credits that question's
    ancestors, because a diagram under 一、(3) is really 一、's diagram — its
    sub-parts all refer to the same circuit.
    """
    owners: list[tuple[tuple[int, ...], FigureRegion]] = []
    for page, figures in figures_by_page.items():
        for figure in figures:
            position = (page, figure.bbox[1])
            best_path: tuple[int, ...] | None = None
            best_anchor: tuple[int, float] | None = None
            for path, question in questions:
                if question.anchor > position:
                    continue
                if best_anchor is None or question.anchor > best_anchor:
                    best_anchor, best_path = question.anchor, tuple(path)
            if best_path is not None:
                owners.append((best_path, figure))
    return owners


def segment_questions(
    page_blocks: list[tuple[int, list[TextBlock]]],
    figures_by_page: dict[int, list[FigureRegion]] | None = None,
) -> list[Question]:
    """Group ordered blocks into a question tree.

    A marker only opens a new question when its number continues the sequence
    at that level (or restarts at 1).  Without that check, a wrapped line such
    as "(1 + A x beta)" or a coordinate "(2)" inside a formula would split the
    paper into nonsense.
    """
    figures_by_page = figures_by_page or {}
    stack: list[_Open] = []
    finished: list[tuple[list[int], _Open]] = []
    next_expected: dict[int, int] = {}

    def close_to(level: int) -> None:
        while stack and stack[-1].marker.level >= level:
            done = stack.pop()
            finished.append(([s.marker.value for s in stack] + [done.marker.value], done))

    for page, blocks in page_blocks:
        for block in blocks:
            if block.kind == "figure":
                continue
            text = block.text.strip()
            if not text or is_page_furniture(text):
                continue

            # Markers are parsed even on formula-looking lines: "(2) 若 ID = 0.5
            # mA、RD = 10 kΩ" scores as maths but is still the start of a
            # sub-question.  The continuity check below is what keeps a stray
            # "(1 + A x beta)" from being mistaken for a marker.
            marker = parse_marker(text)
            accept = False
            if marker is not None:
                expected = next_expected.get(marker.level)
                accept = marker.value == 1 or (expected is not None and marker.value == expected)

            if accept and marker is not None:
                # A sub-numbering that restarts at 1 while a sequence at the
                # same level is already running under this parent means the
                # parent's own marker was never recognised — a dropped line, or
                # one swallowed by a figure.  Rather than emit a second "1.1",
                # infer the missing parent so ids stay unique and the gap is
                # visible in review_reasons.
                inferred: Marker | None = None
                if (
                    marker.value == 1
                    and marker.level > 0
                    and next_expected.get(marker.level) is not None
                ):
                    parent_level = marker.level - 1
                    inferred = Marker(
                        level=parent_level,
                        value=next_expected.get(parent_level, 1),
                        label="",
                        rest="",
                    )
                    close_to(parent_level)
                    next_expected[parent_level] = inferred.value + 1
                    for deeper in [lvl for lvl in next_expected if lvl > parent_level]:
                        next_expected.pop(deeper, None)
                    parent_anchor = (page, block.bbox[1])
                    stack.append(
                        _Open(
                            marker=inferred,
                            lines=[],
                            page_start=page,
                            page_end=page,
                            confidences=[block.confidence],
                            formulas=[],
                            counter=inferred.value,
                            anchor=parent_anchor,
                            last_anchor=parent_anchor,
                            inferred=True,
                        )
                    )

                close_to(marker.level)
                next_expected[marker.level] = marker.value + 1
                for deeper in [lvl for lvl in next_expected if lvl > marker.level]:
                    next_expected.pop(deeper, None)
                anchor = (page, block.bbox[1])
                stack.append(
                    _Open(
                        marker=marker,
                        lines=[marker.rest] if marker.rest else [],
                        page_start=page,
                        page_end=page,
                        confidences=[block.confidence],
                        formulas=[marker.rest]
                        if marker.rest and is_formula(marker.rest)
                        else [],
                        counter=marker.value,
                        anchor=anchor,
                        last_anchor=anchor,
                    )
                )
                continue

            if not stack:
                continue  # preamble: header, exam-room instructions, page numbers
            current = stack[-1]
            current.lines.append(text)
            current.page_end = page
            current.confidences.append(block.confidence)
            current.last_anchor = (page, block.bbox[1])
            if block.kind == "formula":
                current.formulas.append(text)

    close_to(0)

    owners = _attach_figures(finished, figures_by_page)

    questions: list[Question] = []
    for path, open_q in sorted(finished, key=lambda item: (item[1].anchor, item[0])):
        body = "\n".join(line for line in open_q.lines if line).strip()
        confidence = (
            sum(open_q.confidences) / len(open_q.confidences) if open_q.confidences else 1.0
        )
        key = tuple(path)
        figures = [fig for owner, fig in owners if owner[: len(key)] == key]
        points = None
        if match := POINTS_RE.search(open_q.marker.rest or body[:80]):
            points = float(match.group(1))

        reasons: list[str] = []
        if open_q.inferred:
            reasons.append("inferred-marker")
        if confidence < 0.75:
            reasons.append("low-ocr-confidence")
        if not open_q.inferred:
            if not body:
                reasons.append("empty-body")
            elif len(body) < 8:
                reasons.append("suspiciously-short")

        questions.append(
            Question(
                id=".".join(str(p) for p in path),
                number=open_q.marker.label,
                level=open_q.marker.level,
                text=body,
                points=points,
                page_start=open_q.page_start,
                page_end=open_q.page_end,
                has_figure=bool(figures),
                figures=figures,
                formulas=open_q.formulas,
                confidence=round(confidence, 4),
                needs_review=bool(reasons),
                review_reasons=reasons,
            )
        )
    return questions

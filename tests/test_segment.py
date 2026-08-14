"""Unit tests for text repair and question segmentation (no OCR needed)."""

from __future__ import annotations

import pytest

from exam_crawler.models import FigureRegion, TextBlock
from exam_crawler.ocr import OcrLine, reading_order_score, repair_text
from exam_crawler.segment import (
    formula_score,
    is_caption,
    is_formula,
    is_page_furniture,
    merge_line_fragments,
    parse_marker,
    segment_questions,
)


def block(text: str, y: float, x: float = 60.0, width: float = 300.0, kind: str = "text"):
    return TextBlock(text=text, bbox=(x, y, x + width, y + 12), kind=kind)


# -- markers ---------------------------------------------------------------


@pytest.mark.parametrize(
    ("text", "level", "value"),
    [
        ("一、(25 分) 考慮下圖", 0, 1),
        ("十、最後一題", 0, 10),
        ("十二、附加題", 0, 12),
        ("(3) 說明通道長度調變", 1, 3),
        ("（二）推導表示式", 1, 2),
        ("(b) 求增益", 2, 2),
        ("2. 下列敘述何者正確", 0, 2),
    ],
)
def test_parse_marker_recognises_taiwanese_numbering(text, level, value):
    marker = parse_marker(text)
    assert marker is not None
    assert (marker.level, marker.value) == (level, value)


@pytest.mark.parametrize(
    "text",
    [
        "Av = A / (1 + A x beta)",  # a bracketed 1, not a marker
        "1.5 V 的電源電壓",  # a decimal, not "1."
        "考慮下圖之共源極放大器",
    ],
)
def test_parse_marker_ignores_non_markers(text):
    assert parse_marker(text) is None


# -- formulas --------------------------------------------------------------


@pytest.mark.parametrize(
    "text",
    [
        "Av = -gm x (RD || ro)",
        "GBW = Av0 x fp1",
        "Pdyn = alpha x CL x VDD^2 x f",
    ],
)
def test_formulas_are_detected(text):
    assert is_formula(text), formula_score(text)


@pytest.mark.parametrize(
    "text",
    [
        "說明通道長度調變效應對增益的影響。",
        "若 A = 1000、β = 0.01，計算 Af 與靈敏度。",  # maths inside a sentence
        "定義單位增益頻寬 (unity-gain bandwidth) 並說明其與相位邊限之關係。",
    ],
)
def test_chinese_prose_is_not_a_formula(text):
    assert not is_formula(text), formula_score(text)


# -- page furniture --------------------------------------------------------


@pytest.mark.parametrize(
    "text", ["第 1 頁，共 2 頁", "共 3 頁", "- 2 -", "1/4", "Page 2"]
)
def test_page_furniture_is_stripped(text):
    assert is_page_furniture(text)


@pytest.mark.parametrize("text", ["一、(25 分) 考慮下圖", "第一題請作答於答案卷", ""])
def test_real_content_is_not_furniture(text):
    assert not is_page_furniture(text)


# -- line merging ----------------------------------------------------------


def test_merge_line_fragments_rejoins_a_split_line():
    # A PDF text layer splits on font changes: 中文 / italic maths / 中文.
    fragments = [
        TextBlock(text="動態功耗與時脈頻", bbox=(60, 100, 160, 112)),
        TextBlock(text="率", bbox=(160, 100, 172, 112)),
        TextBlock(text="的關係為何？", bbox=(172, 100, 240, 112)),
        TextBlock(text="下一行", bbox=(60, 130, 120, 142)),
    ]
    merged = merge_line_fragments(fragments)
    assert [b.text for b in merged] == ["動態功耗與時脈頻率的關係為何？", "下一行"]


def test_merge_keeps_distant_blocks_apart():
    blocks = [
        TextBlock(text="左欄", bbox=(60, 100, 120, 112)),
        TextBlock(text="右欄", bbox=(400, 100, 460, 112)),
    ]
    assert len(merge_line_fragments(blocks)) == 2


# -- captions --------------------------------------------------------------


def test_caption_under_a_figure_is_tagged():
    figure = FigureRegion(bbox=(100, 200, 400, 350), kind="vector", area_ratio=0.1)
    assert is_caption("圖一、共源極放大器", (180, 356, 320, 368), [figure])
    assert not is_caption("圖一、共源極放大器", (180, 600, 320, 612), [figure])  # too far
    assert not is_caption("說明其影響", (180, 356, 320, 368), [figure])


# -- segmentation ----------------------------------------------------------


def test_segment_builds_a_question_tree_with_points_and_formulas():
    blocks = [
        block("一、(25 分) 考慮下圖之共源極放大器。", 100),
        block("(1) 求小訊號電壓增益。", 120),
        block("Av = -gm x (RD || ro)", 140, kind="formula"),
        block("(2) 求數值。", 160),
        block("二、(20 分) 一負回授放大器。", 200),
        block("(1) 推導閉迴路增益。", 220),
        block("第 1 頁，共 2 頁", 800),
    ]
    questions = segment_questions([(1, blocks)])
    by_id = {q.id: q for q in questions}

    assert sorted(by_id) == ["1", "1.1", "1.2", "2", "2.1"]
    assert by_id["1"].points == 25.0
    assert by_id["2"].points == 20.0
    assert by_id["1.1"].formulas == ["Av = -gm x (RD || ro)"]
    # Page furniture never reaches a question body.
    assert all("共 2 頁" not in q.text for q in questions)


def test_out_of_sequence_marker_does_not_split_a_question():
    blocks = [
        block("一、(10 分) 計算下列電路。", 100),
        block("(1) 求增益。", 120),
        # A wrapped formula line that happens to start like a marker.
        block("(7) 這不是題號，只是換行的內容", 140),
    ]
    questions = segment_questions([(1, blocks)])
    assert sorted(q.id for q in questions) == ["1", "1.1"]
    assert "(7)" in [q for q in questions if q.id == "1.1"][0].text


def test_figure_is_attached_to_its_question_and_ancestors():
    blocks_p1 = [
        block("一、(25 分) 考慮下圖之放大器。", 100),
        block("(1) 求增益。", 120),
        block("二、(20 分) 另一題，與圖無關。", 500),
    ]
    figure = FigureRegion(bbox=(100, 200, 400, 350), kind="vector", area_ratio=0.1)
    questions = segment_questions([(1, blocks_p1)], {1: [figure]})
    by_id = {q.id: q for q in questions}

    assert by_id["1"].has_figure  # the group that introduces the figure
    assert by_id["1.1"].has_figure  # the sub-question printed above it
    assert not by_id["2"].has_figure  # a later question on the same page


# -- OCR text repair -------------------------------------------------------


def test_repair_fixes_ohm_but_leaves_bare_q_alone():
    assert repair_text("RD = 10 kQ", math_context=True) == "RD = 10 kΩ"
    assert "Ω" not in repair_text("電晶體 Q1 導通", math_context=True)


def test_repair_converts_simplified_recognition_output():
    pytest.importorskip("opencc")
    assert repair_text("硕士班组别") == "碩士班組別"


def test_repair_collapses_spaces_between_cjk():
    assert repair_text("考 慮 下 圖") == "考慮下圖"


def test_reading_order_score_detects_an_upside_down_page():
    upright = [
        OcrLine(text="一、第一題", bbox=(60, 100, 300, 112), confidence=0.9),
        OcrLine(text="二、第二題", bbox=(60, 300, 300, 312), confidence=0.9),
        OcrLine(text="三、第三題", bbox=(60, 500, 300, 512), confidence=0.9),
    ]
    flipped = [
        OcrLine(text=line.text, bbox=(60, 600 - line.bbox[1], 300, 612 - line.bbox[1]),
                confidence=0.9)
        for line in upright
    ]
    assert reading_order_score(upright) == 1.0
    assert reading_order_score(flipped) == 0.0

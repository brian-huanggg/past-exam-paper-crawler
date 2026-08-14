#!/usr/bin/env python
"""Summarise the extracted corpus: coverage, quality and topic frequency.

    uv run python scripts/report.py
    uv run python scripts/report.py --review   # only papers needing a look
"""

from __future__ import annotations

import argparse
import json
import sys
from collections import Counter, defaultdict
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from rich.console import Console  # noqa: E402
from rich.table import Table  # noqa: E402

from exam_crawler.models import ExamPaper  # noqa: E402

console = Console()

# Topics an IC-design applicant actually revises, matched against question text.
TOPICS = {
    "MOS 小訊號/放大器": r"共源|共閘|共汲|小訊號|放大器|gm|增益",
    "頻率響應/補償": r"頻寬|極點|零點|相位邊限|補償|GBW|bandwidth",
    "回授": r"回授|feedback|閉迴路|開迴路",
    "運算放大器": r"運算放大器|op-?amp|OTA|差動",
    "數位/CMOS": r"CMOS|反相器|邏輯|時脈|功耗|delay",
    "半導體元件": r"半導體|載子|PN|MOSFET|臨界電壓|通道",
    "電磁/傳輸線": r"電磁|傳輸線|波導|Smith|阻抗匹配",
    "工程數學": r"拉普拉斯|傅立葉|矩陣|特徵值|微分方程|機率",
}


def load(json_root: Path) -> list[tuple[Path, ExamPaper]]:
    papers: list[tuple[Path, ExamPaper]] = []
    for path in sorted(json_root.rglob("*.json")):
        try:
            papers.append((path, ExamPaper.model_validate_json(path.read_text("utf-8"))))
        except Exception as exc:  # noqa: BLE001 - report and keep going
            console.print(f"[red]skipping {path}: {exc}")
    return papers


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path("output"))
    parser.add_argument("--review", action="store_true", help="List papers needing review.")
    args = parser.parse_args()

    json_root = args.output / "json"
    papers = load(json_root)
    if not papers:
        console.print(f"[yellow]no JSON under {json_root} - run exam-ocr first")
        return 1

    coverage: dict[str, set[int]] = defaultdict(set)
    questions = 0
    figures = 0
    needs_review: list[tuple[Path, ExamPaper]] = []
    topics: Counter[str] = Counter()

    import re

    for path, paper in papers:
        key = paper.meta.school or "unknown"
        if paper.meta.year_ad:
            coverage[key].add(paper.meta.year_ad)
        questions += paper.quality.question_count
        figures += paper.quality.figure_count
        if paper.quality.needs_review:
            needs_review.append((path, paper))
        for question in paper.questions:
            for name, pattern in TOPICS.items():
                if re.search(pattern, question.text, re.IGNORECASE):
                    topics[name] += 1

    table = Table(title=f"corpus: {len(papers)} papers, {questions} questions, {figures} figures")
    table.add_column("school")
    table.add_column("years covered")
    table.add_column("n")
    for school, years in sorted(coverage.items()):
        table.add_row(school, ", ".join(str(y) for y in sorted(years)), str(len(years)))
    console.print(table)

    if topics:
        topic_table = Table(title="topic frequency (questions mentioning)")
        topic_table.add_column("topic")
        topic_table.add_column("count", justify="right")
        for name, count in topics.most_common():
            topic_table.add_row(name, str(count))
        console.print(topic_table)

    console.print(f"papers needing review: [yellow]{len(needs_review)}[/] / {len(papers)}")
    if args.review:
        for path, paper in needs_review:
            reasons = set(paper.quality.review_reasons)
            for question in paper.questions:
                reasons.update(question.review_reasons)
            console.print(f"  {path}: {', '.join(sorted(reasons)) or 'question-level flags'}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

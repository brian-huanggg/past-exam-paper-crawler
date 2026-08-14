#!/usr/bin/env python
"""Measure OCR accuracy so tuning is driven by numbers, not impressions.

A digital-born PDF carries a perfect text layer.  Re-rendering it to images
produces a "scanned" twin whose text layer is gone, and running OCR over that
twin gives a prediction we can score against the original.  That yields a real
character error rate without needing a hand-labelled corpus.

    uv run python scripts/evaluate_ocr.py tests/data/mock_exam_digital.pdf

Pass --compare to see what each repair stage is worth.
"""

from __future__ import annotations

import argparse
import re
import sys
import tempfile
import unicodedata
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from exam_crawler.ocr import repair_text  # noqa: E402
from exam_crawler.pipeline import process_pdf  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from tests.make_fixture import build_scanned_pdf  # noqa: E402


def normalise(text: str) -> str:
    """Compare content, not layout: drop whitespace and unify punctuation."""
    text = unicodedata.normalize("NFKC", text)
    text = text.translate(str.maketrans({"，": ",", "。": ".", "：": ":", "、": ","}))
    return re.sub(r"\s+", "", text)


def edit_distance(a: str, b: str) -> int:
    """Levenshtein distance, O(min(len)) memory."""
    if len(a) < len(b):
        a, b = b, a
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, start=1):
        current = [i]
        for j, cb in enumerate(b, start=1):
            current.append(
                min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb))
            )
        previous = current
    return previous[-1]


def cer(reference: str, hypothesis: str) -> float:
    reference, hypothesis = normalise(reference), normalise(hypothesis)
    if not reference:
        return 0.0 if not hypothesis else 1.0
    return edit_distance(reference, hypothesis) / len(reference)


def paper_text(pdf: Path, **kwargs) -> tuple[str, object]:
    paper = process_pdf(pdf, **kwargs)
    text = "\n".join(page.text for page in paper.pages)
    return text, paper


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pdf", type=Path, help="A digital-born PDF to use as ground truth.")
    parser.add_argument("--dpi", type=int, default=300)
    parser.add_argument("--scan-dpi", type=int, default=150, help="DPI of the simulated scan.")
    parser.add_argument("--rotate", type=int, default=0, help="Rotate the scan by N degrees.")
    parser.add_argument(
        "--compare", action="store_true", help="Score each text-repair stage separately."
    )
    args = parser.parse_args()

    reference, ref_paper = paper_text(args.pdf)
    if ref_paper.quality.pages_text_layer == 0:
        print("error: reference PDF has no text layer, cannot score against it")
        return 2

    with tempfile.TemporaryDirectory() as tmp:
        scanned = build_scanned_pdf(
            args.pdf, Path(tmp) / "scanned.pdf", dpi=args.scan_dpi, rotate=args.rotate
        )
        hypothesis, hyp_paper = paper_text(scanned, dpi=args.dpi, force_ocr=True)
        raw_text, raw_paper = paper_text(
            scanned, dpi=args.dpi, force_ocr=True, repair=False
        )

    print(f"reference : {len(normalise(reference)):5d} chars, "
          f"{ref_paper.quality.question_count} questions")
    print(f"ocr       : {len(normalise(hypothesis)):5d} chars, "
          f"{hyp_paper.quality.question_count} questions, "
          f"conf {hyp_paper.quality.mean_confidence:.3f}")
    print(f"CER       : {cer(reference, hypothesis):.4f}")
    print(f"figures   : reference {ref_paper.quality.figure_count}, "
          f"ocr {hyp_paper.quality.figure_count}")

    if args.compare:
        raw = "\n".join(
            block.text
            for page in raw_paper.pages
            for block in page.blocks
            if block.kind != "figure"
        )
        stages = {
            "as recognised": raw,
            "+ traditional": "\n".join(
                repair_text(line, traditional=True) for line in raw.splitlines()
            ),
            "+ math repair": "\n".join(
                repair_text(line, math_context=True, traditional=True)
                for line in raw.splitlines()
            ),
        }
        print("\nper-stage CER:")
        for label, text in stages.items():
            print(f"  {label:<16} {cer(reference, text):.4f}")

    return 0


if __name__ == "__main__":
    raise SystemExit(main())

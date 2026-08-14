"""`exam-ocr` — turn downloaded PDFs into structured JSON."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.progress import Progress
from rich.table import Table

from ..models import ExamPaper
from ..ocr import DEFAULT_DPI
from ..pipeline import meta_from_manifest, meta_from_path, process_pdf

app = typer.Typer(add_completion=False, help="OCR exam PDFs into structured JSON.")
console = Console()

DEFAULT_OUTPUT = Path("output")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.WARNING,
        format="%(message)s",
        handlers=[RichHandler(console=console, show_path=False)],
    )


def _json_path(pdf: Path, pdf_root: Path, json_root: Path) -> Path:
    try:
        relative = pdf.relative_to(pdf_root)
    except ValueError:
        relative = Path(pdf.name)
    return (json_root / relative).with_suffix(".json")


@app.command()
def run(
    output: Annotated[Path, typer.Option(help="Output root.")] = DEFAULT_OUTPUT,
    pdf: Annotated[
        Path | None, typer.Option(help="A single PDF instead of the whole tree.")
    ] = None,
    dpi: Annotated[int, typer.Option(help="Rasterisation DPI for OCR pages.")] = DEFAULT_DPI,
    force_ocr: Annotated[
        bool, typer.Option(help="Ignore the text layer and OCR every page.")
    ] = False,
    no_escalate: Annotated[
        bool, typer.Option(help="Disable the higher-DPI / rotation retries.")
    ] = False,
    overwrite: Annotated[bool, typer.Option(help="Redo papers that already have JSON.")] = False,
    verbose: bool = False,
) -> None:
    """Convert every downloaded PDF into one JSON document per paper."""
    _setup_logging(verbose)
    pdf_root = output / "pdf"
    json_root = output / "json"
    manifest = output / "meta" / "manifest.json"

    pdfs = [pdf] if pdf else sorted(pdf_root.rglob("*.pdf"))
    if not pdfs:
        console.print(f"[yellow]no PDFs under {pdf_root}")
        raise typer.Exit(code=1)

    results: list[tuple[Path, ExamPaper]] = []
    failures: list[tuple[Path, str]] = []

    with Progress(console=console) as progress:
        task = progress.add_task("OCR", total=len(pdfs))
        for path in pdfs:
            progress.update(task, description=f"OCR {path.name[:40]}")
            destination = _json_path(path, pdf_root, json_root)
            if destination.exists() and not overwrite:
                progress.advance(task)
                continue
            meta = meta_from_manifest(path, manifest) or meta_from_path(path)
            try:
                paper = process_pdf(
                    path,
                    dpi=dpi,
                    force_ocr=force_ocr,
                    meta=meta,
                    escalate=not no_escalate,
                )
            except Exception as exc:  # noqa: BLE001 - one bad PDF must not stop the batch
                failures.append((path, f"{type(exc).__name__}: {exc}"))
                progress.advance(task)
                continue

            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_text(
                json.dumps(paper.model_dump(), ensure_ascii=False, indent=2),
                encoding="utf-8",
            )
            results.append((destination, paper))
            progress.advance(task)

    table = Table(title="extraction summary")
    for column in ("paper", "pages", "method", "questions", "figures", "conf", "review"):
        table.add_column(column)
    for destination, paper in results:
        method = (
            "text"
            if paper.quality.pages_ocred == 0
            else ("ocr" if paper.quality.pages_text_layer == 0 else "mixed")
        )
        table.add_row(
            destination.stem[:36],
            str(len(paper.pages)),
            method,
            str(paper.quality.question_count),
            str(paper.quality.figure_count),
            f"{paper.quality.mean_confidence:.2f}",
            "[yellow]yes" if paper.quality.needs_review else "no",
        )
    console.print(table)

    if failures:
        console.print("[red]failed:")
        for path, reason in failures:
            console.print(f"  {path}: {reason}")
    console.print(f"[green]wrote {len(results)} JSON files to {json_root}")


@app.command()
def inspect(
    pdf: Annotated[Path, typer.Argument(help="A PDF to extract and print.")],
    dpi: Annotated[int, typer.Option()] = DEFAULT_DPI,
    force_ocr: Annotated[bool, typer.Option(help="Ignore the text layer.")] = False,
    show_text: Annotated[bool, typer.Option(help="Print each question body.")] = False,
    verbose: bool = False,
) -> None:
    """Extract one paper and print what was found, without writing JSON.

    Use this to check a paper the batch flagged for review.
    """
    _setup_logging(verbose)
    paper = process_pdf(pdf, dpi=dpi, force_ocr=force_ocr, meta=meta_from_path(pdf))

    console.print(
        f"[bold]{pdf.name}[/]  {len(paper.pages)} pages, "
        f"{paper.quality.pages_text_layer} via text layer / {paper.quality.pages_ocred} via OCR, "
        f"confidence {paper.quality.mean_confidence:.3f}"
    )
    table = Table()
    for column in ("id", "points", "fig", "formulas", "pages", "conf", "text"):
        table.add_column(column)
    for question in paper.questions:
        table.add_row(
            question.id,
            str(question.points or ""),
            "✓" if question.has_figure else "",
            str(len(question.formulas)),
            f"{question.page_start}-{question.page_end}",
            f"{question.confidence:.2f}",
            question.text.replace("\n", " ⏎ ")[:70],
        )
    console.print(table)

    if show_text:
        for question in paper.questions:
            console.print(f"\n[cyan]── {question.id} {question.number}")
            console.print(question.text)

    flagged = [q for q in paper.questions if q.needs_review]
    if flagged:
        console.print(f"[yellow]{len(flagged)} question(s) flagged:")
        for question in flagged:
            console.print(f"  {question.id}: {', '.join(question.review_reasons)}")


if __name__ == "__main__":  # pragma: no cover
    app()

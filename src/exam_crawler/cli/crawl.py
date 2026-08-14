"""`exam-crawl` — discover and download past papers."""

from __future__ import annotations

import json
import logging
from pathlib import Path
from typing import Annotated

import typer
from rich.console import Console
from rich.logging import RichHandler
from rich.table import Table

from ..config import load_targets
from ..crawler import Crawler
from ..net import Session
from ..site import LIST_URL

app = typer.Typer(add_completion=False, help="Crawl past exam papers from the listing site.")
console = Console()

DEFAULT_CONFIG = Path("config/targets.yaml")
DEFAULT_OUTPUT = Path("output")


def _setup_logging(verbose: bool) -> None:
    logging.basicConfig(
        level=logging.DEBUG if verbose else logging.INFO,
        format="%(message)s",
        handlers=[RichHandler(console=console, show_path=False, rich_tracebacks=True)],
    )
    # httpx logs a line per request at INFO, which buries the crawl progress.
    logging.getLogger("httpx").setLevel(logging.WARNING)


@app.command()
def discover(
    config: Annotated[Path, typer.Option(help="Targets YAML.")] = DEFAULT_CONFIG,
    output: Annotated[Path, typer.Option(help="Output root.")] = DEFAULT_OUTPUT,
    list_url: Annotated[str, typer.Option(help="Listing page URL.")] = LIST_URL,
    verbose: bool = False,
) -> None:
    """Dump the live form: every dropdown, its options and the postback targets.

    Run this first.  The option labels it prints are what the regexes in
    config/targets.yaml have to match.
    """
    _setup_logging(verbose)
    targets = load_targets(config)
    with Session(targets.http) as session:
        crawler = Crawler(session, targets, output, list_url=list_url)
        schema = crawler.discover()

    for name, control in schema["selects"].items():  # type: ignore[index]
        table = Table(title=f"{name}{'  (auto-postback)' if control['auto_postback'] else ''}")
        table.add_column("value", style="cyan")
        table.add_column("label")
        for option in control["options"][:40]:
            table.add_row(option["value"], option["label"])
        if len(control["options"]) > 40:
            table.add_row("...", f"({len(control['options']) - 40} more)")
        console.print(table)

    console.print(f"[green]schema written to {output / 'meta' / 'form_schema.json'}")


@app.command()
def run(
    config: Annotated[Path, typer.Option(help="Targets YAML.")] = DEFAULT_CONFIG,
    output: Annotated[Path, typer.Option(help="Output root.")] = DEFAULT_OUTPUT,
    list_url: Annotated[str, typer.Option(help="Listing page URL.")] = LIST_URL,
    sweep: Annotated[
        bool, typer.Option(help="Page through everything instead of using the filters.")
    ] = False,
    max_pages: Annotated[int, typer.Option(help="Safety cap on pages per filter.")] = 200,
    dry_run: Annotated[bool, typer.Option(help="List matches without downloading.")] = False,
    overwrite: Annotated[bool, typer.Option(help="Re-download existing files.")] = False,
    verbose: bool = False,
) -> None:
    """Crawl the listing and download every in-scope paper."""
    _setup_logging(verbose)
    targets = load_targets(config)
    console.print(
        f"years [cyan]{targets.years[0]}-{targets.years[-1]}[/], "
        f"schools [cyan]{', '.join(targets.school_keys())}[/]"
    )

    with Session(targets.http) as session:
        crawler = Crawler(session, targets, output, list_url=list_url, max_pages=max_pages)
        refs = crawler.collect_refs(use_filters=not sweep)
        matched = crawler.select_targets(refs)
        console.print(f"found [cyan]{len(refs)}[/] rows, [green]{len(matched)}[/] in scope")

        if dry_run:
            table = Table(title="matched papers")
            for column in ("year", "school", "department", "subject"):
                table.add_column(column)
            for item in sorted(matched, key=lambda m: (m.school.key, m.ref.year_ad or 0)):
                table.add_row(
                    str(item.ref.year_ad),
                    item.school.name,
                    item.department.name if item.department else "-",
                    item.subject.name if item.subject else "-",
                )
            console.print(table)
            raise typer.Exit()

        papers = crawler.download(matched, overwrite=overwrite)
        manifest = crawler.write_manifest(papers)

    console.print(
        f"[green]downloaded {crawler.stats.downloaded}[/], "
        f"skipped {crawler.stats.skipped_existing}, failed {crawler.stats.failed}"
    )
    if crawler.stats.reasons:
        console.print("skip reasons:", json.dumps(crawler.stats.reasons, ensure_ascii=False))
    console.print(f"manifest: {manifest}")


if __name__ == "__main__":  # pragma: no cover
    app()

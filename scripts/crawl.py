#!/usr/bin/env python
"""Entry point for the crawler: `uv run python scripts/crawl.py --help`."""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "src"))

from exam_crawler.cli.crawl import app  # noqa: E402

if __name__ == "__main__":
    app()

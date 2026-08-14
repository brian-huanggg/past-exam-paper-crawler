# Taiwan EE graduate-school past-paper crawler

Crawls past entrance-exam papers for the IC-design-relevant EE graduate
programmes in Taiwan from [master.get.com.tw](https://master.get.com.tw/exam/List.aspx),
then turns the PDFs into structured JSON — one question per record, with points,
formulas and figure references preserved.

Built for 2020–2025 (ROC 109–114) across NTU, NTHU, NYCU, NCKU and the
Taiwan Comprehensive University System joint exam.

> **Status:** the OCR/extraction half is complete and measured (see
> [Accuracy](#accuracy)). The crawler is complete and tested end-to-end against
> a local ASP.NET fixture, but **has never run against the live site** — the
> environment it was written in blocks `master.get.com.tw` at the network
> egress proxy. See [Before your first live run](#before-your-first-live-run).

## Install

Requires [uv](https://docs.astral.sh/uv/).

```bash
uv sync --extra zhtw      # zhtw adds OpenCC; see "Traditional Chinese" below
```

No OCR models are downloaded at runtime — RapidOCR ships the PP-OCRv4 ONNX
weights inside its wheel, so the pipeline runs fully offline.

## Usage

```bash
# 1. Look at the live search form before trusting any filter.
uv run python scripts/crawl.py discover

# 2. See what matches your config without downloading anything.
uv run python scripts/crawl.py run --dry-run

# 3. Download.  Re-running skips files already on disk.
uv run python scripts/crawl.py run

# 4. PDFs -> JSON.
uv run python scripts/ocr_papers.py run

# 5. Coverage, quality and topic frequency across the corpus.
uv run python scripts/report.py

# Check a single paper the batch flagged.
uv run python scripts/ocr_papers.py inspect output/pdf/ntu/2025/<file>.pdf --show-text
```

`exam-crawl` and `exam-ocr` are also installed as console scripts.

## Layout

```
config/targets.yaml     schools, departments, subjects, year range
scripts/                entry points: crawl, ocr_papers, report, evaluate_ocr
src/exam_crawler/
  config.py             config loading and label matching
  net.py                polite HTTP: rate limit, retry with backoff, resume
  aspnet.py             WebForms state machine (VIEWSTATE, __doPostBack)
  site.py               listing navigation and row parsing
  crawler.py            filtering, downloading, manifest
  pdfio.py              text layer, figure detection, rasterisation
  ocr.py                RapidOCR wrapper, orientation recovery, text repair
  segment.py            reading order, formula detection, question splitting
  pipeline.py           PDF -> ExamPaper
output/
  pdf/<school>/<year>/  downloaded papers
  json/<school>/<year>/ extracted questions
  meta/                 manifest.json, form_schema.json
```

Downloaded PDFs and derived JSON are gitignored: they are third-party exam
papers, and the corpus is reproducible from the config.

## Before your first live run

`config/targets.yaml` matches dropdown options and result rows by **regex on
their visible labels**, never by numeric id, because ASP.NET control ids and
option values change between site revisions. The labels themselves are a guess
until someone sees the live page, so:

1. Run `scripts/crawl.py discover`. It writes every dropdown, option label and
   postback target to `output/meta/form_schema.json` and prints them.
2. Compare those labels against the `school_pattern` / `pattern` regexes in
   `config/targets.yaml` and adjust.
3. Run with `--dry-run` and check the matched table before downloading.

If the filter dropdowns cannot be located at all, the crawler falls back to
paging through the whole listing and filtering client-side. `--sweep` forces
that mode. It is slower but depends on almost nothing about the page.

Politeness defaults live in `config/targets.yaml` under `http:` — 1.5 s between
requests plus jitter, 5 retries with exponential backoff. Please leave the
delay in place, and set a contactable `user_agent`.

## How extraction works

Each page takes one of two paths:

- **Text layer** — most papers on the site are digital-born PDFs, whose
  embedded text is exact. This path is used whenever a page has a real text
  layer, and it is where the quality comes from. OCR is the fallback, not the
  default.
- **OCR** — for scanned pages, rendered at 300 DPI and read with RapidOCR
  (PP-OCRv4).

Then, for both paths:

- **Figures are found and their contents quarantined.** Vector artwork is
  clustered from PDF path objects; on scanned pages, ink that no text box
  claims is grouped on a coarse grid instead. Labels *inside* a diagram
  (`VDD`, `vout`, `RD`) are tagged `kind: "figure"` and kept out of the
  question prose, so a circuit's pin names never end up glued into a sentence.
  A figure is attributed to the question printed above it and to that
  question's ancestors — a diagram under 一、(3) belongs to all of 一、.
- **Formulas are scored, not guessed.** A line is weighted on symbol density,
  Greek letters, digit ratio and `=`, minus how much Chinese prose it contains,
  so `Av = -gm x (RD || ro)` is a formula while
  `若 A = 1000、β = 0.01，計算 Af` is a sentence.
- **Line fragments are stitched first.** A PDF text layer splits a line at
  every font change, so a sentence mixing Chinese with italic maths arrives in
  five pieces; they are merged back into one line *before* anything is
  classified.
- **Questions are split with a continuity check.** 一、/（一）/(1)/(a) markers
  only open a new question when the number continues the sequence, which stops
  a wrapped `(1 + A x beta)` from splitting the paper. If a level restarts at 1
  while its sequence is already running, the missing parent marker is inferred
  so ids stay unique, and the question is flagged `inferred-marker`.
- **Page furniture is dropped** (`第 1 頁，共 2 頁`), and figure captions are
  tagged `kind: "caption"`.

### Robustness escalation

A page is read cheaply first; only pages that come back weak are retried:

| Trigger | Response |
| --- | --- |
| confidence < 0.75 or almost no lines | re-render at 420 DPI |
| median box aspect < 1 (tall, narrow boxes) | page is sideways — try 90/180/270 |
| question numbers run backwards down the page | page is upside down — try 90/180/270 |

The last two matter more than they look. PP-OCR's angle classifier straightens
each text line individually, so a sideways or upside-down page still reads at
**0.93 confidence** while being unusable — confidence cannot detect it, but box
shape and numbering order can. A winning rotation keeps its boxes in the
corrected frame (width and height swap for 90/270), so ordering and figure
geometry all work on the upright page.

### Traditional Chinese

PP-OCRv4's recognition dictionary is simplified-biased and returns 硕/组/别/极
where a Taiwanese paper prints 碩/組/別/極. With the `zhtw` extra installed,
OpenCC converts recognised text to Taiwan traditional — a no-op on text that is
already traditional. This is the single largest accuracy win in the pipeline.

Unit repairs are deliberately narrow: `10 kQ` → `10 kΩ` only when the Ω-lookalike
follows a magnitude prefix that follows a digit, so a transistor labelled `Q1`
is left alone.

## Accuracy

`scripts/evaluate_ocr.py` scores the pipeline without a hand-labelled corpus: it
takes a digital-born PDF (whose text layer is ground truth), re-renders it to
images to destroy that layer, OCRs the result, and compares.

```bash
# Build the mock paper first (needs a TrueType CJK font, see Tests below).
EXAM_CJK_FONT=/path/to/font.ttf uv run python tests/make_fixture.py
uv run python scripts/evaluate_ocr.py tests/data/mock_exam_digital.pdf --compare
```

It works on any digital-born PDF, so point it at a real paper once you have one.

On the bundled two-page mock paper (Chinese prose, sub-questions, displayed
formulas, a circuit diagram):

| Stage | CER |
| --- | --- |
| as recognised | 6.6% |
| + traditional-Chinese conversion | 4.2% |
| + math/unit repair | **3.7%** |

All 15 questions and sub-questions are recovered, with the circuit detected once
and its labels excluded from the prose. Rotated scans: CER 8.7% (90°), 9.1%
(180°), 3.7% (270°) — versus 59%–88% before orientation recovery.

These numbers come from a synthetic paper and are a regression guard, not a
promise about real scans. Re-run the harness on real papers once you have them.

## Output schema

One JSON file per paper, mirroring the PDF tree. Validated by the pydantic
models in `src/exam_crawler/models.py` (`schema_version: "1.0"`).

```jsonc
{
  "schema_version": "1.0",
  "source_pdf": "output/pdf/ntu/2025/ntu_giee__electronics__2025__a1b2.pdf",
  "meta": { "school": "國立臺灣大學", "department": "電子工程學研究所",
            "subject": "電子學", "year_roc": 114, "year_ad": 2025,
            "source_url": "https://...", "sha256": "..." },
  "quality": { "mean_confidence": 0.93, "pages_ocred": 2, "pages_text_layer": 0,
               "question_count": 15, "figure_count": 1, "needs_review": false },
  "pages": [ { "page": 1, "width": 595.3, "height": 841.9, "method": "ocr",
               "dpi": 300, "rotation": 0,
               "blocks": [ { "text": "...", "bbox": [61, 140, 413, 153],
                             "confidence": 0.96, "kind": "text" } ],
               "figures": [ { "bbox": [119, 263, 421, 415], "kind": "vector",
                              "area_ratio": 0.092 } ] } ],
  "questions": [
    { "id": "1", "number": "一、", "level": 0,
      "text": "(25 分) 考慮下圖之共源極放大器，假設電晶體工作於飽和區。",
      "points": 25.0, "page_start": 1, "page_end": 1,
      "has_figure": true, "figures": [ ... ], "formulas": [],
      "confidence": 1.0, "needs_review": false, "review_reasons": [] }
  ]
}
```

`bbox` is `[x0, y0, x1, y1]` in PDF points with a **top-left origin**, for both
paths. `kind` is one of `text`, `formula`, `figure`, `caption`. Anything
uncertain sets `needs_review` with a reason rather than being silently dropped —
`report.py --review` lists them.

## Target programmes

Configured in `config/targets.yaml`:

| School | Departments |
| --- | --- |
| 國立臺灣大學 | 電信工程學研究所, 電機工程學研究所 (甲/乙/丙組), 電子工程學研究所 |
| 國立清華大學 | 電機工程學系, 電子工程研究所 |
| 國立陽明交通大學 | 電機工程學系, 電子研究所, 電控/電信工程研究所 |
| 國立成功大學 | 電機工程學系, 微電子工程研究所 |
| 臺灣聯合大學系統 | 電機類聯招 (清華/政治/陽明交通/中央) |

Subjects filtered for: 工程數學, 電子學, 電磁學, 電路學, 信號與系統,
半導體/固態電子/近代物理, 計算機結構/邏輯設計.

NTHU 電子所, for example, requires 工程數學(A or C) plus one pair from
電子學+電磁學(A) / 電子學+近代物理 / 電子學+固態電子 / 電磁學(A)+近代物理 /
電磁學(A)+固態電子. Group-to-subject mappings shift year to year — confirm
against each year's 招生簡章 rather than trusting this table.

## Tests

```bash
uv run pytest
```

- `test_crawler.py` runs the real crawler against `tests/fake_site.py`, a
  miniature WebForms server with VIEWSTATE validation, an auto-postback
  dropdown, a `__doPostBack` pager and a download handler. It covers discovery,
  sweep and filter modes, matching, downloading, resume and the manifest.
- `test_segment.py` unit-tests numbering, formula scoring, line merging,
  captions, page furniture and text repair.
- `test_pipeline.py` runs both extraction paths end-to-end over a generated
  exam paper, including rotation recovery and CER.

Pipeline tests need a **TrueType** CJK font to build the fixture (reportlab
cannot embed CFF/OTF outlines). They skip without one:

```bash
EXAM_CJK_FONT=/path/to/NotoSansCJK-Regular.ttc uv run pytest
```

The fixture PDFs are generated, not committed, so no third-party paper or font
is redistributed here.

## Limitations

- **Never run against the live site.** Selectors are inferred from how ASP.NET
  WebForms listings are normally built. Run `discover` first.
- Handwritten annotations and rotated tables inside a page are not handled.
- Formula text is recovered as plain text, not LaTeX. A formula that OCR
  garbles stays garbled — it is flagged, not repaired.
- The topic buckets in `report.py` are keyword heuristics for triage.
- Please check the site's terms and use the corpus for personal study.

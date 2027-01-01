# scanbook-ocr-index

English | [中文说明](README.zh.md)

Turn scanned PDF books and EPUB files into a local, page-addressable text index.

## What problem it solves

Many scanned books are PDFs that contain only page images and no text layer.

- Reading a page as an image with a vision model or AI agent typically costs around a thousand tokens per page, every time you look at it again.
- Once a page is OCR'd or text-extracted into plain text, searching with `find` returns only the matching lines and their page anchors (`[[pN]]`). A lookup often costs just a few dozen tokens, and a page that has already been OCR'd never needs to be OCR'd again.
- EPUBs and PDFs that already have a text layer skip OCR entirely via `extract`.

Everything runs locally on your machine. No pages, filenames, or search queries are uploaded, and no API keys are needed. OCR uses local `rapidocr-onnxruntime` models.

## Requirements and installation

- Python 3.10 or newer.
- `pymupdf` for opening and rendering PDFs and extracting PDF text layers.
- `rapidocr-onnxruntime` for local OCR (pulls in `onnxruntime` CPU, `numpy`, `Pillow`, OpenCV, and related packages).

Full installation (recommended so all six subcommands work out of the box):

```bash
python -m pip install -r requirements.txt
```

`requirements.txt` contains:

```text
pymupdf>=1.24
rapidocr-onnxruntime>=1.3
```

Text-layer-only setups: if you only use `scan`, `extract` (on EPUBs or PDFs with a text layer), `find`, and `stat`, you can install just `pymupdf` (`pip install "pymupdf>=1.24"`) and skip `rapidocr-onnxruntime`. `rapidocr_onnxruntime` is imported lazily and never imported by those commands. To run the test suite on a text-only install, also install `pillow` for generating test images.

### OCR acceleration: DirectML (optional) and `--no-dml`

- By default, `ocr` and `ocrall` check `onnxruntime` providers. If `DmlExecutionProvider` is available, they try `RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)` (DirectML via DirectX 12 on Windows, no CUDA required) and fall back to CPU if DirectML is unavailable or session creation fails.
- `onnxruntime-directml` is **not** in `requirements.txt`. To use it, install it in your environment and avoid mixing two `onnxruntime` wheels (install DirectML after removing the CPU wheel):

  ```bash
  python -m pip uninstall -y onnxruntime onnxruntime-directml
  python -m pip install onnxruntime-directml
  ```

- Pass `--no-dml` to `ocr` or `ocrall` to skip the DirectML check entirely and run on CPU without provider warnings. This is useful on machines without DirectML and in CI.
- `--threads N` sets `OMP_NUM_THREADS` and `ORT_NUM_THREADS` before the OCR engine loads. If `rapidocr-onnxruntime` is already imported in the same Python process, environment variables set later may have limited effect on thread pools; CLI runs (a fresh process per invocation) honor this cleanly.

## Choosing the books directory

All commands operate on a books directory and store their index in `<books-dir>/_index/` (an ASCII directory name, friendly to both Windows and Linux).

Priority order (highest first):

1. `--books-dir DIR` (also accepts `--books-dir=DIR`). It works **both before and after the subcommand**:
   ```bash
   python scanbook.py --books-dir ./my_books scan
   python scanbook.py scan --books-dir ./my_books
   ```
   If `--books-dir` is passed multiple times, the last value wins.
2. Environment variable `SCANBOOK_BOOKS_DIR`.
3. Default `./books` (relative to your current working directory).

Example:

```bash
export SCANBOOK_BOOKS_DIR=/path/to/my_books
python scanbook.py scan
python scanbook.py find "4826"
```

On Windows PowerShell: `$env:SCANBOOK_BOOKS_DIR = ".\my_books"`.

## Subcommands

Put the library PDF/EPUB files anywhere under the books directory (subfolders are searched recursively; `_index/` itself is skipped).

| Subcommand | Positional arguments | Options | What it does |
|---|---|---|---|
| `scan` | — | — | Walks `*.pdf` and `*.epub`, records page count, size, and whether a text layer exists, preserves/reconciles OCR progress, writes `_index/manifest.json`. |
| `extract` | `book` | — | Extracts EPUB chapter text or PDF text layers **without OCR**. |
| `ocr` | `book` | `--pages SPEC` (default all), `--scale FLOAT` (default `2.0`), `--force`, `--threads N`, `--no-dml` | OCRs PDF pages one by one with per-page checkpoint resume. |
| `ocrall` | — | `--scale FLOAT` (default `2.0`), `--threads N`, `--no-dml` | Finds scanned PDFs with unfinished pages and OCRs them sequentially. |
| `find` | `keyword` | `--book SUBSTR`, `--limit N` (default `40`) | Searches `_index/*.txt` line by line and prints matching page numbers. |
| `stat` | — | — | Prints library size, OCR progress, rough token savings estimate, and `.txt` index size. |

For all commands above, `book` can be a filename (searched under the books directory), a path relative to the books directory, a path relative to the current working directory, or an absolute path. If a book cannot be found or an argument is invalid, the process exits with a non-zero status (exit code `2` for user-input errors, no `AssertionError` traceback).

### Command examples

```bash
# 1. Inventory the library
python scanbook.py --books-dir ./books scan

# 2. Fast path: extract text layer / EPUB text (zero OCR)
python scanbook.py --books-dir ./books extract mybook.epub
python scanbook.py --books-dir ./books extract text-layer-book.pdf

# 3. OCR a scanned PDF (first pages 1-20, then resume the rest later)
python scanbook.py --books-dir ./books ocr scanned.pdf --pages 1-20 --no-dml
python scanbook.py --books-dir ./books ocr scanned.pdf --no-dml

# 4. Batch OCR all scanned PDFs that still have unfinished pages
python scanbook.py --books-dir ./books ocrall --threads 2 --no-dml

# 5. Search and inspect progress
python scanbook.py --books-dir ./books find "mountain"
python scanbook.py --books-dir ./books find "mountain" --book mybook --limit 10
python scanbook.py --books-dir ./books stat
```

### Behavior details worth knowing

- **Page specs for `ocr --pages`**: 1-based. Accepts `all`, `1-20`, `5`, or comma-separated combinations like `1,3,5-8`. Page numbers outside `1..total_pages` in ranges are clamped; zero or negative pages and malformed specs are rejected with a non-zero exit. `--scale` is the render zoom factor passed to `Matrix(scale, scale)` before OCR.
- **`ocr` checkpoint resume**:
  - Saved records live in `<stem>.pages.jsonl`, keyed by **1-based** `"page"`. Completed pages in the requested range are skipped.
  - New page results are flushed to `.pages.jsonl` immediately after each page.
  - At the end of every `ocr` run (even when 0 pages remained to do), `.pages.jsonl` is compacted into a unique, page-sorted list and `<stem>.txt` plus `manifest.json` are rebuilt from it. Re-running `ocr` on an already-finished book does not duplicate pages and rebuilds missing `.txt` files.
  - `--force` discards all previously saved OCR pages for that book and starts a fresh `.pages.jsonl` (if combined with `--pages`, only that subset is rebuilt into the fresh index).
  - The OCR engine is initialized only when there are pages left to process.
- **`extract` page markers**:
  - PDF: `[[pN]]` uses the true 1-based PDF page number; pages with empty text are skipped, so page numbers never shift (e.g. text on pages 1 and 3 produces `[[p1]]` and `[[p3]]`).
  - EPUB: when `META-INF/container.xml` and the OPF package file are present and readable, chapters are read in **OPF `<spine>` reading order**. Otherwise it falls back to **lexicographically sorted HTML/XHTML filenames**. `[[pN]]` is then the 1-based sequence number of non-empty extracted sections (not a print-page number). `<script>` and `<style>` blocks are stripped, tags become line breaks, HTML entities such as `&amp;` and `&nbsp;` are decoded, and blank lines are collapsed.
  - Both `extract` and `ocr` write `<stem>.txt`; whichever runs last replaces that file's contents.
- **`ocrall` selection rule**: a PDF is selected when it has **0 text-layer pages among its first 20 sampled pages** and its completed OCR page count (from `.pages.jsonl`, falling back to `manifest.json`) is smaller than its total page count. PDFs with a partial text layer inside the first 20 pages are skipped; run `ocr` explicitly on those if needed.
- **`find` matching**: literal, case-sensitive substring search on each text line. Output lines look like:
  ```text
  mybook p2: beta mountain 2002
  ```
  followed by a summary line such as `1 match(es)` or `... (stopped at --limit 40)`. `--book SUBSTR` only searches index files whose `<stem>` contains `SUBSTR`. Searching an empty library returns 0 matches with exit code 0.

## Output layout and formats

```text
<books-dir>/
  _index/
    manifest.json
    <stem>.txt            # anchored full text
    <stem>.pages.jsonl    # one JSON record per OCR'd page (sorted by page, no duplicates)
  mybook.pdf
  mybook.epub
```

`<stem>` is the source filename stem (`Path.stem`, e.g. `mybook` for `mybook.pdf`).

### `<stem>.txt` format

```text

[[p1]]
page one OCR or extracted text ...

[[p2]]
page two OCR or extracted text ...
```

Each anchor sits on its own line in the form `[[p<1-based page or section number>]]`. `find` tracks the most recent anchor as it scans lines.

### `<stem>.pages.jsonl` format

One JSON object per line:

```json
{"page": 1, "chars": 10, "text": "RIVER 4826"}
```

### `manifest.json` fields

Top-level structure is a JSON object mapping `key` (the file stem) to a record:

| Field | Type | Meaning |
|---|---|---|
| `file` | string | Source file path relative to books-dir (POSIX `/` separators), or absolute path string if `ocr`/`extract` targeted a file outside books-dir. |
| `size_mb` | float | File size in MiB (`bytes / 1048576`), rounded to 2 decimals. |
| `pages` | int or null | Total PDF page count; `null` for EPUB. |
| `has_text_layer` | bool | Written by `scan`: for PDFs, `true` if at least 1 of the first 20 pages has non-empty text; for EPUB, `true`. Not written by `extract` alone. |
| `text_pages_sampled` | int or null | Written by `scan`: how many of the sampled first 20 PDF pages had non-empty text (`null` for EPUB). |
| `ocr_pages` | int | Number of pages completed by OCR (`0` default). |
| `ocr_chars` | int | Total characters in OCR'd text (`0` default). |
| `extract_pages` | int | Present after `extract`: number of non-empty PDF pages or EPUB sections extracted. |
| `extract_chars` | int | Present after `extract`: total characters extracted. |

## Python API

Importing the module does not touch any files or load OCR models. `main(argv)` returns an integer exit code and does not call `sys.exit` (only the `__main__` guard does):

```python
import scanbook

rc = scanbook.main(["scan", "--books-dir", "./my_books"])
rc = scanbook.main(["--books-dir", "./my_books", "find", "mountain", "--limit", "5"])
```

You can also call `cmd_scan`, `cmd_extract`, `cmd_ocr`, `cmd_ocrall`, `cmd_find`, `cmd_stat` directly with an `argparse.Namespace` carrying the fields documented in `build_parser()` plus `books_dir=Path(...).resolve()`.

## Limitations

- **File stems are index keys**: `book.pdf` in `sub1/` and `book.epub` or `sub2/book.pdf` share `<stem>` and overwrite the same `<stem>.txt` and `<stem>.pages.jsonl`. Keep book stems unique in a library.
- **20-page sampling**: `has_text_layer` and `ocrall` only sample the first 20 pages. A PDF with a cover-only image prefix of more than 20 pages before any text layer is treated as scanned.
- **`scan` merges non-destructively**: deleting a source book does not remove its entry from `manifest.json` or delete its `.txt` files.
- **OCR accuracy**: depends on scan resolution and font. RapidOCR's bundled models can confuse similar glyphs (for example `O` vs `0` in some bold fonts), so searching distinctive numbers or uncommon phrases is often more reliable than single common words. OCR works best on printed text; complex vertical typesetting, formulas, and handwritten notes may transcribe imperfectly.

## Running tests

```bash
python -B -m unittest discover -s tests -v
```

The suite has 9 tests using Python's built-in `unittest` (PyMuPDF and Pillow are used to generate PDF/EPUB/image fixtures on the fly):

- 7 non-OCR tests run unconditionally (never skipped): text-layer `extract` + `find`, EPUB spine order and filename-sort fallback, `scan` + `stat` + `has_text_layer`, `--books-dir` positions / `SCANBOOK_BOOKS_DIR` / default `./books`, non-zero error codes on missing books and invalid `--pages`, and repository hygiene checks (no BOM, zero CR bytes, no `__pycache__`/`.pyc`, no banned strings).
- 2 real RapidOCR end-to-end tests are marked with `@unittest.skipUnless(importlib.util.find_spec("rapidocr_onnxruntime"), "rapidocr_onnxruntime not installed")`. If `rapidocr-onnxruntime` is absent, **only those 2 tests skip**. When installed (as in the default `requirements.txt`), they run real CPU OCR (`--no-dml`, never mocked):
  - Render two pure-image PDF pages (`RIVER 4826` and `BOOK 7391`), assert the PDF has an empty text layer, OCR page 1 only (`--pages 1-1`), then resume with full `ocr` and assert `.pages.jsonl` has exactly 2 non-duplicate page records and `manifest.json` reports `ocr_pages == 2`.
  - Run `find 4826` and assert it hits `p1` only, and `find 7391` and assert it hits `p2` only.
  - Build two 1-page scanned PDFs plus one text-layer PDF, run `ocrall --threads 2 --no-dml`, verify both scanned books are indexed with recognized keywords while the text-layer PDF is skipped, and verify a second `ocrall` finds nothing pending.

Every test builds its own library inside `tempfile.TemporaryDirectory()` and invokes `scanbook.py` in a subprocess with `-B` and `PYTHONDONTWRITEBYTECODE=1`. All temporary files and open PDF handles are cleaned up on teardown.

## CI (GitHub Actions)

The workflow file is stored at **`ci/test.yml`** instead of `.github/workflows/test.yml` so it can be pushed with a token that lacks the `workflow` scope.

To enable CI on GitHub, copy or move it into place:

```bash
mkdir -p .github/workflows
cp ci/test.yml .github/workflows/test.yml
```

The workflow runs on `ubuntu-latest` with Python `3.10` and `3.12`, installs `pymupdf rapidocr-onnxruntime pillow`, and executes `python -B -m unittest discover -s tests`. On Linux CI, RapidOCR runs real CPU inference (fonts come from DejaVu / Liberation / Pillow default fallback), so the 2 OCR tests run rather than skip there too.

## Copyright and compliance

This tool is intended for processing documents that you legally own or are authorized to process. It does not bypass DRM, paywalls, login requirements, or any other access controls. Respect copyright law and the license terms of the books and publishers in your collection. Third-party OCR models and runtime libraries are subject to their own licenses.

## License

MIT License, Copyright (c) 2027 kimfirefly. See [LICENSE](LICENSE).

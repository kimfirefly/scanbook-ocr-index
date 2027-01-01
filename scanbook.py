#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""scanbook-ocr-index: local, page-addressable text index for PDF and EPUB books.

Six subcommands:
  scan     Inventory PDF/EPUB files in the books directory -> _index/manifest.json
  extract  Extract existing PDF text layers or EPUB text without OCR
  ocr      OCR a PDF (resumable per page, page anchors [[pN]])
  ocrall   OCR all scanned PDFs that have unfinished pages
  find     Search indexed .txt files and report page numbers
  stat     Show OCR progress and index size

Books directory resolution:
  --books-dir DIR (before or after the subcommand) > SCANBOOK_BOOKS_DIR env > ./books
Index directory: <books-dir>/_index/
No network calls, no API keys. OCR models run locally via rapidocr-onnxruntime.
"""
from __future__ import annotations

import argparse
import json
import os
import posixpath
import re
import sys
import time
import zipfile
from html import unescape
from pathlib import Path
from urllib.parse import unquote
from xml.etree import ElementTree

TEXT_SUFFIXES = {".pdf", ".epub"}
INDEX_DIRNAME = "_index"
MANIFEST_NAME = "manifest.json"
ENV_BOOKS_DIR = "SCANBOOK_BOOKS_DIR"
DEFAULT_BOOKS_DIR = "books"
SAMPLE_PAGES = 20
PAGE_MARK_RE = re.compile(r"^\[\[p(\d+)\]\]$")


# ── paths & manifest helpers ────────────────────────────────────────────────

def extract_books_dir_arg(argv):
    """Pull --books-dir (or --books-dir=...) out of argv so position does not matter."""
    remaining = []
    value = None
    i = 0
    while i < len(argv):
        tok = argv[i]
        if tok == "--books-dir":
            if i + 1 >= len(argv):
                raise ValueError("--books-dir requires a directory argument")
            value = argv[i + 1]
            i += 2
            continue
        if tok.startswith("--books-dir="):
            value = tok.split("=", 1)[1]
            if not value:
                raise ValueError("--books-dir requires a non-empty directory")
            i += 1
            continue
        remaining.append(tok)
        i += 1
    return remaining, value


def resolve_books_dir(cli_value=None) -> Path:
    raw = cli_value or os.environ.get(ENV_BOOKS_DIR) or DEFAULT_BOOKS_DIR
    return Path(raw).expanduser().resolve()


def index_dir(books_dir: Path) -> Path:
    return books_dir / INDEX_DIRNAME


def manifest_path(books_dir: Path) -> Path:
    return index_dir(books_dir) / MANIFEST_NAME


def write_text_lf(path: Path, text: str) -> None:
    with path.open("w", encoding="utf-8", newline="\n") as fh:
        fh.write(text)


def load_manifest(books_dir: Path) -> dict:
    mp = manifest_path(books_dir)
    if mp.exists():
        return json.loads(mp.read_text(encoding="utf-8"))
    return {}


def save_manifest(books_dir: Path, m: dict) -> None:
    idir = index_dir(books_dir)
    idir.mkdir(parents=True, exist_ok=True)
    target = manifest_path(books_dir)
    tmp = idir / (MANIFEST_NAME + ".tmp")
    write_text_lf(tmp, json.dumps(m, ensure_ascii=False, indent=2, sort_keys=True) + "\n")
    os.replace(tmp, target)


def is_index_path(path: Path, books_dir: Path) -> bool:
    try:
        rel = path.resolve().relative_to(books_dir.resolve())
    except ValueError:
        return False
    return INDEX_DIRNAME in rel.parts


def book_key(p: Path) -> str:
    return p.stem


def resolve_book(books_dir: Path, name: str) -> Path:
    p = Path(name).expanduser()
    if p.is_absolute():
        if p.is_file():
            return p.resolve()
        raise ValueError(f"book not found: {name}")
    local_cand = books_dir / p
    if local_cand.is_file():
        return local_cand.resolve()
    if p.is_file():
        return p.resolve()
    matches = [
        c for c in sorted(books_dir.rglob(name))
        if c.is_file() and not is_index_path(c, books_dir)
    ] if books_dir.exists() else []
    if matches:
        return matches[0].resolve()
    raise ValueError(f"book not found in {books_dir}: {name}")


def parse_pages(spec, total: int) -> list[int]:
    """Return 0-based page indices for '1-3,5' style specs, or all pages when omitted/'all'."""
    if not spec or str(spec).lower() == "all":
        return list(range(total))
    out = []
    for raw_part in str(spec).split(","):
        part = raw_part.strip()
        if not part:
            raise ValueError(f"invalid --pages spec: {spec!r}")
        if "-" in part:
            bits = part.split("-")
            if len(bits) != 2:
                raise ValueError(f"invalid --pages range: {part!r}")
            try:
                a, b = int(bits[0]), int(bits[1])
            except ValueError as exc:
                raise ValueError(f"invalid --pages range: {part!r}") from exc
            if a < 1 or b < a:
                raise ValueError(f"invalid --pages range: {part!r} (use 1-based ascending pages)")
            out.extend(range(a - 1, min(b, total)))
        else:
            try:
                a = int(part)
            except ValueError as exc:
                raise ValueError(f"invalid --pages page: {part!r}") from exc
            if a < 1:
                raise ValueError(f"--pages must be 1-based: {part!r}")
            out.append(a - 1)
    return list(dict.fromkeys(p for p in out if 0 <= p < total))


def pages_jsonl_path(books_dir: Path, key: str) -> Path:
    return index_dir(books_dir) / f"{key}.pages.jsonl"


def load_done_pages(jsonl_path: Path) -> dict[int, dict]:
    """Load OCR records keyed by 1-based page number (last record for a page wins)."""
    done: dict[int, dict] = {}
    if jsonl_path.exists():
        for line in jsonl_path.read_text(encoding="utf-8").splitlines():
            if not line.strip():
                continue
            rec = json.loads(line)
            pno = rec.get("page")
            if isinstance(pno, int) and pno >= 1:
                done[pno] = rec
    return done


def write_page_outputs(jsonl_path: Path, txt_path: Path, done: dict[int, dict]) -> tuple[int, int]:
    """Write compacted per-page JSONL and anchored full text in page order. Returns (pages, chars)."""
    ordered = [done[k] for k in sorted(done)]
    jsonl_path.parent.mkdir(parents=True, exist_ok=True)
    write_text_lf(
        jsonl_path,
        "".join(json.dumps(r, ensure_ascii=False) + "\n" for r in ordered),
    )
    chunks = []
    total_chars = 0
    for rec in ordered:
        text = rec.get("text", "")
        chunks.append(f"\n[[p{rec['page']}]]\n{text}\n")
        total_chars += len(text)
    write_text_lf(txt_path, "".join(chunks))
    return len(ordered), total_chars


# ── scan ────────────────────────────────────────────────────────────────────

def probe_pdf(path: Path) -> tuple[int, int]:
    import pymupdf
    doc = pymupdf.open(str(path))
    try:
        n = doc.page_count
        probe = min(n, SAMPLE_PAGES)
        text_pages = sum(1 for i in range(probe) if doc[i].get_text().strip())
    finally:
        doc.close()
    return n, text_pages


def cmd_scan(args):
    books_dir: Path = args.books_dir
    books_dir.mkdir(parents=True, exist_ok=True)
    m = load_manifest(books_dir)
    found = 0
    for p in sorted(books_dir.rglob("*")):
        if not p.is_file() or p.suffix.lower() not in TEXT_SUFFIXES:
            continue
        if is_index_path(p, books_dir):
            continue
        found += 1
        key = book_key(p)
        rel = p.relative_to(books_dir).as_posix()
        rec = m.get(key, {})
        if p.suffix.lower() == ".pdf":
            n, text_pages = probe_pdf(p)
            has_text_layer = text_pages > 0
        else:
            n, text_pages = None, None
            has_text_layer = True
        rec.update({
            "file": rel,
            "size_mb": round(p.stat().st_size / 1048576, 2),
            "pages": n,
            "has_text_layer": has_text_layer,
            "text_pages_sampled": text_pages,
        })
        jsonl_path = pages_jsonl_path(books_dir, key)
        if jsonl_path.exists():
            done = load_done_pages(jsonl_path)
            rec["ocr_pages"] = len(done)
            rec["ocr_chars"] = sum(len(r.get("text", "")) for r in done.values())
        else:
            rec.setdefault("ocr_pages", 0)
            rec.setdefault("ocr_chars", 0)
        m[key] = rec
        label = "text layer" if has_text_layer else ("epub text" if text_pages is None else "scanned")
        print(
            f"  {key[:36]:36s} {str(n) if n is not None else '-':>5s} pages "
            f"{rec['size_mb']:8.2f} MB  {label:11s} OCR {rec['ocr_pages']}/{n if n is not None else '-'}"
        )
    save_manifest(books_dir, m)
    print(f"Scanned {found} book(s); manifest -> {manifest_path(books_dir)}")
    return 0


# ── ocr ─────────────────────────────────────────────────────────────────────

def _make_engine(threads=None, no_dml=False):
    """Create a local RapidOCR engine. Prefers DirectML when available unless no_dml=True.

    DirectML requires onnxruntime-directml (DX12, no CUDA needed). Falls back to CPU.
    """
    if threads:
        os.environ["OMP_NUM_THREADS"] = str(threads)
        os.environ["ORT_NUM_THREADS"] = str(threads)
    from rapidocr_onnxruntime import RapidOCR

    if no_dml:
        print("  [OCR] engine: CPU (--no-dml)")
        return RapidOCR()
    try:
        import onnxruntime as ort
        providers = ort.get_available_providers()
        if "DmlExecutionProvider" in providers:
            try:
                eng = RapidOCR(det_use_dml=True, cls_use_dml=True, rec_use_dml=True)
                print(f"  [OCR] engine: DirectML (GPU); providers={providers}")
                return eng
            except Exception as exc:
                print(f"  [OCR] DirectML session failed ({exc}); falling back to CPU")
        else:
            print(f"  [OCR] DmlExecutionProvider not found; using CPU (providers={providers})")
    except Exception as exc:
        print(f"  [OCR] DirectML check failed ({exc}); using CPU")
    return RapidOCR()


def cmd_ocr(args):
    import numpy as np
    import pymupdf

    books_dir: Path = args.books_dir
    path = resolve_book(books_dir, args.book)
    if path.suffix.lower() != ".pdf":
        raise ValueError(f"ocr expects a PDF file (use extract for EPUB): {path.name}")
    key = book_key(path)
    idir = index_dir(books_dir)
    idir.mkdir(parents=True, exist_ok=True)
    jsonl_path = pages_jsonl_path(books_dir, key)
    txt_path = idir / f"{key}.txt"

    done = {} if args.force else load_done_pages(jsonl_path)
    doc = pymupdf.open(str(path))
    try:
        total_pages = doc.page_count
        done = {pg: r for pg, r in done.items() if 1 <= pg <= total_pages}
        req = parse_pages(args.pages, total_pages)
        todo = [p for p in req if (p + 1) not in done]
        print(f"{key}: {total_pages} pages; {len(todo)} to OCR ({len(done)} already done)")
        if todo:
            engine = _make_engine(getattr(args, "threads", None), getattr(args, "no_dml", False))
            t0 = time.time()
            mode = "w" if args.force else "a"
            with jsonl_path.open(mode, encoding="utf-8", newline="\n") as fh:
                for n, pno in enumerate(todo, 1):
                    pix = doc[pno].get_pixmap(matrix=pymupdf.Matrix(args.scale, args.scale))
                    img = np.frombuffer(pix.samples, dtype=np.uint8).reshape(pix.height, pix.width, pix.n)
                    if pix.n >= 3:
                        img = img[:, :, 2::-1]
                    res, _ = engine(img)
                    text = "\n".join(x[1] for x in res) if res else ""
                    rec = {"page": pno + 1, "chars": len(text), "text": text}
                    done[pno + 1] = rec
                    fh.write(json.dumps(rec, ensure_ascii=False) + "\n")
                    fh.flush()
                    if n % 10 == 0 or n == len(todo):
                        el = time.time() - t0
                        print(
                            f"  {n}/{len(todo)} pages  {n / max(el, 0.1):.2f} pages/s  "
                            f"elapsed {el:.0f}s  current page {len(text)} chars"
                        )
    finally:
        doc.close()

    n_pages, total_chars = write_page_outputs(jsonl_path, txt_path, done)
    m = load_manifest(books_dir)
    entry = m.setdefault(key, {})
    try:
        rel_file = path.relative_to(books_dir).as_posix()
    except ValueError:
        rel_file = str(path)
    entry.update({
        "file": rel_file,
        "size_mb": round(path.stat().st_size / 1048576, 2),
        "pages": total_pages,
        "ocr_pages": n_pages,
        "ocr_chars": total_chars,
    })
    save_manifest(books_dir, m)
    print(f"  Full text -> {txt_path} ({n_pages} pages / {total_chars} chars)")
    return 0


# ── ocrall ──────────────────────────────────────────────────────────────────

def cmd_ocrall(args):
    books_dir: Path = args.books_dir
    m = load_manifest(books_dir)
    todo = []
    for p in sorted(books_dir.rglob("*.pdf")):
        if is_index_path(p, books_dir):
            continue
        n, text_pages = probe_pdf(p)
        done_count = len(load_done_pages(pages_jsonl_path(books_dir, book_key(p))))
        if done_count == 0:
            done_count = m.get(book_key(p), {}).get("ocr_pages", 0) or 0
        if text_pages == 0 and done_count < n:
            todo.append((p, n, done_count))
    if not todo:
        print("No scanned PDFs pending OCR.")
        return 0
    total = sum(n - d for _, n, d in todo)
    print(f"Pending OCR: {len(todo)} book(s) / {total} page(s)")
    for p, n, done in todo:
        print(f"\n>>> {book_key(p)} ({n} pages, {done} already done)")
        ns = argparse.Namespace(
            book=str(p),
            pages=None,
            scale=args.scale,
            force=False,
            threads=getattr(args, "threads", None),
            no_dml=getattr(args, "no_dml", False),
            books_dir=books_dir,
        )
        cmd_ocr(ns)
    return 0


# ── extract ─────────────────────────────────────────────────────────────────

def _epub_spine_names(z: zipfile.ZipFile) -> list[str]:
    """Return HTML document paths in OPF spine order, or [] if OPF metadata is unavailable."""
    try:
        container = ElementTree.fromstring(z.read("META-INF/container.xml"))
        rootfile = container.find(".//{*}rootfile")
        if rootfile is None or not rootfile.get("full-path"):
            return []
        opf_path = rootfile.get("full-path").lstrip("/")
        opf_dir = posixpath.dirname(opf_path)
        opf = ElementTree.fromstring(z.read(opf_path))
        items = {}
        for item in opf.findall(".//{*}manifest/{*}item"):
            item_id = item.get("id")
            href = item.get("href")
            media = (item.get("media-type") or "").lower()
            if not item_id or not href:
                continue
            clean_href = unquote(href.split("#", 1)[0]).lstrip("/")
            full = posixpath.normpath(posixpath.join(opf_dir, clean_href))
            if "html" in media or full.lower().endswith((".xhtml", ".html", ".htm")):
                items[item_id] = full
        ordered = []
        for ref in opf.findall(".//{*}spine/{*}itemref"):
            href = items.get(ref.get("idref"))
            if href and href not in ordered and href in z.namelist():
                ordered.append(href)
        return ordered
    except (KeyError, ElementTree.ParseError, ValueError):
        return []


def _html_to_text(raw_html: str) -> str:
    body = re.sub(r"(?is)<(script|style)\b.*?</\1\s*>", " ", raw_html)
    text = re.sub(r"(?s)<[^>]+>", "\n", body)
    text = unescape(text)
    lines = [" ".join(ln.split()) for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)


def cmd_extract(args):
    books_dir: Path = args.books_dir
    path = resolve_book(books_dir, args.book)
    key = book_key(path)
    idir = index_dir(books_dir)
    idir.mkdir(parents=True, exist_ok=True)
    txt_path = idir / f"{key}.txt"
    parts: list[tuple[int, str]] = []

    if path.suffix.lower() == ".epub":
        with zipfile.ZipFile(path) as z:
            names = _epub_spine_names(z)
            if not names:
                names = sorted(
                    n for n in z.namelist()
                    if n.lower().endswith((".xhtml", ".html", ".htm"))
                )
            for name in names:
                raw = z.read(name).decode("utf-8", "ignore")
                text = _html_to_text(raw)
                if text:
                    parts.append((len(parts) + 1, text))
    elif path.suffix.lower() == ".pdf":
        import pymupdf
        doc = pymupdf.open(str(path))
        try:
            for i in range(doc.page_count):
                t = doc[i].get_text().strip()
                if t:
                    parts.append((i + 1, t))
        finally:
            doc.close()
    else:
        raise ValueError(f"extract supports .pdf and .epub files only: {path.name}")

    if not parts:
        print(
            f'  [hint] "{key}" has no extractable text; use OCR instead: '
            f'scanbook.py --books-dir "{books_dir}" ocr "{path.name}"'
        )
        return 0

    write_text_lf(txt_path, "".join(f"\n[[p{i}]]\n{t}\n" for i, t in parts))
    chars = sum(len(t) for _, t in parts)
    m = load_manifest(books_dir)
    entry = m.setdefault(key, {})
    try:
        rel_file = path.relative_to(books_dir).as_posix()
    except ValueError:
        rel_file = str(path)
    entry.update({
        "file": rel_file,
        "size_mb": round(path.stat().st_size / 1048576, 2),
        "extract_pages": len(parts),
        "extract_chars": chars,
    })
    save_manifest(books_dir, m)
    print(f"  Extracted {key}: {len(parts)} section(s), {chars} chars -> {txt_path.name} (no OCR)")
    return 0


# ── find & stat ─────────────────────────────────────────────────────────────

def cmd_find(args):
    idir = index_dir(args.books_dir)
    hits = 0
    if idir.is_dir():
        for txt in sorted(idir.glob("*.txt")):
            if args.book and args.book not in txt.stem:
                continue
            cur_page = "?"
            for line in txt.read_text(encoding="utf-8").splitlines():
                if line.startswith("[[p") and line.endswith("]]"):
                    cur_page = line[3:-2]
                    continue
                if args.keyword in line:
                    hits += 1
                    print(f"{txt.stem} p{cur_page}: {line.strip()[:160]}")
                    if hits >= args.limit:
                        print(f"... (stopped at --limit {args.limit})")
                        return 0
    print(f"{hits} match(es)")
    return 0


def cmd_stat(args):
    idir = index_dir(args.books_dir)
    m = load_manifest(args.books_dir)
    tot_pages = sum(r.get("pages") or 0 for r in m.values())
    ocr_pages = sum(r.get("ocr_pages") or 0 for r in m.values())
    ocr_chars = sum(r.get("ocr_chars") or 0 for r in m.values())
    txt_bytes = sum(f.stat().st_size for f in idir.glob("*.txt")) if idir.is_dir() else 0
    print(f"Library: {len(m)} book(s) / {tot_pages} pages")
    print(f"OCR done: {ocr_pages} pages ({100.0 * ocr_pages / max(tot_pages, 1):.1f}%) / {ocr_chars} chars")
    print(f"Rough image-reading tokens avoided (~1200 tokens/page image): ~{ocr_pages * 1200 / 1e6:.2f}M")
    print(f"Indexed .txt size: {txt_bytes / 1048576:.2f} MB")
    return 0


# ── CLI ─────────────────────────────────────────────────────────────────────

def build_parser() -> argparse.ArgumentParser:
    epilog = (
        "Book directory options (work both before and after the subcommand):\n"
        "  --books-dir DIR         Books root directory (index stored in DIR/_index/)\n"
        "  SCANBOOK_BOOKS_DIR env  Fallback books root when --books-dir is omitted\n"
        "  Default books root: ./books (relative to the current working directory)\n"
    )
    ap = argparse.ArgumentParser(
        prog="scanbook.py",
        description="Local OCR / text extraction and page-level search for PDF and EPUB books.",
        epilog=epilog,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    sub = ap.add_subparsers(dest="cmd", required=True)

    s = sub.add_parser("scan", help="Inventory PDF/EPUB files into _index/manifest.json")
    s.set_defaults(func=cmd_scan)

    o = sub.add_parser("ocr", help="OCR a PDF with per-page resume (output anchors [[pN]])")
    o.add_argument("book", help="PDF filename (searched under books-dir) or path")
    o.add_argument("--pages", default=None, help="1-based page spec like '1-20' or '1,3,5-8' (default: all)")
    o.add_argument("--scale", type=float, default=2.0, help="Render zoom factor (default: 2.0)")
    o.add_argument("--force", action="store_true", help="Ignore previously saved OCR pages and redo")
    o.add_argument("--threads", type=int, default=None, help="Set OMP/ORT CPU thread env vars for OCR")
    o.add_argument("--no-dml", action="store_true", help="Force CPU OCR and skip DirectML probing")
    o.set_defaults(func=cmd_ocr)

    oa = sub.add_parser("ocrall", help="OCR all scanned PDFs that still have unfinished pages")
    oa.add_argument("--scale", type=float, default=2.0, help="Render zoom factor (default: 2.0)")
    oa.add_argument("--threads", type=int, default=None, help="CPU thread limit hint for OCR")
    oa.add_argument("--no-dml", action="store_true", help="Force CPU OCR and skip DirectML probing")
    oa.set_defaults(func=cmd_ocrall)

    e = sub.add_parser("extract", help="Extract EPUB chapters or PDF text layers without OCR")
    e.add_argument("book", help="EPUB/PDF filename (searched under books-dir) or path")
    e.set_defaults(func=cmd_extract)

    f = sub.add_parser("find", help="Search indexed .txt files and print matching page anchors")
    f.add_argument("keyword", help="Literal substring to search (case-sensitive)")
    f.add_argument("--book", default=None, help="Only search books whose name contains this substring")
    f.add_argument("--limit", type=int, default=40, help="Max matching lines to print (default: 40)")
    f.set_defaults(func=cmd_find)

    st = sub.add_parser("stat", help="Show library size, OCR progress, and index size")
    st.set_defaults(func=cmd_stat)
    return ap


def main(argv=None) -> int:
    raw = list(sys.argv[1:] if argv is None else argv)
    try:
        rest, books_dir_arg = extract_books_dir_arg(raw)
    except ValueError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    args = build_parser().parse_args(rest)
    args.books_dir = resolve_books_dir(books_dir_arg)
    try:
        return int(args.func(args) or 0)
    except (ValueError, FileNotFoundError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        print("interrupted", file=sys.stderr)
        return 130
    except Exception as exc:
        print(f"error: {type(exc).__name__}: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    sys.exit(main())

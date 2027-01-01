# -*- coding: utf-8 -*-
"""Offline end-to-end tests for scanbook.py.

Every test builds its own library inside tempfile.TemporaryDirectory() and invokes
the CLI through a subprocess with bytecode writing disabled. OCR tests skip cleanly
only when rapidocr-onnxruntime is not installed, and always use --no-dml (CPU) so they
behave identically on CI runners and GPU machines.
"""
from __future__ import annotations

import importlib.util
import json
import os
import subprocess
import sys
import tempfile
import unittest
import zipfile
from pathlib import Path

import pymupdf
from PIL import Image, ImageDraw, ImageFont

REPO_ROOT = Path(__file__).resolve().parents[1]
SCRIPT = REPO_ROOT / "scanbook.py"
HAS_RAPIDOCR = importlib.util.find_spec("rapidocr_onnxruntime") is not None
OCR_SKIP_REASON = "rapidocr_onnxruntime not installed"


def load_font(size: int = 72):
    windir = os.environ.get("WINDIR") or "C:/Windows"
    candidates = [
        Path(windir) / "Fonts" / "arialbd.ttf",
        Path(windir) / "Fonts" / "arial.ttf",
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf"),
        Path("/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        Path("/usr/share/fonts/truetype/liberation/LiberationSans-Bold.ttf"),
    ]
    for candidate in candidates:
        if candidate.is_file():
            return ImageFont.truetype(str(candidate), size)
    try:
        return ImageFont.load_default(size=size)
    except TypeError:
        return ImageFont.load_default()


def make_text_pdf(path: Path, page_texts: list[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        for text in page_texts:
            page = doc.new_page(width=595, height=842)
            page.insert_text((60, 120), text, fontsize=20)
        doc.save(str(path))
    finally:
        doc.close()


def render_text_png(png_path: Path, text: str, size: int = 72) -> None:
    png_path.parent.mkdir(parents=True, exist_ok=True)
    img = Image.new("RGB", (1200, 800), "white")
    ImageDraw.Draw(img).text((80, 340), text, fill="black", font=load_font(size))
    img.save(png_path)


def make_scanned_pdf(path: Path, texts: list[str], work_dir: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        for idx, text in enumerate(texts):
            png = work_dir / f"{path.stem}_p{idx + 1}.png"
            render_text_png(png, text)
            page = doc.new_page(width=1200, height=800)
            page.insert_image(page.rect, filename=str(png))
        doc.save(str(path))
    finally:
        doc.close()


def make_shapes_pdf(path: Path, pages: int) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    doc = pymupdf.open()
    try:
        for i in range(pages):
            img = Image.new("RGB", (600, 800), "white")
            draw = ImageDraw.Draw(img)
            for k in range(12):
                x = 20 + k * 45
                draw.rectangle((x, 80 + i * 10, x + 25, 700), fill=(20 * k, 40, 90))
            png = path.parent / f"{path.stem}_{i + 1}.png"
            img.save(png)
            page = doc.new_page(width=600, height=800)
            page.insert_image(page.rect, filename=str(png))
            png.unlink()
        doc.save(str(path))
    finally:
        doc.close()


class ScanbookCLITestCase(unittest.TestCase):
    def setUp(self):
        self._tmp_ctx = tempfile.TemporaryDirectory(prefix="scanbook_test_")
        self.tmp = Path(self._tmp_ctx.name)
        self.books = self.tmp / "library"
        self.src = self.tmp / "src"
        self.cwd = self.tmp / "cwd"
        for d in (self.books, self.src, self.cwd):
            d.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        self._tmp_ctx.cleanup()

    def run_cli(self, *args, books_dir=None, position="before", env_extra=None, cwd=None):
        cmd = [sys.executable, "-B", str(SCRIPT)]
        bd_value = None
        if books_dir is not None:
            bd_value = str(books_dir)
        if bd_value is not None and position == "before":
            cmd += ["--books-dir", bd_value]
        cmd += [str(a) for a in args]
        if bd_value is not None and position == "after":
            cmd += ["--books-dir", bd_value]
        elif bd_value is not None and position == "equals":
            cmd.append(f"--books-dir={bd_value}")

        env = os.environ.copy()
        env["PYTHONDONTWRITEBYTECODE"] = "1"
        env.pop("SCANBOOK_BOOKS_DIR", None)
        if env_extra:
            env.update(env_extra)
        proc = subprocess.run(
            cmd,
            cwd=str(cwd or self.cwd),
            env=env,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=300,
        )
        return proc

    def ok(self, proc):
        self.assertEqual(
            proc.returncode,
            0,
            msg=f"CLI failed ({proc.returncode})\nSTDOUT:\n{proc.stdout}\nSTDERR:\n{proc.stderr}",
        )
        return proc.stdout

    def read_pages_jsonl(self, key: str):
        p = self.books / "_index" / f"{key}.pages.jsonl"
        return [json.loads(line) for line in p.read_text(encoding="utf-8").splitlines() if line.strip()]

    def read_manifest(self):
        return json.loads((self.books / "_index" / "manifest.json").read_text(encoding="utf-8"))

    @staticmethod
    def match_lines(stdout: str):
        return [ln for ln in stdout.splitlines() if " p" in ln and ":" in ln and not ln.startswith("...")]

    # ── 1. text-layer PDF extract + find (never skipped) ─────────────────────

    def test_extract_text_pdf_and_find(self):
        pdf = self.books / "textbook.pdf"
        make_text_pdf(pdf, ["alpha river 1001", "beta mountain 2002", "gamma valley 3003"])

        out = self.ok(self.run_cli("extract", "textbook.pdf", books_dir=self.books, position="before"))
        self.assertIn("3 section(s)", out)
        txt = (self.books / "_index" / "textbook.txt").read_text(encoding="utf-8")
        for marker, phrase in (("[[p1]]", "alpha river 1001"), ("[[p2]]", "beta mountain 2002"), ("[[p3]]", "gamma valley 3003")):
            self.assertIn(marker, txt)
            self.assertIn(phrase, txt)
        self.assertLess(txt.index("alpha river 1001"), txt.index("beta mountain 2002"))
        self.assertLess(txt.index("beta mountain 2002"), txt.index("gamma valley 3003"))
        self.assertFalse((self.books / "_索引").exists())

        m = self.read_manifest()
        self.assertEqual(m["textbook"]["extract_pages"], 3)
        self.assertEqual(m["textbook"]["file"], "textbook.pdf")

        found = self.ok(self.run_cli("find", "mountain", books_dir=self.books, position="after"))
        lines = self.match_lines(found)
        self.assertEqual(len(lines), 1, found)
        self.assertIn("textbook p2:", lines[0])
        self.assertIn("beta mountain 2002", lines[0])
        self.assertIn("1 match(es)", found)

        miss = self.ok(self.run_cli("find", "nonexistentword", books_dir=self.books))
        self.assertEqual(self.match_lines(miss), [])
        self.assertIn("0 match(es)", miss)

    # ── 2. EPUB extract: spine order and filename-sort fallback ──────────────

    def _write_epub(self, path: Path, with_container: bool = True):
        path.parent.mkdir(parents=True, exist_ok=True)
        # Filename alphabetical order is chapter_a then chapter_b, opposite of spine below.
        ch_b = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>One</title>'
            "<style>.x { color: red; }</style></head><body>"
            "<script>var secretToken = 123;</script>"
            "<h1>Opening Chapter Zebra</h1><p>Alpha &amp; Beta text.</p></body></html>"
        )
        ch_a = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<html xmlns="http://www.w3.org/1999/xhtml"><head><title>Two</title></head>'
            "<body><h1>Closing Chapter Apple</h1><p>Gamma Delta text.</p></body></html>"
        )
        opf = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="id">'
            '<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">'
            '<dc:identifier id="id">test-epub</dc:identifier></metadata>'
            "<manifest>"
            '<item id="ch_a" href="chapter_a.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch_b" href="chapter_b.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ncx" href="toc.ncx" media-type="application/x-dtbncx+xml"/>'
            "</manifest>"
            '<spine toc="ncx"><itemref idref="ch_b"/><itemref idref="ch_a"/></spine>'
            "</package>"
        )
        container = (
            '<?xml version="1.0" encoding="utf-8"?>'
            '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
            '<rootfiles><rootfile full-path="OEBPS/content.opf" '
            'media-type="application/oebps-package+xml"/></rootfiles></container>'
        )
        with zipfile.ZipFile(path, "w") as z:
            z.writestr("mimetype", "application/epub+zip", compress_type=zipfile.ZIP_STORED)
            if with_container:
                z.writestr("META-INF/container.xml", container)
            z.writestr("OEBPS/content.opf", opf)
            z.writestr("OEBPS/chapter_a.xhtml", ch_a)
            z.writestr("OEBPS/chapter_b.xhtml", ch_b)

    def test_extract_epub_spine_order(self):
        epub = self.books / "novel.epub"
        self._write_epub(epub, with_container=True)
        out = self.ok(self.run_cli("extract", "novel.epub", books_dir=self.books, position="after"))
        self.assertIn("2 section(s)", out)
        txt = (self.books / "_index" / "novel.txt").read_text(encoding="utf-8")
        self.assertIn("[[p1]]", txt)
        self.assertIn("[[p2]]", txt)
        # OPF spine puts chapter_b (Opening Chapter Zebra) before chapter_a (Closing Chapter Apple).
        self.assertIn("Opening Chapter Zebra", txt)
        self.assertIn("Closing Chapter Apple", txt)
        self.assertLess(txt.index("Opening Chapter Zebra"), txt.index("Closing Chapter Apple"))
        self.assertIn("Alpha & Beta text.", txt)
        self.assertNotIn("secretToken", txt)
        self.assertNotIn("color: red", txt)

        found = self.ok(self.run_cli("find", "Gamma Delta", books_dir=self.books, position="before"))
        self.assertIn("novel p2:", found)

    def test_extract_epub_filename_fallback_without_container(self):
        epub = self.books / "fallback.epub"
        self._write_epub(epub, with_container=False)
        self.ok(self.run_cli("extract", "fallback.epub", books_dir=self.books))
        txt = (self.books / "_index" / "fallback.txt").read_text(encoding="utf-8")
        # Without container.xml the tool falls back to sorted HTML filenames: chapter_a then chapter_b.
        self.assertLess(txt.index("Closing Chapter Apple"), txt.index("Opening Chapter Zebra"))

    # ── 3. scan + stat + has_text_layer ──────────────────────────────────────

    def test_scan_manifest_and_stat(self):
        make_text_pdf(self.books / "with_text.pdf", ["page one words", "page two words"])
        make_shapes_pdf(self.books / "sub" / "scanned_shapes.pdf", pages=3)

        doc = pymupdf.open(str(self.books / "sub" / "scanned_shapes.pdf"))
        try:
            self.assertTrue(all(pg.get_text().strip() == "" for pg in doc))
        finally:
            doc.close()

        out = self.ok(self.run_cli("scan", books_dir=self.books))
        self.assertIn("Scanned 2 book(s)", out)
        self.assertTrue((self.books / "_index" / "manifest.json").is_file())
        self.assertFalse((self.books / "_index" / "manifest.json.bak").exists())

        m = self.read_manifest()
        self.assertEqual(len(m), 2)
        self.assertEqual(m["with_text"]["pages"], 2)
        self.assertIs(m["with_text"]["has_text_layer"], True)
        self.assertEqual(m["scanned_shapes"]["pages"], 3)
        self.assertIs(m["scanned_shapes"]["has_text_layer"], False)
        self.assertEqual(m["scanned_shapes"]["file"], "sub/scanned_shapes.pdf")
        self.assertEqual(m["with_text"]["ocr_pages"], 0)

        stat_out = self.ok(self.run_cli("stat", books_dir=self.books, position="after"))
        self.assertIn("2 book(s)", stat_out)
        self.assertIn("5 pages", stat_out)
        self.assertIn("OCR done: 0 pages", stat_out)

        # Running scan again must not duplicate entries or crash on the _index directory.
        self.ok(self.run_cli("scan", books_dir=self.books))
        self.assertEqual(len(self.read_manifest()), 2)

    # ── 4. real RapidOCR end-to-end, resume, find, isolation ─────────────────

    @unittest.skipUnless(HAS_RAPIDOCR, OCR_SKIP_REASON)
    def test_ocr_resume_and_find_by_page(self):
        pdf = self.books / "scanbook_sample.pdf"
        make_scanned_pdf(pdf, ["RIVER 4826", "BOOK 7391"], self.src)
        doc = pymupdf.open(str(pdf))
        try:
            self.assertTrue(all(pg.get_text().strip() == "" for pg in doc))
        finally:
            doc.close()

        # Step 1: OCR only page 1 on CPU.
        out1 = self.ok(self.run_cli(
            "ocr", "scanbook_sample.pdf", "--pages", "1-1", "--no-dml",
            books_dir=self.books, position="after",
        ))
        recs1 = self.read_pages_jsonl("scanbook_sample")
        self.assertEqual(len(recs1), 1)
        self.assertEqual(recs1[0]["page"], 1)
        self.assertEqual(self.read_manifest()["scanbook_sample"]["ocr_pages"], 1)
        print(f"\n[OCR check] page 1 text = {recs1[0]['text']!r}", flush=True)
        self.assertIn("4826", recs1[0]["text"])
        self.assertIn("RIVER", recs1[0]["text"])

        # find before page 2 exists must only point to page 1.
        early_find = self.match_lines(self.ok(self.run_cli("find", "4826", books_dir=self.books)))
        self.assertEqual(len(early_find), 1)
        self.assertIn(" p1:", early_find[0])

        # Step 2: full run resumes and completes page 2 without duplicating page 1.
        self.ok(self.run_cli("ocr", "scanbook_sample.pdf", "--no-dml", books_dir=self.books))
        recs2 = self.read_pages_jsonl("scanbook_sample")
        self.assertEqual(len(recs2), 2, recs2)
        self.assertEqual([r["page"] for r in recs2], [1, 2])
        self.assertIn("7391", recs2[1]["text"])
        print(f"[OCR check] page 2 text = {recs2[1]['text']!r}", flush=True)
        self.assertEqual(self.read_manifest()["scanbook_sample"]["ocr_pages"], 2)

        full_txt = (self.books / "_index" / "scanbook_sample.txt").read_text(encoding="utf-8")
        self.assertEqual(full_txt.count("[[p1]]"), 1)
        self.assertEqual(full_txt.count("[[p2]]"), 1)

        # Step 3: running ocr once more is a true no-op with identical jsonl.
        noop = self.ok(self.run_cli("ocr", "scanbook_sample.pdf", "--no-dml", books_dir=self.books))
        self.assertIn("0 to OCR", noop)
        self.assertEqual(len(self.read_pages_jsonl("scanbook_sample")), 2)

        # Step 4: keyword search hits only the correct page.
        f1 = self.ok(self.run_cli("find", "4826", books_dir=self.books))
        l1 = self.match_lines(f1)
        self.assertEqual(len(l1), 1, f1)
        self.assertIn("scanbook_sample p1:", l1[0])
        self.assertFalse(any(" p2:" in ln for ln in l1), f1)

        f2 = self.ok(self.run_cli("find", "7391", books_dir=self.books, position="after"))
        l2 = self.match_lines(f2)
        self.assertEqual(len(l2), 1, f2)
        self.assertIn("scanbook_sample p2:", l2[0])
        self.assertFalse(any(" p1:" in ln for ln in l2), f2)

        # Path isolation: nothing written into cwd or the repository root.
        self.assertFalse((self.cwd / "_index").exists())
        self.assertFalse((self.cwd / "books").exists())
        self.assertFalse((REPO_ROOT / "_index").exists())

    # ── 5. ocrall --threads 2 --no-dml ───────────────────────────────────────

    @unittest.skipUnless(HAS_RAPIDOCR, OCR_SKIP_REASON)
    def test_ocrall_batch_cpu(self):
        make_scanned_pdf(self.books / "batch_a.pdf", ["RIVER 4826"], self.src)
        make_scanned_pdf(self.books / "batch_b.pdf", ["BOOK 7391"], self.src)
        make_text_pdf(self.books / "native_text.pdf", ["already has a text layer"])

        out = self.ok(self.run_cli(
            "ocrall", "--threads", "2", "--no-dml", books_dir=self.books, position="after",
        ))
        self.assertIn("Pending OCR: 2 book(s) / 2 page(s)", out)
        for key, kw in (("batch_a", "4826"), ("batch_b", "7391")):
            recs = self.read_pages_jsonl(key)
            self.assertEqual(len(recs), 1)
            self.assertEqual(recs[0]["page"], 1)
            self.assertIn(kw, recs[0]["text"])
            txt = (self.books / "_index" / f"{key}.txt").read_text(encoding="utf-8")
            self.assertIn("[[p1]]", txt)
            self.assertIn(kw, txt)
        self.assertFalse((self.books / "_index" / "native_text.pages.jsonl").exists())
        m = self.read_manifest()
        self.assertEqual(m["batch_a"]["ocr_pages"], 1)
        self.assertEqual(m["batch_b"]["ocr_pages"], 1)
        print(f"\n[OCRall check] batch_a = {self.read_pages_jsonl('batch_a')[0]['text']!r}; "
              f"batch_b = {self.read_pages_jsonl('batch_b')[0]['text']!r}", flush=True)

        again = self.ok(self.run_cli("ocrall", "--threads", "2", "--no-dml", books_dir=self.books))
        self.assertIn("No scanned PDFs pending OCR.", again)
        self.assertEqual(len(self.read_pages_jsonl("batch_a")), 1)

    # ── 6. --books-dir positions, env var, default, and error handling ───────

    def test_books_dir_positions_env_and_default(self):
        make_text_pdf(self.books / "alpha.pdf", ["isolated content"])
        dir_before = self.tmp / "pos_before"
        dir_after = self.tmp / "pos_after"
        dir_env = self.tmp / "from_env"
        dir_default = self.cwd / "books"
        make_text_pdf(dir_before / "book.pdf", ["pos before"])
        make_text_pdf(dir_after / "book.pdf", ["pos after"])
        make_text_pdf(dir_env / "book.pdf", ["env book"])

        self.ok(self.run_cli("scan", books_dir=dir_before, position="before"))
        self.ok(self.run_cli("scan", books_dir=dir_after, position="after"))
        self.ok(self.run_cli("scan", books_dir=dir_after, position="equals"))
        self.assertTrue((dir_before / "_index" / "manifest.json").is_file())
        self.assertTrue((dir_after / "_index" / "manifest.json").is_file())

        # Env var used when flag omitted.
        self.ok(self.run_cli("scan", env_extra={"SCANBOOK_BOOKS_DIR": str(dir_env)}))
        env_manifest = json.loads((dir_env / "_index" / "manifest.json").read_text(encoding="utf-8"))
        self.assertEqual(env_manifest["book"]["file"], "book.pdf")

        # Flag beats env var, and default ./books is used when neither is set.
        self.ok(self.run_cli("scan", books_dir=dir_before, env_extra={"SCANBOOK_BOOKS_DIR": str(dir_env)}))
        env_manifest_after = (dir_env / "_index" / "manifest.json").read_text(encoding="utf-8")
        self.assertNotIn("pos before", env_manifest_after)
        self.ok(self.run_cli("scan", cwd=self.cwd))
        self.assertTrue((dir_default / "_index" / "manifest.json").is_file())

    def test_error_handling_nonexistent_book_and_bad_pages(self):
        make_text_pdf(self.books / "real.pdf", ["hello world"])
        p1 = self.run_cli("ocr", "does_not_exist.pdf", "--no-dml", books_dir=self.books)
        self.assertNotEqual(p1.returncode, 0)
        self.assertIn("not found", (p1.stderr + p1.stdout).lower())

        p2 = self.run_cli("extract", "missing_book.epub", books_dir=self.books, position="after")
        self.assertNotEqual(p2.returncode, 0)
        self.assertNotIn("Traceback", p2.stderr)

        p3 = self.run_cli("ocr", "real.pdf", "--pages", "abc", "--no-dml", books_dir=self.books)
        self.assertNotEqual(p3.returncode, 0)

        # Unknown command / missing args also exit non-zero.
        p4 = self.run_cli("bogus_command", books_dir=self.books)
        self.assertNotEqual(p4.returncode, 0)

    def test_repo_hygiene_no_bom_no_cr_no_pycache_no_banned_strings(self):
        # Build banned patterns via concatenation so this test file does not match itself.
        banned = [
            "kimi " + "work",
            "jq" + "183",
            "fox" + "mail",
            "Moko" + "King",
            "深海" + "群聊",
            "雪" + "团",
            "望" + "舒",
            "鱼" + "鱼",
            "泡" + "泡",
            "艾" + "玛",
            "樱" + "羽",
            "主" + "上",
            "m" + "code",
            "connector" + "__",
            "资" + "料文库",
            "资" + "料/文库",
            "资" + "料\\文库",
            "D:" + "\\",
            "C:" + "\\Users",
        ]
        text_names = {"LICENSE", ".gitignore", ".gitattributes"}
        text_suffixes = {".py", ".md", ".txt", ".yml", ".yaml", ".json"}
        for root, dirs, files in os.walk(REPO_ROOT):
            dirs[:] = [d for d in dirs if d != ".git"]
            self.assertNotIn("__pycache__", dirs)
            for fname in files:
                self.assertFalse(fname.endswith(".pyc"), f"unexpected .pyc: {fname}")
                fp = Path(root) / fname
                data = fp.read_bytes()
                self.assertFalse(data.startswith(b"\xef\xbb\xbf"), f"BOM in {fp}")
                self.assertNotIn(b"\r", data, f"CR byte in {fp}")
                if fp.name in text_names or fp.suffix.lower() in text_suffixes:
                    low = data.decode("utf-8").lower()
                    for token in banned:
                        self.assertNotIn(token.lower(), low, f"banned token in {fp}")


if __name__ == "__main__":
    unittest.main()

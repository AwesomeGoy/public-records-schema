"""Unit tests for validator/verify_quotes.py. Run: python3 -m unittest discover -s tests -v"""
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "validator"))
import verify_quotes as vq  # noqa: E402

CLI = ROOT / "validator" / "verify_quotes.py"

PAGE1 = ("Department of Defense Report\n"
         "The Navy \u201cdumped\u201d 74,000 tons \u2014 mostly in the Atlantic \u2014 before 1970.\n"
         "Records were incomplete.")
PAGE2 = "Page two opens with a continued sentence\nand ends with a closing remark."
PAGE3 = "Third page: the inventory lists 20 FUSRAP sites."


def make_pdf(path, pages):
    """Write a minimal multi-page PDF (Helvetica text, one line per list item). Stdlib only."""
    objs = []

    def add(body):
        objs.append(body)
        return len(objs)

    catalog = add(None)
    pages_obj = add(None)
    font = add(b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")
    kids = []
    for lines in pages:
        ops = ["BT", "/F1 12 Tf", "72 720 Td", "16 TL"]
        for ln in lines:
            esc = ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
            ops.append("(%s) Tj T*" % esc)
        ops.append("ET")
        stream = "\n".join(ops).encode("latin-1")
        content = add(b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream")
        page = add(b"<< /Type /Page /Parent %d 0 R /MediaBox [0 0 612 792] "
                   b"/Resources << /Font << /F1 %d 0 R >> >> /Contents %d 0 R >>"
                   % (pages_obj, font, content))
        kids.append(page)
    objs[catalog - 1] = b"<< /Type /Catalog /Pages %d 0 R >>" % pages_obj
    objs[pages_obj - 1] = (b"<< /Type /Pages /Kids [" + b" ".join(b"%d 0 R" % k for k in kids)
                           + b"] /Count %d >>" % len(kids))
    out = bytearray(b"%PDF-1.4\n")
    offsets = []
    for i, body in enumerate(objs, 1):
        offsets.append(len(out))
        out += b"%d 0 obj\n" % i + body + b"\nendobj\n"
    xref = len(out)
    out += b"xref\n0 %d\n0000000000 65535 f \n" % (len(objs) + 1)
    for off in offsets:
        out += b"%010d 00000 n \n" % off
    out += b"trailer\n<< /Size %d /Root %d 0 R >>\nstartxref\n%d\n%%%%EOF\n" % (len(objs) + 1, catalog, xref)
    Path(path).write_bytes(bytes(out))


class DocsMixin:
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp = Path(self._tmp.name)
        self.docs_dir = self.tmp / "docs"
        self.docs_dir.mkdir()
        (self.docs_dir / "report.txt").write_text("\f".join([PAGE1, PAGE2, PAGE3]) + "\f", encoding="utf-8")
        self.docs = vq.load_docs(self.docs_dir)

    def tearDown(self):
        self._tmp.cleanup()

    def errors(self, claim):
        return vq.check_claim(claim, self.docs)


class NormalisationTests(DocsMixin, unittest.TestCase):
    def test_trailing_form_feed_does_not_add_page(self):
        self.assertEqual(len(self.docs["report.txt"]), 3)

    def test_verbatim_pass_with_curly_quotes_and_em_dash(self):
        # Claim uses straight quotes, a hyphen and different spacing/case; source has curly quotes and em dashes.
        c = {"claim": "Navy dumping", "document": "report.txt", "page": 1,
             "quote": 'the navy "dumped" 74,000 tons -  mostly in the atlantic - before 1970.'}
        self.assertEqual(self.errors(c), [])

    def test_nfkc_and_nbsp(self):
        c = {"claim": "x", "document": "report.txt", "page": 1,
             "quote": "The\u00a0Navy \u201cdumped\u201d \uff17\uff14,000 tons"}
        self.assertEqual(self.errors(c), [])


class FailureTests(DocsMixin, unittest.TestCase):
    def test_wrong_page_fails(self):
        errs = self.errors({"claim": "x", "document": "report.txt", "page": 2,
                            "quote": "the inventory lists 20 FUSRAP sites"})
        self.assertEqual(len(errs), 1)
        self.assertIn("page mismatch: quote is on page 3, claim cites page 2", errs[0])

    def test_hallucinated_quote_fails(self):
        errs = self.errors({"claim": "x", "document": "report.txt", "page": 1,
                            "quote": "the Navy dumped 90,000 tons in the Pacific"})
        self.assertEqual(errs, ["quote not found in document (verbatim check failed)"])

    def test_quote_spanning_page_break_fails(self):
        errs = self.errors({"claim": "x", "document": "report.txt", "page": 1,
                            "quote": "Records were incomplete. Page two opens"})
        self.assertEqual(len(errs), 1)
        self.assertIn("spans a page break", errs[0])

    def test_missing_page_fails(self):
        errs = self.errors({"claim": "x", "document": "report.txt", "quote": "Third page"})
        self.assertEqual(errs, ["missing page"])

    def test_non_numeric_page_fails(self):
        errs = self.errors({"claim": "x", "document": "report.txt", "page": "iii", "quote": "Third page"})
        self.assertTrue(any("page is not a number" in e for e in errs))

    def test_unknown_document_fails(self):
        errs = self.errors({"claim": "x", "document": "nope.pdf", "page": 1, "quote": "Third page"})
        self.assertEqual(errs, ["document not found: nope.pdf"])

    def test_missing_claim_text_fails(self):
        errs = self.errors({"document": "report.txt", "page": 3, "quote": "Third page"})
        self.assertIn("missing claim text", errs)

    def test_document_with_folder_prefix_resolves(self):
        self.assertEqual(self.errors({"claim": "x", "document": "docs/report.txt", "page": 3,
                                      "quote": "Third page"}), [])


class PairwiseTests(DocsMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        (self.docs_dir / "other.md").write_text("Intro\fThe inventory lists 20 FUSRAP sites, per DOE.",
                                                encoding="utf-8")
        self.docs = vq.load_docs(self.docs_dir)

    def test_pairwise_pass(self):
        c = {"claim": "both agree", "doc_a": "report.txt", "page_a": 3,
             "quote_a": "the inventory lists 20 FUSRAP sites",
             "doc_b": "other.md", "page_b": 2, "quote_b": "lists 20 FUSRAP sites, per DOE"}
        self.assertEqual(self.errors(c), [])

    def test_pairwise_one_side_wrong_page_fails(self):
        c = {"claim": "both agree", "doc_a": "report.txt", "page_a": 3,
             "quote_a": "the inventory lists 20 FUSRAP sites",
             "doc_b": "other.md", "page_b": 1, "quote_b": "lists 20 FUSRAP sites, per DOE"}
        errs = self.errors(c)
        self.assertEqual(len(errs), 1)
        self.assertTrue(errs[0].startswith("quote_b: page mismatch"))

    def test_pairwise_missing_side_fails(self):
        c = {"claim": "x", "doc_a": "report.txt", "page_a": 3, "quote_a": "Third page"}
        self.assertIn("missing doc_b or quote_b", self.errors(c))


@unittest.skipUnless(shutil.which("pdftotext"), "pdftotext (poppler-utils) not installed")
class PdfTests(DocsMixin, unittest.TestCase):
    def setUp(self):
        super().setUp()
        make_pdf(self.docs_dir / "report.pdf", [
            ["Department of Defense Report", "The inventory lists 20 FUSRAP sites."],
            ["Second PDF page mentions sea disposal."],
        ])
        self.docs = vq.load_docs(self.docs_dir)

    def test_pdf_pages_loaded_separately(self):
        self.assertEqual(len(self.docs["report.pdf"]), 2)
        self.assertIn("sea disposal", self.docs["report.pdf"][1])

    def test_pdf_verbatim_pass(self):
        self.assertEqual(self.errors({"claim": "x", "document": "report.pdf", "page": 1,
                                      "quote": "The inventory lists 20 FUSRAP sites."}), [])

    def test_pdf_wrong_page_fails(self):
        errs = self.errors({"claim": "x", "document": "report.pdf", "page": 1,
                            "quote": "mentions sea disposal"})
        self.assertEqual(errs, ["page mismatch: quote is on page 2, claim cites page 1"])


class CliTests(DocsMixin, unittest.TestCase):
    def run_cli(self, claims, *extra):
        path = self.tmp / "claims.jsonl"
        path.write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in claims), encoding="utf-8")
        proc = subprocess.run([sys.executable, str(CLI), "--claims", str(path), "--docs", str(self.docs_dir),
                               *extra], capture_output=True, text=True)
        return proc

    def read_jsonl(self, name):
        p = self.tmp / name
        return [json.loads(ln) for ln in p.read_text(encoding="utf-8").splitlines() if ln.strip()]

    def test_all_survive_exit_0(self):
        proc = self.run_cli([{"claim": "a", "document": "report.txt", "page": 3, "quote": "Third page"}])
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertIn("survived 1 / 1; dropped 0", proc.stdout)

    def test_survivors_and_dropped_outputs(self):
        claims = [
            {"claim": "good", "document": "report.txt", "page": 1,
             "quote": "The Navy \u201cdumped\u201d 74,000 tons"},
            {"claim": "wrong page", "document": "report.txt", "page": 2, "quote": "Third page"},
            {"claim": "made up", "document": "report.txt", "page": 1, "quote": "nothing like this"},
            {"claim": "skipped", "status": "insufficient_evidence"},
        ]
        proc = self.run_cli(claims, "--survivors", str(self.tmp / "survivors.jsonl"),
                            "--dropped", str(self.tmp / "dropped.jsonl"))
        self.assertEqual(proc.returncode, 1)
        survivors = self.read_jsonl("survivors.jsonl")
        dropped = self.read_jsonl("dropped.jsonl")
        self.assertEqual([c["claim"] for c in survivors], ["good"])
        self.assertEqual([c["claim"] for c in dropped], ["wrong page", "made up"])
        self.assertIn("page mismatch", dropped[0]["_errors"][0])
        self.assertIn("verbatim check failed", dropped[1]["_errors"][0])

    def test_invalid_json_line_is_dropped(self):
        path = self.tmp / "bad.jsonl"
        path.write_text('{"claim": "ok", "document": "report.txt", "page": 3, "quote": "Third page"}\n{not json\n',
                        encoding="utf-8")
        proc = subprocess.run([sys.executable, str(CLI), "--claims", str(path), "--docs", str(self.docs_dir),
                               "--dropped", str(self.tmp / "dropped.jsonl")], capture_output=True, text=True)
        self.assertEqual(proc.returncode, 1)
        dropped = self.read_jsonl("dropped.jsonl")
        self.assertEqual(dropped[0]["_line"], 2)

    @unittest.skipUnless(shutil.which("pdftotext"), "pdftotext (poppler-utils) not installed")
    def test_pdf_cli_smoke(self):
        make_pdf(self.docs_dir / "report.pdf", [["Page one of the PDF."], ["Page two of the PDF."]])
        proc = self.run_cli([
            {"claim": "pdf ok", "document": "report.pdf", "page": 2, "quote": "Page two of the PDF."},
            {"claim": "pdf wrong page", "document": "report.pdf", "page": 1, "quote": "Page two of the PDF."},
        ], "--survivors", str(self.tmp / "survivors.jsonl"))
        self.assertEqual(proc.returncode, 1, proc.stdout + proc.stderr)
        self.assertEqual([c["claim"] for c in self.read_jsonl("survivors.jsonl")], ["pdf ok"])

    def test_no_documents_exit_2(self):
        empty = self.tmp / "empty"
        empty.mkdir()
        path = self.tmp / "claims.jsonl"
        path.write_text("", encoding="utf-8")
        proc = subprocess.run([sys.executable, str(CLI), "--claims", str(path), "--docs", str(empty)],
                              capture_output=True, text=True)
        self.assertEqual(proc.returncode, 2)


if __name__ == "__main__":
    unittest.main()

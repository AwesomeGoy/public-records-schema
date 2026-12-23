#!/usr/bin/env python3
"""Verbatim quote verifier for public-record claims.

Adapted from kit/verify/claim_check.py in paidbyaustin/uncle-sam
(https://github.com/paidbyaustin/uncle-sam), used and modified under the MIT License:

    MIT License

    Copyright (c) 2026 Uncle Sam contributors

    Permission is hereby granted, free of charge, to any person obtaining a copy
    of this software and associated documentation files (the "Software"), to deal
    in the Software without restriction, including without limitation the rights
    to use, copy, modify, merge, publish, distribute, sublicense, and/or sell
    copies of the Software, and to permit persons to whom the Software is
    furnished to do so, subject to the following conditions:

    The above copyright notice and this permission notice shall be included in all
    copies or substantial portions of the Software.

    THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR
    IMPLIED, INCLUDING BUT NOT LIMITED TO THE WARRANTIES OF MERCHANTABILITY,
    FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
    AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER
    LIABILITY, WHETHER IN AN ACTION OF CONTRACT, TORT OR OTHERWISE, ARISING FROM,
    OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS IN THE
    SOFTWARE.

Changes from the original: PDF documents are read directly (text extracted page by
page with pdftotext, keeping its form-feed page breaks), document names may be given
with a folder prefix, and non-object or unreadable input lines are reported instead
of crashing. The matching rules are unchanged.

Rule: no verbatim citation, no claim. A claim survives only if its "quote" appears
verbatim on the cited "page" of the cited "document" (after normalising Unicode,
quote marks, dashes, whitespace and case). Pairwise claims ("quote_a"/"quote_b")
must pass the same check on both sides.

Usage:
  python3 validator/verify_quotes.py --claims claims.jsonl --docs docs/ \
      [--survivors survivors.jsonl] [--dropped dropped.jsonl]

Each claims line is a JSON object, either
  {"claim": "...", "document": "report.pdf", "page": 3, "quote": "..."}
or pairwise
  {"claim": "...", "doc_a": "a.pdf", "page_a": 1, "quote_a": "...",
                   "doc_b": "b.txt", "page_b": 2, "quote_b": "..."}
Lines whose "status" is "insufficient_evidence" are skipped.

Exit codes: 0 = every checked claim survived; 1 = at least one claim was dropped;
2 = usage or load error (missing claims file, unreadable docs folder, no documents).
Standard library only; PDF support needs the pdftotext binary (poppler-utils).
"""
import argparse
import json
import re
import shutil
import subprocess
import sys
import unicodedata
from pathlib import Path

TEXT_SUFFIXES = {".txt", ".md", ".csv", ".tsv", ".json"}
PDF_SUFFIXES = {".pdf"}
SKIP_STATUS = {"insufficient_evidence"}

QUOTE_CHARS = "'\"\u2018\u2019\u201c\u201d\u2032\u2033\u2022\u00ab\u00bb"


def norm(s):
    """Normalise text for matching.

    NFKC; unify dashes and non-breaking spaces; delete quote marks and bullets
    entirely (quote-mark *kind* must not affect a match); collapse whitespace;
    casefold.
    """
    s = unicodedata.normalize("NFKC", str(s))
    for a, b in (("\u2013", "-"), ("\u2014", "-"), ("\u00a0", " ")):
        s = s.replace(a, b)
    s = s.translate({ord(c): None for c in QUOTE_CHARS})
    return re.sub(r"\s+", " ", s).strip().lower()


def pdf_to_text(path):
    """Extract a PDF's text with pdftotext; pages stay separated by form feeds."""
    exe = shutil.which("pdftotext")
    if not exe:
        raise RuntimeError("pdftotext not found (install poppler-utils) but PDF documents are present")
    proc = subprocess.run([exe, "-enc", "UTF-8", str(path), "-"], capture_output=True)
    if proc.returncode != 0:
        msg = proc.stderr.decode("utf-8", "ignore").strip()
        raise RuntimeError("pdftotext failed on %s: %s" % (path.name, msg or "exit %d" % proc.returncode))
    return proc.stdout.decode("utf-8", "ignore")


def split_pages(raw):
    """Split on form feed (pdftotext page separator) and normalise each page.

    A trailing form feed does not create an extra empty last page.
    """
    pages = raw.split("\f")
    if len(pages) > 1 and not pages[-1].strip():
        pages = pages[:-1]
    return [norm(pg) for pg in pages]


def load_docs(docs_dir):
    """Return {file name: [normalised page strings]}.

    Reads top-level .txt, .md, .csv, .tsv and .json files, and .pdf files via
    pdftotext. A document with no form feed is a single page.
    """
    docs = {}
    for p in sorted(Path(docs_dir).glob("*")):
        if not p.is_file():
            continue
        suffix = p.suffix.lower()
        if suffix in TEXT_SUFFIXES:
            raw = p.read_text(encoding="utf-8", errors="ignore")
        elif suffix in PDF_SUFFIXES:
            raw = pdf_to_text(p)
        else:
            continue
        docs[p.name] = split_pages(raw)
    return docs


def _verify_quote(docs, doc, q, page):
    """Verbatim check for one quote, plus the page check (quote must be ON the cited page)."""
    name = Path(str(doc)).name
    if name not in docs:
        return ["document not found: %s" % doc]
    pages = docs[name]
    qn = norm(q)
    if not qn:
        return ["missing quote"]
    hits = [i + 1 for i, pg in enumerate(pages) if qn in pg]
    if not hits:
        if qn in " ".join(pages):
            return ["quote spans a page break - cite the pages it touches or shorten the quote"]
        return ["quote not found in document (verbatim check failed)"]
    if page is None or str(page).strip() == "":
        return ["missing page"]
    try:
        pgn = int(str(page).strip())
    except ValueError:
        return ["page is not a number: %r" % (page,)]
    if pgn not in hits:
        where = ", ".join(str(h) for h in hits)
        return ["page mismatch: quote is on page %s, claim cites page %d" % (where, pgn)]
    return []


def check_claim(c, docs):
    """Return a list of error strings for one claim (empty list = survives)."""
    errs = []
    if not isinstance(c, dict):
        return ["claim is not a JSON object"]
    if not str(c.get("claim", "")).strip():
        errs.append("missing claim text")

    if "quote" in c or ("document" in c and "quote_a" not in c):
        doc, q = c.get("document"), c.get("quote")
        if not doc:
            errs.append("missing document")
        if not q:
            errs.append("missing quote")
        if doc and q:
            errs.extend(_verify_quote(docs, doc, q, c.get("page")))
        elif not c.get("page"):
            errs.append("missing page")
        return errs

    if "quote_a" in c or "quote_b" in c or "doc_a" in c or "doc_b" in c:
        for side in ("a", "b"):
            doc, q = c.get("doc_%s" % side), c.get("quote_%s" % side)
            if not doc or not q:
                errs.append("missing doc_%s or quote_%s" % (side, side))
                continue
            errs.extend("quote_%s: %s" % (side, e)
                        for e in _verify_quote(docs, doc, q, c.get("page_%s" % side)))
        return errs

    errs.append("no quote in any form")
    return errs


def verify_claims(claims_path, docs):
    """Check every line of a JSONL claims file. Returns (survived, dropped)."""
    survived, dropped = [], []
    text = Path(claims_path).read_text(encoding="utf-8")
    for lineno, line in enumerate(text.splitlines(), 1):
        line = line.strip()
        if not line:
            continue
        try:
            c = json.loads(line)
        except json.JSONDecodeError as e:
            dropped.append({"_line": lineno, "_errors": ["invalid JSON: %s" % e], "_raw": line[:200]})
            print("[FAIL] line %d: invalid JSON (%s)" % (lineno, e))
            continue
        if isinstance(c, dict) and c.get("status") in SKIP_STATUS:
            continue
        errs = check_claim(c, docs)
        label = c.get("claim", c.get("claim_a", line)) if isinstance(c, dict) else line
        if errs:
            dropped.append(dict(c, _errors=errs) if isinstance(c, dict)
                           else {"_line": lineno, "_errors": errs, "_raw": line[:200]})
            print("[FAIL] %s - %s" % (str(label)[:90], "; ".join(errs)))
        else:
            survived.append(c)
            print("[OK]   %s" % str(label)[:100])
    return survived, dropped


def _write_jsonl(path, rows):
    Path(path).write_text("".join(json.dumps(c, ensure_ascii=False) + "\n" for c in rows),
                          encoding="utf-8")


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--claims", required=True, help="JSONL file of claims")
    ap.add_argument("--docs", required=True, help="folder of source documents")
    ap.add_argument("--survivors", help="write surviving claims to this JSONL file")
    ap.add_argument("--dropped", help="write dropped claims (with _errors) to this JSONL file")
    a = ap.parse_args(argv)

    if not Path(a.claims).is_file():
        print("Claims file not found: %s" % a.claims, file=sys.stderr)
        return 2
    if not Path(a.docs).is_dir():
        print("Documents folder not found: %s" % a.docs, file=sys.stderr)
        return 2
    try:
        docs = load_docs(a.docs)
    except (RuntimeError, OSError) as e:
        print("Could not load documents: %s" % e, file=sys.stderr)
        return 2
    if not docs:
        print("No documents found in %s" % a.docs, file=sys.stderr)
        return 2

    try:
        survived, dropped = verify_claims(a.claims, docs)
    except (OSError, UnicodeDecodeError) as e:
        print("Could not read claims: %s" % e, file=sys.stderr)
        return 2

    print("\nsurvived %d / %d; dropped %d" % (len(survived), len(survived) + len(dropped), len(dropped)))
    if a.survivors:
        _write_jsonl(a.survivors, survived)
    if a.dropped:
        _write_jsonl(a.dropped, dropped)
    return 0 if not dropped else 1


if __name__ == "__main__":
    sys.exit(main())

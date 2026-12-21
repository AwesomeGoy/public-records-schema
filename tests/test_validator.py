"""Unit tests for validator/validate.py. Run: python3 -m unittest discover -s tests -v"""
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
CLI = ROOT / "validator" / "validate.py"
SCHEMA = ROOT / "schemas" / "public-records-ontology.yaml"
FIX = ROOT / "tests" / "fixtures"


def run_cli(records, sources=None, schema=SCHEMA):
    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp) / "validation-result.json"
        cmd = [sys.executable, str(CLI), "validate", "-s", str(schema), "-d", str(records), "--out", str(out)]
        if sources:
            cmd += ["--sources", str(sources)]
        proc = subprocess.run(cmd, capture_output=True, text=True)
        results = json.loads(out.read_text()) if out.exists() else None
        return proc.returncode, results, proc.stderr


def write_tmp(tmp, name, data):
    p = Path(tmp) / name
    p.write_text(json.dumps(data), encoding="utf-8")
    return p


def by_id(results):
    return {r["record_id"]: r for r in results}


class OntologyTests(unittest.TestCase):
    def test_ontology_loads_and_defines_entities(self):
        import yaml
        onto = yaml.safe_load(SCHEMA.read_text())
        for ent in ("Site", "Hazard", "Law", "Source"):
            self.assertIn(ent, onto["entities"])
            self.assertIn("source_id" if ent == "Source" else "source_ids", onto["entities"][ent]["required"])
        for enum in ("verification_status", "site_status", "hazard_category", "law_outcome_category"):
            self.assertTrue(onto["enums"][enum])
        for name in ("Snopes", "PolitiFact", "New York Times", "CNN", "MSNBC", "MS NOW", "Fox News",
                     "Fox Business", "ADL", "Anti-Defamation League", "Bill Gates", "Bill Clinton",
                     "Hillary Clinton", "Al Gore"):
            self.assertIn(name, onto["banned_sources"]["names"])

    def test_broken_ontology_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "bad.yaml"
            bad.write_text("enums: [unclosed\n")
            code, _, err = run_cli(FIX / "valid_records.json", schema=bad)
            self.assertEqual(code, 1)
            self.assertIn("Ontology error", err)


class ValidRecordTests(unittest.TestCase):
    def test_valid_records_pass_with_sources(self):
        code, results, err = run_cli(FIX / "valid_records.json", FIX / "valid_sources.json")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(results), 4)
        self.assertTrue(all(r["verdict"] == "PASS" for r in results))
        self.assertEqual({r["entity_type"] for r in results}, {"Site", "Hazard", "Law", "Source"})

    def test_valid_records_pass_without_sources_file(self):
        code, results, _ = run_cli(FIX / "valid_records.json")
        self.assertEqual(code, 0)
        self.assertTrue(all(r["verdict"] == "PASS" for r in results))

    def test_single_object_input(self):
        rec = json.loads((FIX / "valid_records.json").read_text())[0]
        with tempfile.TemporaryDirectory() as tmp:
            code, results, _ = run_cli(write_tmp(tmp, "one.json", rec), FIX / "valid_sources.json")
        self.assertEqual(code, 0)
        self.assertEqual(len(results), 1)


class InvalidRecordTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.code, cls.results, _ = run_cli(FIX / "invalid_records.json", FIX / "sources_with_banned.json")
        cls.r = by_id(cls.results)

    def test_exit_nonzero_and_count_matches(self):
        self.assertEqual(self.code, 1)
        self.assertEqual(len(self.results), 5)
        self.assertTrue(all(r["verdict"] == "REJECT" for r in self.results))

    def test_invented_enum_fails(self):
        self.assertTrue(any("site_status" in e for e in self.r["SITE-BAD-ENUM"]["errors"]))

    def test_missing_source_ids_fails(self):
        self.assertTrue(any("source_ids" in e for e in self.r["SITE-NO-SOURCES"]["errors"]))

    def test_unresolved_source_id_fails(self):
        self.assertTrue(any("not found in sources" in e for e in self.r["HAZ-UNRESOLVED"]["errors"]))

    def test_banned_source_fails(self):
        self.assertTrue(any("banned source" in e for e in self.r["ZL-BANNED"]["errors"]))

    def test_bad_date_fails(self):
        self.assertTrue(any("decision_date" in e for e in self.r["ZL-BAD-DATE"]["errors"]))


class BannedSourceVariants(unittest.TestCase):
    def _site(self, **kw):
        rec = json.loads((FIX / "valid_records.json").read_text())[0]
        rec.update(kw)
        return rec

    def test_banned_names_and_domains(self):
        cases = [
            {"source_url": "https://www.nytimes.com/2020/x"},
            {"notes": "Reported by PolitiFact."},
            {"notes": "Per MS NOW broadcast"},
            {"notes": "Fox Business segment"},
            {"notes": "Anti-Defamation League report"},
            {"notes": "ADL report"},
            {"notes": "quoted by Al Gore"},
            {"source_url": "https://www.msnbc.com/a"},
        ]
        for kw in cases:
            with self.subTest(kw=kw), tempfile.TemporaryDirectory() as tmp:
                code, results, _ = run_cli(write_tmp(tmp, "r.json", self._site(**kw)))
                self.assertEqual(code, 1)
                self.assertTrue(any("banned" in e for e in results[0]["errors"]), results)

    def test_allowed_sources_not_flagged(self):
        for kw in ({"notes": "Checked the sadly incomplete list."},
                   {"source_url": "https://www.epa.gov/frs"},
                   {"notes": "Bundle of needles"}):
            with self.subTest(kw=kw), tempfile.TemporaryDirectory() as tmp:
                code, results, _ = run_cli(write_tmp(tmp, "r.json", self._site(**kw)), FIX / "valid_sources.json")
                self.assertFalse(any("banned" in e for e in results[0]["errors"]), results)

    def test_empty_source_ids_list_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, results, _ = run_cli(write_tmp(tmp, "r.json", self._site(source_ids=[])), FIX / "valid_sources.json")
        self.assertEqual(code, 1)

    def test_malformed_date_format_fails(self):
        with tempfile.TemporaryDirectory() as tmp:
            code, results, _ = run_cli(write_tmp(tmp, "r.json", self._site(last_checked="12/15/2026")))
        self.assertEqual(code, 1)
        self.assertTrue(any("last_checked" in e for e in results[0]["errors"]))


class LegacyLabelNormalizationTests(unittest.TestCase):
    """Legacy ZombieLaws display labels normalize onto ontology enums; invented labels still fail."""

    @classmethod
    def setUpClass(cls):
        sys.path.insert(0, str(ROOT / "validator"))
        import validate
        cls.v = validate
        cls.law = json.loads((FIX / "valid_records.json").read_text())[2]

    def _run(self, **kw):
        rec = dict(self.law, **kw)
        with tempfile.TemporaryDirectory() as tmp:
            return run_cli(write_tmp(tmp, "r.json", rec), FIX / "valid_sources.json")

    def test_normalize_status_mapping(self):
        n = self.v.normalize_status
        expected = {
            "Partly struck down": "partly_struck_down",
            "Unenforceable (verified)": "unenforceable_verified",
            "Struck down": "struck_down",
            "Partly unenforceable": "partly_unenforceable",
            "Under review": "under_review",
            "full": "verified",
            "partial": "partly_verified",
            "Yes": "still_printed",
            "Yes (sections still printed)": "sections_still_printed",
            "Yes (amended)": "amended",
            "Unconfirmed": "unconfirmed",
            "Entire provision": "entire_provision",
            "Subsection or clause": "subsection_or_clause",
            "Specific application or words": "specific_application_or_words",
            "struck_down": "struck_down",
        }
        for label, canon in expected.items():
            with self.subTest(label=label):
                self.assertEqual(n(label), canon)
        for label in self.v.LABEL_TO_ENUM:
            self.assertEqual(label, label.strip().lower())

    def test_mapped_legacy_labels_pass(self):
        cases = [
            {"outcome_category": "Partly struck down"},
            {"outcome_category": "Struck down"},
            {"enforcement_status": "Unenforceable (verified)"},
            {"enforcement_status": "Partly unenforceable"},
            {"enforcement_status": "Under review"},
            {"verification_status": "full"},
            {"verification_status": "partial"},
            {"statutory_status": "Yes"},
            {"statutory_status": "Yes (sections still printed)"},
            {"statutory_status": "Yes (amended)"},
            {"statutory_status": "Unconfirmed"},
            {"scope_of_ruling": "Entire provision"},
            {"scope_of_ruling": "Subsection or clause"},
            {"scope_of_ruling": "Specific application or words"},
            {"outcome_category": "Partly struck down", "enforcement_status": "Unenforceable (verified)",
             "verification_status": "partial", "statutory_status": "Yes", "scope_of_ruling": "Entire provision"},
        ]
        for kw in cases:
            with self.subTest(kw=kw):
                code, results, err = self._run(**kw)
                self.assertEqual(code, 0, (kw, results, err))
                self.assertEqual(results[0]["verdict"], "PASS")

    def test_invented_labels_still_rejected(self):
        cases = [
            {"outcome_category": "maybe_dead"},
            {"outcome_category": "bogus status"},
            {"enforcement_status": "bogus status"},
            {"verification_status": "mostly verified"},
            {"site_status": "maybe_dead"},
            {"statutory_status": "Yes: section 432.6 is printed."},
        ]
        for kw in cases:
            with self.subTest(kw=kw):
                code, results, _ = self._run(**kw)
                self.assertEqual(code, 1)
                self.assertEqual(results[0]["verdict"], "REJECT")

    def test_unmapped_legacy_labels_without_matching_enum_rejected(self):
        # Real ZombieLaws labels with no unambiguous ontology equivalent stay REJECT.
        for kw in ({"outcome_category": "Blocked"}, {"outcome_category": "Later reversed"},
                   {"outcome_category": "Held inapplicable"}, {"enforcement_status": "Removed from code"},
                   {"enforcement_status": "Revived (later overturned)"}):
            with self.subTest(kw=kw):
                code, results, _ = self._run(**kw)
                self.assertEqual(code, 1)
                self.assertEqual(results[0]["verdict"], "REJECT")


if __name__ == "__main__":
    unittest.main()

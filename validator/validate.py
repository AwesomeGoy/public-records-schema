#!/usr/bin/env python3
"""Public-records validator for the Desert Sunlight Project.

Usage:
  python3 validator/validate.py validate -s schemas/public-records-ontology.yaml \
      -d data/records.json [--sources data/sources.json] [--out validation-result.json]

Checks every record against the canonical ontology: required fields, strict enums,
source_ids provenance, ISO calendar dates, and Donovan's standing do-not-cite list.
Prints a JSON array of {record_id, entity_type, verdict, errors} and exits 0 only if
every record PASSes and the result count equals the input count. Stdlib + PyYAML only.
"""
import argparse
import datetime as _dt
import json
import re
import sys
from urllib.parse import urlparse

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.stderr.write("PyYAML is required: pip install pyyaml\n")
    sys.exit(1)

ENTITY_TYPES = ("Source", "Site", "Hazard", "Law")
PROVENANCE_TYPES = ("Site", "Hazard", "Law")

# Which enum each field draws from (field name -> enum name in ontology["enums"]).
FIELD_ENUMS = {
    "verification_status": "verification_status",
    "coordinate_status": "coordinate_status",
    "site_status": "site_status",
    "hazard_category": "hazard_category",
    "outcome_category": "law_outcome_category",
    "statutory_status": "law_statutory_status",
    "enforcement_status": "law_enforcement_status",
    "scope_of_ruling": "law_scope_of_ruling",
}
DEFAULT_DATE_FIELDS = [
    "accessed_date", "publication_date", "last_checked", "last_verified",
    "decision_date", "date_invalidated", "date_corrected", "source_checked_date",
]
DEFAULT_SOURCE_FIELDS = [
    "url", "source_url", "official_text_link", "archive_url", "citation",
    "agency_or_court", "title",
]
# Legacy display labels used by existing site data (e.g. ZombieLaws data/cases.json),
# keyed by lowercase label, mapped onto canonical ontology enum values.
# Labels that merely differ by spaces/case (e.g. "Struck down") are handled by
# normalize_status() itself. Ambiguous legacy labels are deliberately not mapped.
LABEL_TO_ENUM = {
    "partly struck down": "partly_struck_down",
    "unenforceable (verified)": "unenforceable_verified",
    "full": "verified",
    "partial": "partly_verified",
    "yes": "still_printed",
    "yes (sections still printed)": "sections_still_printed",
    "yes (amended)": "amended",
}


def normalize_status(value: str) -> str:
    key = value.strip().lower()
    return LABEL_TO_ENUM.get(key, key.replace(" ", "_"))


ISO_DATE = re.compile(r"^\d{4}-\d{2}-\d{2}$")


def is_blank(v):
    if v is None:
        return True
    if isinstance(v, str) and v.strip() == "":
        return True
    if isinstance(v, (list, dict)) and len(v) == 0:
        return True
    return False


def load_json(path):
    with open(path, encoding="utf-8") as f:
        return json.load(f)


def as_list(data, label):
    if isinstance(data, dict):
        for key in ("records", "sources", "sites", "items"):
            if isinstance(data.get(key), list):
                return data[key]
        return [data]
    if isinstance(data, list):
        return data
    raise ValueError(f"{label} must be a JSON object or array")


def load_ontology(path):
    with open(path, encoding="utf-8") as f:
        onto = yaml.safe_load(f)
    if not isinstance(onto, dict):
        raise ValueError("ontology YAML is not a mapping")
    for key in ("enums", "entities"):
        if not isinstance(onto.get(key), dict):
            raise ValueError(f"ontology is missing '{key}' mapping")
    for ent in ENTITY_TYPES:
        spec = onto["entities"].get(ent)
        if not isinstance(spec, dict) or not isinstance(spec.get("required"), list):
            raise ValueError(f"ontology entity '{ent}' is missing a required-field list")
    return onto


def infer_type(rec, onto):
    explicit = rec.get(onto.get("rules", {}).get("entity_type_field", "entity_type"))
    if isinstance(explicit, str) and explicit.strip():
        for t in ENTITY_TYPES:
            if explicit.strip().lower() == t.lower():
                return t
        return None
    if "hazard_category" in rec or ("site_id" in rec and "record_id" in rec):
        return "Hazard"
    if any(k in rec for k in ("case_name", "outcome_category", "statutory_status", "court")) and "law" in rec:
        return "Law"
    if "source_id" in rec and "record_id" not in rec:
        return "Source"
    if any(k in rec for k in ("site_status", "coordinate_status", "layer")):
        return "Site"
    if "record_id" in rec and "source_ids" in rec and "name" in rec:
        return "Site"
    return None


class BannedChecker:
    def __init__(self, onto):
        banned = onto.get("banned_sources") or {}
        self.domains = [d.lower().strip() for d in banned.get("domains", [])]
        self.names = []
        for n in banned.get("names", []):
            n = str(n).strip()
            # short acronyms (ADL, NYT, CNN) are matched case-sensitively as whole words
            flags = 0 if (n.isupper() and len(n) <= 4) else re.IGNORECASE
            pat = r"(?<![\w])" + r"\s+".join(re.escape(p) for p in n.split()) + r"(?![\w])"
            self.names.append((n, re.compile(pat, flags)))

    def _host_banned(self, host):
        host = (host or "").lower().split(":")[0].rstrip(".")
        return [d for d in self.domains if host == d or host.endswith("." + d)]

    def check_value(self, value):
        hits = []
        if isinstance(value, (list, tuple)):
            for v in value:
                hits += self.check_value(v)
            return hits
        if isinstance(value, dict):
            for v in value.values():
                hits += self.check_value(v)
            return hits
        if not isinstance(value, str) or not value.strip():
            return hits
        text = value
        for m in re.finditer(r"https?://[^\s\"'<>)\]]+", text):
            for d in self._host_banned(urlparse(m.group(0)).hostname):
                hits.append(f"banned source domain '{d}'")
        # bare domains written without a scheme
        for d in self.domains:
            if re.search(r"(?<![\w.-])(?:[\w-]+\.)*" + re.escape(d) + r"(?![\w-])", text, re.IGNORECASE):
                hits.append(f"banned source domain '{d}'")
        for n, rx in self.names:
            if rx.search(text):
                hits.append(f"banned source '{n}'")
        return hits


def valid_url(u):
    if not isinstance(u, str):
        return False
    p = urlparse(u.strip())
    return p.scheme in ("http", "https") and bool(p.netloc) and "." in p.netloc


def check_dates(rec, date_fields, errors):
    for f in date_fields:
        if f not in rec or is_blank(rec[f]):
            continue
        v = rec[f]
        if not isinstance(v, str) or not ISO_DATE.match(v.strip()):
            errors.append(f"{f}: '{v}' is not an ISO date (YYYY-MM-DD)")
            continue
        try:
            _dt.date.fromisoformat(v.strip())
        except ValueError:
            errors.append(f"{f}: '{v}' is not a valid calendar date")


def check_enums(rec, onto, errors):
    enums = onto["enums"]
    for field, enum_name in FIELD_ENUMS.items():
        if field not in rec or is_blank(rec[field]):
            continue
        allowed = enums.get(enum_name) or []
        v = rec[field]
        if not isinstance(v, str) or normalize_status(v) not in allowed:
            errors.append(
                f"{field}: '{v}' is not an allowed {enum_name} value ({', '.join(map(str, allowed))})"
            )


def source_index(sources):
    idx = {}
    for s in sources:
        if isinstance(s, dict) and not is_blank(s.get("source_id")):
            idx[str(s["source_id"]).strip()] = s
    return idx


def validate_record(rec, onto, banned, sources_idx, sources_given, date_fields, src_fields, pos):
    errors = []
    if not isinstance(rec, dict):
        return {"record_id": f"#{pos}", "entity_type": None, "verdict": "REJECT",
                "errors": ["record is not a JSON object"]}
    etype = infer_type(rec, onto)
    rid = rec.get("record_id") or rec.get("source_id") or rec.get("id") or f"#{pos}"
    if etype is None:
        errors.append("cannot determine entity type (expected Source, Site, Hazard or Law)")
    else:
        spec = onto["entities"][etype]
        for f in spec["required"]:
            if f not in rec or is_blank(rec[f]):
                errors.append(f"missing required field '{f}'")
        check_enums(rec, onto, errors)
        check_dates(rec, date_fields, errors)

        if etype in PROVENANCE_TYPES:
            sids = rec.get("source_ids")
            if "source_ids" in rec and not is_blank(sids):
                if not isinstance(sids, list):
                    errors.append("source_ids must be a list of Source.source_id values")
                else:
                    for sid in sids:
                        if is_blank(sid):
                            errors.append("source_ids contains a blank entry")
                        elif sources_given:
                            src = sources_idx.get(str(sid).strip())
                            if src is None:
                                errors.append(f"source_id '{sid}' not found in sources")
                            else:
                                url_ok = valid_url(src.get("url"))
                                cite_ok = not is_blank(src.get("citation"))
                                if not (url_ok or cite_ok):
                                    errors.append(f"source '{sid}' has no valid URL or citation")
                                for e in dict.fromkeys(banned.check_value({k: src.get(k) for k in src_fields if k in src})):
                                    errors.append(f"source '{sid}': {e}")
            # inline single-source URL used by some records
            if is_blank(sids) and not is_blank(rec.get("source_url")):
                pass  # still missing source_ids (flagged above); nothing more to add

        if etype == "Source" and "url" in rec and not is_blank(rec.get("url")) and not valid_url(rec.get("url")):
            errors.append(f"url: '{rec.get('url')}' is not a valid http(s) URL")

        if etype == "Site" and rec.get("coordinate_status") == "missing":
            for c in ("latitude", "longitude"):
                if not is_blank(rec.get(c)):
                    errors.append(f"{c} must be blank when coordinate_status is 'missing'")

    # banned-source scan across the record's source-bearing and text fields
    seen = set()
    for k, v in rec.items():
        if k in ("notes", "summary", "revision_history") or k in src_fields or "source" in k:
            for e in dict.fromkeys(banned.check_value(v)):
                msg = f"{k}: {e}"
                if msg not in seen:
                    seen.add(msg)
                    errors.append(msg)

    return {"record_id": rid, "entity_type": etype,
            "verdict": "REJECT" if errors else "PASS", "errors": errors}


def run(args):
    try:
        onto = load_ontology(args.schema)
    except Exception as e:
        sys.stderr.write(f"Ontology error: {e}\n")
        return 1
    try:
        records = as_list(load_json(args.data), args.data)
    except Exception as e:
        sys.stderr.write(f"Records error: {e}\n")
        return 1

    sources_given = False
    sources_idx = {}
    source_results = []
    if args.sources:
        try:
            sources = as_list(load_json(args.sources), args.sources)
        except FileNotFoundError:
            if args.sources_optional:
                sources = None
            else:
                sys.stderr.write(f"Sources error: {args.sources} not found\n")
                return 1
        except Exception as e:
            sys.stderr.write(f"Sources error: {e}\n")
            return 1
        if sources is not None:
            sources_given = True
            sources_idx = source_index(sources)

    banned = BannedChecker(onto)
    date_fields = onto.get("date_fields") or DEFAULT_DATE_FIELDS
    src_fields = onto.get("source_url_fields") or DEFAULT_SOURCE_FIELDS

    results = [validate_record(r, onto, banned, sources_idx, sources_given, date_fields, src_fields, i)
               for i, r in enumerate(records)]

    # Also validate provided Source records themselves (reported on stderr, and a failing
    # source rejects nothing extra unless a record cites it; uncited bad sources still fail the run).
    bad_sources = []
    if sources_given:
        for i, s in enumerate(sources):
            res = validate_record(s, onto, banned, sources_idx, False, date_fields, src_fields, i)
            if res["entity_type"] != "Source":
                res["errors"].append("entry in sources file is not a Source record")
                res["verdict"] = "REJECT"
            if res["verdict"] == "REJECT":
                bad_sources.append(res)

    out = json.dumps(results, indent=2, ensure_ascii=False)
    print(out)
    if args.out:
        with open(args.out, "w", encoding="utf-8") as f:
            f.write(out + "\n")

    rejected = [r for r in results if r["verdict"] != "PASS"]
    ok = not rejected and len(results) == len(records) and len(records) > 0 and not bad_sources
    summary = f"{len(results) - len(rejected)} PASS, {len(rejected)} REJECT of {len(records)} record(s)"
    if bad_sources:
        summary += f"; {len(bad_sources)} invalid source(s): " + json.dumps(bad_sources, ensure_ascii=False)
    if not records:
        summary += "; no records found"
    sys.stderr.write(summary + "\n")
    return 0 if ok else 1


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    # allow running without the 'validate' subcommand for convenience
    if argv and argv[0] == "validate":
        argv = argv[1:]
    p = argparse.ArgumentParser(prog="validator-cli validate", description=__doc__,
                                formatter_class=argparse.RawDescriptionHelpFormatter)
    p.add_argument("-s", "--schema", required=True, help="ontology YAML")
    p.add_argument("-d", "--data", required=True, help="records JSON (object or list)")
    p.add_argument("--sources", help="sources JSON (list of Source records)")
    p.add_argument("--sources-optional", action="store_true",
                   help="do not fail if --sources path does not exist")
    p.add_argument("--out", help="write the JSON results to this file")
    args = p.parse_args(argv)
    return run(args)


if __name__ == "__main__":
    sys.exit(main())

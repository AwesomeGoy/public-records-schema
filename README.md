# public-records-schema

Canonical public-records ontology and validator for the **Desert Sunlight Project** sites:

- Dangerous Munitions Near Me (`AwesomeGoy/dangerousmunitionsnearme.com`)
- Buried Risk Reports (`AwesomeGoy/buriedriskreports.com`)
- ZombieLaws (`AwesomeGoy/zombielaws.org`)

This repository is the single source of truth for record structure. Site repos reference it; they do not keep their own copies of the rules.

## Files

| Path | Purpose |
| --- | --- |
| `schemas/public-records-ontology.yaml` | Canonical ontology: `Source`, `Site`, `Hazard`, `Law`, enums, required fields, provenance rule, banned sources |
| `schemas/validate-record-prompt.md` | Optional LLM semantic-review prompt (second pass only; never overrules the validator) |
| `validator/validate.py` | Deterministic Python 3 validator CLI (stdlib + PyYAML) |
| `validator/verify_quotes.py` | Verbatim quote verifier: checks each claim's quote appears on the cited page of its source document (stdlib; PDFs need `pdftotext`) |
| `tests/` | Unit tests and fixtures |
| `.github/workflows/validate-public-records.yml` | CI for this repo, and a reusable workflow (`workflow_call`) for the site repos |

## Core rules

- Never invent status labels outside the ontology enums.
- Every `Site`, `Hazard` and `Law` record needs a non-empty `source_ids` list pointing to primary sources.
- Blank means "no source found", never zero or a guess.
- Dates are `YYYY-MM-DD`.
- Never cite: Snopes, PolitiFact, NYT / New York Times, CNN, MSNBC, MS NOW, Fox News, Fox Business, LiveNOW from Fox, ADL / Anti-Defamation League, Bill Gates, Bill Clinton, Hillary Clinton, Al Gore.

## Run locally

```bash
pip install pyyaml
python3 validator/validate.py validate \
  -s schemas/public-records-ontology.yaml \
  -d data/records.json \
  --sources data/sources.json \
  --out validation-result.json
```

`records.json` may be one record object or a list. `--sources` is optional; when given, every `source_id` must resolve to a source with a valid URL or citation.

Output is a JSON array:

```json
[{ "record_id": "ZL-AZ-001", "entity_type": "Law", "verdict": "PASS", "errors": [] }]
```

Exit code `0` means every record passed and the result count matches the input count. Exit code `1` means at least one `REJECT`, an invalid source, or a load error.

Tests:

```bash
python3 -m unittest discover -s tests -v
```

## Verify quotes against source documents

`validator/validate.py` checks record *structure*. `validator/verify_quotes.py` adds the evidence gate:
no verbatim citation, no claim. A claim survives only if its `quote` appears word for word on the cited
`page` of the cited `document`. Matching ignores differences in Unicode form, quote-mark style
(straight vs curly), dash style, whitespace and letter case. Quotes that run across a page break are
dropped. Pairwise claims (`quote_a`/`quote_b`) must pass on both sides.

```bash
python3 validator/verify_quotes.py --claims claims.jsonl --docs docs/ \
  --survivors survivors.jsonl --dropped dropped.jsonl
```

- `--docs` is a folder of `.pdf`, `.txt`, `.md`, `.csv`, `.tsv` or `.json` files. PDF text is extracted page by page with `pdftotext` (poppler-utils); in text files, pages are separated by form feeds (`\f`), and a file with none counts as one page.
- `--claims` is JSONL. A single claim looks like
  `{"claim": "...", "document": "report.pdf", "page": 3, "quote": "..."}`;
  a pairwise claim uses `doc_a`, `page_a`, `quote_a`, `doc_b`, `page_b`, `quote_b`.
  Lines with `"status": "insufficient_evidence"` are skipped.
- `--survivors` and `--dropped` are optional JSONL outputs; dropped lines carry an `_errors` list explaining why.
- Exit code `0` means every checked claim survived, `1` means at least one was dropped, and `2` means a usage or load error.

This verifier is adapted from `kit/verify/claim_check.py` in [paidbyaustin/uncle-sam](https://github.com/paidbyaustin/uncle-sam),
MIT License, Copyright (c) 2026 Uncle Sam contributors. The MIT notice is reproduced in the file header.

## Wiring a site repo

1. Add a "Public Records Ontology (Single Source of Truth)" section to the repo's `AGENTS.md` linking to
   <https://github.com/AwesomeGoy/public-records-schema/blob/main/schemas/public-records-ontology.yaml>.
2. Add `.github/workflows/validate-public-records.yml` that calls the reusable workflow, scoped to the structured record files:

```yaml
name: Validate Public Records

on:
  pull_request:
    paths:
      - "data/records.json"
      - "data/sources.json"

permissions:
  contents: read

jobs:
  validate:
    uses: AwesomeGoy/public-records-schema/.github/workflows/validate-public-records.yml@main
    with:
      records_path: data/records.json
      sources_path: data/sources.json
```

The workflow uploads only `validation-result.json` as an artifact. No external validator server is needed.

# Financial PDF parsing and evidence-page retrieval

Q4.4 (`source-03-pdf-retrieval`) requires complete physical pages from original PDF bytes and exact page citations through
scoped Memory. The entry point is `powercontext.sources.pdf_pages`; see the [Memory guide](memory-layer.md) for usage.

## Contract and architecture

PowerContext models Sources, projections, Memory and citations separately. PDF ingestion follows those boundaries:

| Stage | Implementation and constraint |
| --- | --- |
| Original input | `PDFDocumentInput` accepts a nonblank document ID and complete PDF bytes; the digest covers those bytes |
| Parsing | `parse_pdf_document` returns every physical page, including blank pages; any failure raises `ValueError` for the whole document |
| Source identity | Document ID, complete SHA-256 and physical page number determine the Source name; revisions preserve older citations |
| Projection | `DOCUMENT_ID\nPAGE_TEXT`, with exactly three location fields in metadata; the CAPTURED Source retains the full page input |
| Persistence | Runtime ingestion stores observations; the configured pipeline writes text projections into Memory |
| Search | Only public scoped Memory APIs supply evidence; offline ranking returns citations to actual stored entries |
| Exact read | `memory.get` validates the revision, entry and entry version, retaining the original digest and physical page provenance |

These boundaries follow the [Source Definition RFC](../rfcs/1400_source_definition_and_observation_model.md) and
[Memory RFC](../rfcs/0014_memory_layer_design.md). Character recovery belongs to parsing. Financial inflections, abbreviations
and headings belong to query processing and ranking, without rewriting stored text. Physical page numbers start at one and
are independent of printed report pagination.

## Parsing

The environment's pypdf reads pages after page-tree, content-stream and compression validation. Permission-marked files
readable with an empty password are accepted. PDF `/ActualText` can replace encoded glyphs; recovery works on copies to
avoid changing shared font or Form resources. When plain extraction creates false interletter spaces, layout extraction
is considered only if characters and complete numbers survive. Pages without extractable text remain empty strings.

Absolute character positioning, font encodings and the lack of semantic table structure can produce different text
structures for visually similar pages. This motivates physical page boundaries and conservative recovery; see the
[pypdf extraction documentation](https://pypdf.readthedocs.io/en/stable/user/extract-text.html).
The implementation performs no OCR, model inference or online text completion.

## Retrieval

1. `memory.search` obtains the current Memory revision; `memory.list` supplies every active PDF page in the Scope.
   Deduplication by page Source precedes ranking, avoiding early exclusion by a fixed full-text candidate window.
2. Document labels and issuer headings identify named companies. Explicit filing years are distinct from metric periods.
   Uncertain identity keeps candidates available.
3. Ranking combines original-token and normalized-token BM25, sliding passages, financial phrases and bounded heading
   signals. Abbreviations and composite metrics expand into evidence needs, such as operating income and depreciation
   for EBITDA. Retrieval does not calculate answers.
4. The page budget covers independent financial inputs and discounts redundant text. Each returned `MemoryCitation`
   undergoes exact readback and identifies a different page.

The bounded index cache belongs to one Memory object, Scope and exact revision. Initial queries and revision changes
require a full read and rebuild; every query still scores candidate pages. Selecting K pages requires O(N K) term-set
comparisons for N candidates. Derived statistics never replace authoritative database entries.

## Public implementations and design choices

The following are implementation ideas verified in public source. No independently verifiable official Q4.4 scores were
found for these implementations; their existence does not establish quality thresholds.

| Public implementation | Relevant approach | Choice in this project |
| --- | --- | --- |
| [Point-yang/powercontext-competition, pinned source](https://github.com/Point-yang/powercontext-competition/blob/eea10e3568db51de8d0640742cf32c5618526b32/src/powercontext/sources/pdf_pages.py) | Conservative plain/layout comparison, compression validation and multiline statement headings | Parsing already records attribution; heading recognition should tolerate line wrapping while excluding navigation and prose references |
| [solelyer/OceanBase-CowComing](https://github.com/solelyer/OceanBase-CowComing/blob/main/src/powercontext/sources/_pdf_retrieval.py) | Financial expansion, BM25, company candidates and statement headings | Rank the complete scoped page inventory instead of truncating candidates too early |
| [Halcyon-Silvanus/OB_powercontext](https://github.com/Halcyon-Silvanus/OB_powercontext/blob/2026-competition/src/powercontext/sources/pdf_pages.py) | Full Memory listing, inflection normalization and multiple evidence channels | Combine evidence coverage with Source filtering, revision identity and page deduplication |

Document names, question IDs and known answers do not determine hardcoded pages. The implementation reads no gold,
preparsed text or evidence-page lists. Unconditional adjacent pages, numeric-density bonuses and large fixed statement
quotas can displace direct evidence, so these are not default admission rules.

## Validation and limits

Product regressions use constructed PDFs and public APIs to test parsing, actual SQLite ingestion, Runtime reopening,
Scope isolation, revisions and exact citations. Retrieval scenarios cover issuer disambiguation, numeric constraints,
financial terms, long pages and candidate budgets. Official public tests use all 503 pages of the PepsiCo 2022 10-K and
five original questions:

```bash
make -C competition test-pdf
PYTHONPATH=src competition/.venv/bin/python scripts/diagnose_pdf_retrieval.py \
  competition/challenges/source-03-pdf-retrieval/workload/public/cases.json \
  --output /tmp/pdf-audit.json
```

The diagnostic reads only original PDFs, document IDs and questions. It verifies stored text and citations after reopening
and reports page term counts and timings. Passing public behavior tests, readable citations or twenty returned pages do
not establish official quality: per-page term counts within 90%–110% of reference counts, evidence recall ≥0.95, annotated-page
F1 ≥0.95 and Recall@20 ≥0.70 on both splits require the organizer's independent reference data. No hidden score is inferred.

See the [official competition guide](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/README.md)
and [Q4.4 contract](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/challenges/source-03-pdf-retrieval/instruction.md)
for the fixed environment, baseline and submission requirements.

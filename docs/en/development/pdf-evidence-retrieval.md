# Financial PDF parsing and evidence-page retrieval

Q4.4 (`source-03-pdf-retrieval`) captures every physical page from original PDF bytes and retrieves exact page citations
from scoped Memory. The public module is `powercontext.sources.pdf_pages`. Install `powercontext[pdf]` for
`pypdf==6.19.0`; the competition environment already includes it. Parsing and retrieval work offline without models or OCR.

## Contracts and integration

The implementation follows the [Source Definition RFC](../rfcs/1400_source_definition_and_observation_model.md) and
[Memory RFC](../rfcs/0014_memory_layer_design.md): Source retains authoritative evidence, projections feed processing,
Memory persists versioned entries, and citations identify actual revisions, entries and entry versions.

```python
from powercontext.sources import SourceDefinitionRegistry, project_source_for_transport
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION,
    PDFDocumentInput,
    parse_pdf_document,
    search_pdf_pages,
)

pages = parse_pdf_document(PDFDocumentInput(document_id="annual-report", content=pdf_bytes))
registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
observations = [project_source_for_transport(registry, await registry.resolve(page)) for page in pages]
```

Register the Definition manifest, submit observations through Runtime ingestion to the desired Scope, and process them
with a pipeline that preserves each complete text projection. After reopening the Runtime:

```python
from powercontext.builtin.runtime import GetMemoryEntryRequest

memory = runtime.memory.for_scope(scope_id)
citations = await search_pdf_pages(memory, "How did operating cash flow change?", limit=20)
records = [await memory.get(GetMemoryEntryRequest(citation=citation)) for citation in citations]
```

Records retain their original Source references. Retrieval selects evidence pages; it does not calculate financial answers.

## Complete parsing and identity

- Parsing returns every physical page in order, numbered from 1, including blank pages with empty text.
- The file digest covers all input bytes. A Source name hashes an unambiguous encoding of
  `(document_id, document_sha256, page_number)`, keeping identities bounded and independent of delimiters or ID length.
  A revised file creates new identities; old citations continue to reference the original revision.
- Definition `pdf-page`, version `1`, creates CAPTURED Sources. Reading returns the complete `PDFPageInput`.
  The projection is exactly `DOCUMENT_ID\nPAGE_TEXT`; metadata contains only `document_id`, `document_sha256`, and `page_number`.
- Page-tree, text-stream and compression validation reject incomplete parsing atomically with `ValueError`.
  Permission-marked files readable with an empty password are accepted.
- `/ActualText` recovery uses an extraction copy, preserving glyph geometry, inherited Form fonts and shared resources.
  Layout extraction repairs obvious character spacing only when characters and complete numbers are conserved.
  Query expansion never changes the stored text.

Complete pages can exceed the ordinary Memory entry limit of 8 KiB. Text whose sources are exclusively `pdf-page` has
a 4 MiB limit; entries without sources or with mixed sources retain the 8 KiB limit. Memory service and canonical encoding
apply the same policy to writes, hashing, readback and index rebuilding. Existing content hashes remain unchanged.
Oversized evidence is rejected explicitly instead of truncating a page.

## Offline retrieval

Public `memory.search` reads the current revision; `memory.list` supplies active entries in that Scope.
Candidates are deduplicated by their actual page Source identity. Only entries with one PDF page source qualify;
mixed sources and cross-page aggregates are excluded. Full inventory avoids losing evidence at an FTS admission threshold
or a fixed candidate window before local ranking.

Ranking combines original-token and normalized-token BM25, sliding passages, general accounting phrases and statement headings.
Issuer and explicit report-year identification distinguish report years from metric periods. Compound financial metrics
introduce independent evidence needs, such as operating cash flow and capital expenditures. Selection balances relevance,
coverage and redundancy within the requested budget. Exact `memory.get` readback verifies every returned citation.

Derived lexical indexes are cached by Memory object, Scope and exact revision, with bounded retained terms and text bytes.
A changed revision rebuilds the index. Initial retrieval reads and tokenizes all active entries; each query still scores
page statistics, and choosing K pages performs O(N K) term-set comparisons. This design targets the challenge's thousand-page
scale and does not replace authoritative database records or promise constant retrieval cost.

## Public references

The [official challenge](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/challenges/source-03-pdf-retrieval/instruction.md)
and [execution environment](https://github.com/oceanbase/powercontext/blob/2026-competition/competition/README.md)
define offline inputs, complete extraction and exact readback.
[pypdf's extraction documentation](https://pypdf.readthedocs.io/en/6.19.0/user/extract-text.html)
explains plain/layout behavior, rotated text and positioned table content.

Public implementations supply useful comparisons, not independently verified competition scores:

- [solelyer/OceanBase-CowComing](https://github.com/solelyer/OceanBase-CowComing/blob/6df66b9b4001233c461539f1d6e6a8c18c28237c/src/powercontext/sources/_pdf_retrieval.py):
  multiple lexical queries, issuer identification, financial query expansion and BM25 reranking.
- [Akechi-goro-crow/Powercontext2026](https://github.com/Akechi-goro-crow/Powercontext2026/blob/109d23033093e7a73c2be21a8d8e9948a48f09cd/src/powercontext/sources/pdf_pages.py):
  real Memory listing, metric evidence decomposition, multiline headings and conservative word-boundary recovery.
- [Point-yang/powercontext-competition](https://github.com/Point-yang/powercontext-competition/blob/eea10e3568db51de8d0640742cf32c5618526b32/src/powercontext/sources/pdf_pages.py):
  guarded plain/layout comparison and compressed-stream integrity checks; the extraction module retains attribution.

The implementation does not read answers, gold, pre-parsed text or evidence-page labels, and does not hard-code reports or questions.

## Validation

```bash
uv run pytest -q tests/test_pdf_pages.py tests/test_pdf_actual_text.py tests/e2e/test_pdf_page_*.py
make -C competition test-pdf
PYTHONPATH=src competition/.venv/bin/python scripts/diagnose_pdf_retrieval.py \
  competition/challenges/source-03-pdf-retrieval/workload/public/cases.json \
  --output /tmp/pdf-audit.json
```

Product tests exercise constructed PDFs and real SQLite Runtime ingestion, retries, reopening, scope isolation,
historical citations and distinct-page limits. The diagnostic script consumes only original PDFs, document IDs and questions,
reporting per-page term counts, persistence and retrieval timing, and exact citations.
Official public tests use the complete 503-page PepsiCo filing and five questions.

One local WSL run with Python 3.12 and pypdf 6.19.0 persisted all 503 pages as 503 Memory entries:
parsing took 35.86 seconds and ingestion plus processing 17.61 seconds. The first query took 1.09 seconds;
the remaining four took 0.68–0.86 seconds. Total process time was 67.88 seconds with peak RSS of 192.1 MiB,
and all 100 returned citations passed exact readback. This host run was not constrained to the competition
container quota and does not establish full 1151-page or OceanBase backend performance.

Public self-tests cannot measure unpublished reference labels. Per-page counts within 90%–110%, evidence recall ≥0.95,
full-page F1 ≥0.95, and Recall@20 ≥0.70 separately on public and hidden sets require the organizers' independent reference data.

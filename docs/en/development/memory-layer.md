# Using the Builtin Memory layer

The Builtin Memory family stores reusable entries as immutable Artifact revisions. The `builtin` extra includes the
complete runtime and both supported database integrations. Remote applications should use the Server API described in the
[remote access guide](remote-access-implementation.md).

## Select a database

Install the built-in implementation:

```bash
uv add "powercontext[builtin]"
```

SQLite is the default. `open_builtin_runtime()` owns the selected database profile and returns the same
`BuiltinRuntime` interface for either database:

```python
from powercontext.builtin.artifacts.memory import MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    RememberMemoryRequest,
    open_builtin_runtime,
)


async def save_note() -> None:
    config = BuiltinConfig(
        database=SQLiteConfig(url="sqlite+aiosqlite:///powercontext.db")
    )
    async with open_builtin_runtime(config) as runtime:
        result = await runtime.memory.for_scope("project-alpha").remember(
            RememberMemoryRequest(
                entries=(
                    MemoryEntryInput(
                        kind="decision",
                        text="Use one composition root for the process.",
                    ),
                )
            )
        )
        assert result.memory_ref.revision == 1
```

The scope ID selects an isolated Source journal, Memory lifecycle, and Trigger cursor within the database.

## Write and evolve entries

`ScopedMemoryApplication.remember()` accepts explicit `MemoryEntryInput` values. Source-based extraction follows a
separate path: capture Sources, then flush the pending Source window with a configured candidate pipeline.

The result contains the new immutable Memory reference and the changed entry. Use its citation for later mutations:

```python
from powercontext.builtin.runtime import ReviseMemoryEntryRequest

memory = runtime.memory.for_scope("project-alpha")
entries = await memory.list()
current = entries.entries[0]
revised = await memory.revise(
    ReviseMemoryEntryRequest(
        citation=current.citation,
        kind=current.entry.kind,
        text="Use PowerContext as the only composition root.",
        reason="Clarify ownership.",
    )
)
```

`retire()` marks an entry inactive without deleting immutable content. `changes()` returns compact revision changes.
Expected revisions and citations preserve optimistic concurrency without requiring callers to rebuild references.

## Capacity and tombstone compaction

`await runtime.memory.for_scope(scope_id).capacity()` reports the current head's active entries, total manifest
entries, exact canonical content bytes, eligible tombstones, budget, and exceeded dimensions. The direct service
method `await service.capacity(memory)` measures the exact Revision supplied. Remote callers use
`POST /v1/memory/capacity` with `{"scope_id": "project-alpha"}`, or
`PowerContextClient.get_memory_capacity(GetMemoryCapacityRequest(scope_id="project-alpha"))`.
A Scope without a Memory returns 404; reading capacity does not create one.
MCP exposes the same read as `get_memory_capacity`, with read-only and idempotent annotations.
Tombstone eligibility can load complete manifests across the configured recovery window (10 Revisions by default),
in addition to reading the target Revision. Read and decode cost scales with their combined size. Use this operation
for explicit capacity inspection, not frequent polling; it is not a constant-cost counter.

`RuntimeConfig` supplies deployment-wide defaults:

| Setting | Default |
| --- | --- |
| `memory_max_active_entries` | 5,000 |
| `memory_max_manifest_entries` | 10,000 |
| `memory_max_manifest_bytes` | 4,194,304 |
| `memory_compaction_enabled` | `False` |
| `memory_compaction_min_tombstone_revisions` | 10 |
| `memory_max_history_revisions` | 100 |

The capacity defaults bound growth of each Revision; they do not guarantee append latency or cap total database size.
Retained historical manifests keep accumulating. Tune deployment budgets against representative backend measurements.

Active-entry limits cannot exceed manifest-entry limits. Explicit writes, extraction, and generic Artifact management
share the budget. A write is refused only when it exceeds a limit and increases that dimension relative to the base.
The deterministic priority is bytes, manifest entries, then active entries. HTTP returns
`409 memory_capacity_exceeded` with `dimension`, `limit`, and `observed`; the rejected write persists no content.
`manifest_bytes` includes the complete canonical Revision content, including its changes and reasons.

`forget()` and `organize()` remain available over budget. `reactivate()` checks active-entry growth only.
Compaction removes aged, untagged inactive entries from the current manifest. Set
`RuntimeConfig(memory_compaction_enabled=True)` when constructing the Runtime to permit explicit in-process commits.
This flag does not schedule or automatically trigger compaction. Call the scoped Runtime entry point to preview and
commit, using the preview's Revision to reject a head that has changed:

```python
scoped = runtime.memory.for_scope(scope_id)
preview = await scoped.compact(dry_run=True, limit=100)
result = await scoped.compact(limit=100, expected_revision=preview.memory.revision)
```

Direct service callers can construct `MemoryService` with `MemoryCompactionPolicy(enabled=True)` and call
`service.compact(memory, ...)` against an exact Memory Revision. No HTTP, MCP, or CLI compaction operation is provided.

A preview works while compaction is disabled and writes no Revision. Eligibility counts completed Revision advances:
an entry deactivated at Revision 2 qualifies at Revision 12 with the default age of 10. Reactivation and a subsequent
deactivation restart the window. Only this recent window is read. No-op maintenance does not advance the Revision;
if every tombstone is too recent, explicitly configure `memory_compaction_min_tombstone_revisions=0` (or
`MemoryCompactionPolicy(enabled=True, min_tombstone_revisions=0)`) to preview and compact immediately. Zero bypasses
only the recovery window: active entries and tagged tombstones remain protected. Keep the default window unless
immediate recovery is needed, because a compacted entry cannot be reactivated.
Tags protect inactive entries; a tag added during compaction aborts the transaction with
`CapabilityNotSupportedError("compaction-tag-conflict")` so the caller can preview again.

Compaction preserves all entry bodies, prior Revisions, and exact citations. A removed entry cannot be reactivated or
listed in the current manifest. Each removal records the additive `compact` change operation; update consumers that
exhaustively enumerate change operations before enabling compaction. Compaction is available in process only.
`reclaimed_bytes` is the signed difference between complete canonical contents. New audit records or a long reason
can outweigh a small directory reduction; subsequent revisions no longer carry those compaction records.

`MemoryService.revisions(memory, since_revision=0, through_revision=None)` reads the interval
`(since_revision, through_revision]`, defaulting to the current head as the upper bound. It refuses intervals longer
than `memory_max_history_revisions` with `CapabilityNotSupportedError("history-window")` before expanding them.
For example, `through_revision=1` still reads the first Revision of a Memory with more than 100 Revisions, and
`since_revision=100, through_revision=200` reads its next 100. Results are never silently truncated.
The default 100 Revisions can already contain about 400 MiB of
canonical content near the 4 MiB budget, before object overhead. This is a read fan-out bound, not a hard memory limit;
lowered budgets and relief operations can leave Revisions above the byte budget. Increase the configurable history
limit only when the caller can afford the complete snapshots. This bound does not paginate `entries()` or `changes()`.

## Search, expand, and cite

SQLite and OceanBase both initialize a full-text index, so either database can search without an embedding model:

```python
from powercontext.builtin.runtime import SearchMemoryRequest

result = await runtime.memory.for_scope("project-alpha").search(
    SearchMemoryRequest(query="composition root", mode="fts")
)
```

Each hit contains the exact Memory revision, entry identity, and entry version used for ranking. The Runtime returns
the same citation fields through list and exact-read operations.

`mode="auto"` chooses the strongest available mode and can fall back to FTS if query embedding is temporarily
unavailable. Explicit `vector` and `hybrid` requests fail when the configured profile does not provide that
capability.

## Enable SQLite vector search

SQLite vector search is enabled when an embedding model is supplied. The `powercontext[builtin]` extra bundles
`sqlite-vec`, so no extension path or separate native-library installation is required:

```python
config = BuiltinConfig(
    database=SQLiteConfig(url="sqlite+aiosqlite:///powercontext.db")
)
async with open_builtin_runtime(
    config,
    embedding_model=embedding_model,
) as runtime:
    ...
```

The SQLite profile composes FTS5 and sqlite-vec strategies. It reports `fts`, `vector`, and `hybrid` through Memory
capabilities.
Stored projections and query vectors must use the same `EmbeddingProfile`, including model name, dimension, distance,
and normalization. Changing that profile requires rebuilding projections before vector search resumes.

Call `MemoryService.rebuild_projections()` to reconstruct derived search data from authoritative Memory revisions.
Revision and entry tables remain the source of truth.

## Use OceanBase persistence

Select OceanBase with `OceanBaseConfig`. No Server or Runtime code changes:

```python
from pydantic import SecretStr

from powercontext.builtin.persistence.oceanbase import OceanBaseConfig
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_runtime

config = OceanBaseConfig(
    url=SecretStr(
        "mysql+aoceanbase://user:password@127.0.0.1:2881/powercontext?charset=utf8mb4"
    )
)

async with open_builtin_runtime(
    BuiltinConfig(database=config),
    embedding_model=embedding_model,
) as runtime:
    memory = runtime.memory.for_scope("project-alpha")
```

The OceanBase profile uses the same index composition as SQLite. Its full-text strategy is always available. Supplying
an embedding model adds a `VECTOR` projection and HNSW strategy, enabling `vector` and `hybrid` modes. SQLite FTS5 and
OceanBase FULLTEXT therefore serve the same Runtime and Server search calls; sqlite-vec and HNSW do the same for vector
search.

## Capture PDF page evidence

`powercontext.sources.pdf_pages` reads original PDF bytes with the environment's `pypdf` package.
See the [PDF evidence retrieval design](pdf-evidence-retrieval.md) for the contract, public implementation references and validation limits:

```python
from powercontext.sources import SourceDefinitionRegistry, project_source_for_transport
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION, PDFDocumentInput, parse_pdf_document, search_pdf_pages,
)

pages = parse_pdf_document(PDFDocumentInput(document_id="company-annual-report", content=pdf_bytes))
registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
observations = tuple([
    project_source_for_transport(registry, await registry.resolve(page)) for page in pages
])
# Register the definition manifest and submit observations through Runtime ingestion.
# Process their text-evidence projections through the configured Memory pipeline.
citations = await search_pdf_pages(runtime.memory.for_scope(scope_id), question, limit=20)
```

Parsing returns every physical page in order, including blank pages. It completes before returning a tuple; unreadable,
corrupt or password-protected input fails with `ValueError`. Page-tree validation rejects inconsistent subtree counts,
invalid children and repeated or cyclic nodes before extraction. Empty-password permissions are supported. Text extraction
uses no OCR, expands standard Unicode ligatures, and honors the replacement text of marked PDF spans without truncating
page content or changing numeric values. Form recovery preserves the caller's selected font even when local resources
reuse that font name. Predefined composite-font encodings supported by the locked pypdf can carry
replacement text without an embedded character map. Shared page and Form resources remain unchanged. Each captured Source retains its document
ID, SHA-256 of the full original PDF, one-based physical page number and full text. Its identity includes all three
location fields, so file revisions cannot overwrite earlier evidence. The standard text projection is the document ID,
a newline and page text; its metadata contains only `document_id`, `document_sha256` and `page_number`.

`search_pdf_pages` searches the original question through public scoped `memory.search` in `fts` mode with `limit=1`
to obtain the current `memory_ref`, including when there are no lexical hits. On the first query or after that revision
changes, public `memory.list` supplies all active entries with exactly one PDF Source. These records form the complete
page candidate pool, retaining their stored revision and entry-version identities. Candidates therefore remain eligible
for offline normalization even when FTS cannot match their document labels or question wording.

A weak-reference cache reuses page terms, document frequencies and sliding passages for the same Memory object, Scope
and exact revision. It retains at most four Memory objects, with aggregate budgets of 500,000 token occurrences and
16 MiB of original UTF-8 entry text. These budgets bound retained corpus inputs, not total process memory. An oversized
corpus remains searchable but is not cached; its statistics are rebuilt for each query. The cache stores derived data,
and Memory remains the authoritative source of entries and citations.

Multiple Memory entries citing the same page are collapsed before corpus statistics and ranking. Ranking combines surface
and stemmed terms, local passages, financial phrases and bounded heading scores. D&A, P&L and capex are expanded before
tokenization; accounting qualifiers such as unadjusted are retained. Repeated passage terms count once, and normalization
does not amplify near-zero IDF boilerplate. Document labels and identifying company headings establish the issuer scope
before page ranking. Explicit issuer declarations can identify another company in an opaque-ID document for a comparison.
Document labels and body declarations use longest-name disambiguation, so a company-name prefix does not admit a different
issuer unless the question mentions it independently. Recognized issuers remain eligible together for a multi-company question; unrecognized identities
fall back to the full corpus. Generic file identifiers and topic overlap do not establish company identity. An explicit
filing or annual-report year takes precedence over a metric's fiscal year, while opaque identities remain eligible when
their report year is unknown. Digits in an arbitrary document ID are not a report year: the year must accompany a report
designation such as an annual report or 10-K. Numeric query terms, including single digits, remain available for matching amounts,
durations and maturity dates. A shared number alone does not admit a page for an otherwise unmatched topic. Headings
never receive unconditional priority.

Statement headings may occupy two or three adjacent lines; complete title matching excludes prose cross-references.
`investment` remains a searchable financial topic, while the query phrase `investment analyst` is treated as role context.
The final page set balances relevance, additional financial metric coverage and textual redundancy. Exact `memory.get`
reads verify returned citations on every query. Index construction and storage grow with candidate text size; each query
still scores the candidate pages. Selecting K pages retains each candidate's maximum similarity to the selected pages
and updates it only for newly selected pages, using O(N K) set comparisons and O(N) additional scores for N candidates.
No model or external service is used. Passing public functional
tests or returning valid, nonempty citations does not establish the official parsing-quality or evidence-recall thresholds.

From the repository root, an environment with the competition dependencies can generate a local diagnostic report:

```bash
PYTHONPATH=src competition/.venv/bin/python scripts/diagnose_pdf_retrieval.py \
  competition/challenges/source-03-pdf-retrieval/workload/public/cases.json \
  --output /tmp/pdf-audit.json
```

The diagnostic reads only document IDs, original PDF paths and questions, not answers or evidence labels. It ingests pages
into temporary SQLite storage and reopens it before retrieval. The report records per-page token counts, parsing and search
times, physical page locations, digests and exact citations, and checks the retrieved text. Temporary storage is removed;
the JSON report remains. Official token coverage, F1 and Recall@20 require independent reference evidence and are not
computed or inferred from citation counts.

## Use seekdb hybrid candidates

With `SeekDBConfig` and a matching embedding model, Memory `hybrid` searches obtain FULLTEXT and vector candidates
in one database statement. Each branch applies Scope, Memory identity, optional tag filters and its candidate limit
before `UNION ALL`. The result retains separate channel rankings for the existing admission and reciprocal-rank
fusion rules. FULLTEXT uses the native text index; vectors use HNSW approximate nearest neighbors, with optional tag
filters inside the vector branch. `fts` and `vector` requests use their existing paths.

Candidate reads use the caller's `AsyncConnection` and the existing projection tables. Head validation and vector
completeness checks still run, so one candidate statement does not mean one SQL statement for the entire search.
An unchanged projection may carry an older revision; citations use the requested, validated current Memory head.
Append, revision, forget and reactivate retain the existing transactional projection updates and exact history reads.

This reduces candidate round trips. End-to-end latency and retrieval quality still depend on the workload and backend;
a single statement alone does not establish a latency improvement.

## Start processing by Source count

With native generation workers configured, `RuntimeConfig` can enable independent count triggers:

```python
from powercontext.builtin.runtime import RuntimeConfig

policy = RuntimeConfig(
    memory_source_count_threshold=3,
    topic_memory_source_count_threshold=5,
    source_window_limit=1,
)
```

Both thresholds default to `None`. Values must be positive integers; booleans, strings and floats are rejected.
For each Scope and Family, the count is the journal head minus that processor's last successfully committed Source
cursor. Repeated captures and receipt trust upgrades retain their original journal position. Lineage-only Sources
count toward admission while remaining excluded from generation evidence.

A count threshold or the existing time condition can accept work. Explicit Memory and Topic Memory `flush()` calls
bypass the threshold. Memory processes one window, then evaluates the remaining count again. For example, threshold
3 and window limit 1 consume one of three pending Sources and leave two waiting. Topic Memory finishes the windows
of its already accepted target. Accepted work retains existing retry behavior even when its remaining count falls
below the threshold, and committed cursors and invocation intents survive reopening the database.

Count-enabled bindings discover work through metadata reconciliation, independently of processing schedules. A
reconciliation pass visits all journal Scopes in pages of at most 100, with batched cursor reads and no Source body
reads. Its work therefore grows with the number of journal Scopes. Completed passes are separated by one second;
existing worker capacity, backoff and fencing still govern execution.

## Withdraw and restore dependent evidence

Register an immutable dependency graph with `runtime.lifecycle.for_scope(scope_id)`. Capture Sources and create
Memory entries and Topic Memory revisions before registering their exact references. Parents must already be
registered, and every derived node uses either `all` or `any` support for its entire body:

```python
from powercontext.builtin.runtime.source_lifecycle import SourceLifecycleEvent

lifecycle = runtime.lifecycle.for_scope(scope_id)
await lifecycle.register_source("source-a", source_ref, revision=3)
await lifecycle.register_memory("fact-a", citation, parents=("source-a",), policy="all")
await lifecycle.register_topic("topic-a", artifact_ref, parents=("fact-a",), policy="any")
active_ids = await lifecycle.apply(SourceLifecycleEvent(
    node_id="source-a", revision=3, sequence=1, available=False, reason="Source withdrawn"
))
audit_reference = await lifecycle.resolve("fact-a", purpose="audit")
```

Each Source has an independent lifecycle revision and increasing event sequence. Exact replays are idempotent;
older sequences, conflicting replays and revision mismatches fail. Restore the Source with a higher sequence and
`available=True`. Registration immediately reflects current parent availability, including registration after a
withdrawal. Graphs and progress are isolated by Scope and survive reopening the database.

Unavailable Memory entries use native inactive state. Restoration retains their original entry version IDs.
Topic eligibility filters lexical and vector candidates before ranking limits; its authoritative content and
projections remain stored. Both searches and Context assembly follow these states. `generation` resolution rejects
unavailable nodes, while `audit` returns the original reference for exact historical reading.

Each registration or event joins graph updates and native Memory state changes in one database transaction. A
failed write rolls back the whole operation; retry the same event after repairing the failure. Successful replays
do not add Memory revisions. Each event reads the registered graph for its Scope and the current manifests of its
controlled Memory artifacts; work grows with those graph and manifest sizes. Topic eligibility queries read only
unavailable artifact identities through a Scope/state index. The lifecycle service assumes one writer per Scope,
immutable registrations and no external edits to bound Memory body versions.

## Select query-relevant original evidence

Set `PrepareContextRequest.evidence_selection=True` to select literal Memory fragments for the current query:

```python
from powercontext.builtin.runtime import PrepareContextRequest

prepared = await runtime.context.for_scope(scope_id).prepare(PrepareContextRequest(
    query="sensor calibration temperature",
    max_bytes=1400,
    evidence_selection=True,
))
```

The option defaults to `False` in Runtime and HTTP requests. The selection mode uses only Memory candidates and
the `BEGIN_POWERCONTEXT_PREPARED_CONTEXT_V1` JSON envelope, including when `assembly` or `include_code` is supplied.
Normal preparation retains its existing format and selection behavior when the option is off.

`PreparedContextBuilder.build_scopes_result()` exposes its chosen intervals as `build.fragments`. Each fragment
contains the exact scoped `MemoryEntryAddress`, half-open Python character offsets `start` and `end`, and the
unchanged slice `entry.text[start:end]`. Origins and rendered items correspond one for one. Each JSON item contains
the original scoped citation, `content`, `start` and `end`; the trust policy and `untrusted_history` designation remain.

Selection ranks sentences with local term statistics, query coverage and word-form normalization. It merges nearby
intervals and spends remaining capacity on adjacent original text. Long sentences can contribute query-centered
literal windows. Every fit measures the whole UTF-8 rendering, including escaped JSON, citation fields, offsets,
policy and envelope. An unaffordable citation can produce an empty result. Selection performs no model or network
calls and does not alter the stored Memory version or replace evidence with a generated summary.

## Operational checks

Before serving requests, verify:

- the selected profile opens and initializes successfully;
- each tenant or project maps to the intended scope ID;
- scheduled extraction has a candidate pipeline;
- SQLite vector search has a matching embedding model;
- OceanBase vector search has a matching embedding model;
- capability responses match the indexes actually initialized;
- database and scheduler resources close with the process lifecycle.

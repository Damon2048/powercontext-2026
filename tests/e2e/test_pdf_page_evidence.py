# Copyright (c) 2026 OceanBase.
#
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at
#
# http://www.apache.org/licenses/LICENSE-2.0
#
# Unless required by applicable law or agreed to in writing, software
# distributed under the License is distributed on an "AS IS" BASIS,
# WITHOUT WARRANTIES OR CONDITIONS OF ANY KIND, either express or implied.
# See the License for the specific language governing permissions and
# limitations under the License.

from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    GetMemoryEntryRequest,
    RememberMemoryRequest,
    SubmitSourceObservation,
    open_builtin_contexts,
    open_builtin_runtime,
)
from powercontext.builtin.scope import ScopeDraft
from powercontext.sources import (
    SourceDefinitionRegistry,
    SourceObservation,
    TextEvidence,
    manifest_for_definition,
    project_source_for_transport,
)
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION,
    PDFDocumentInput,
    parse_pdf_document,
    search_pdf_pages,
)
from powercontext.sources.projections import TEXT_EVIDENCE_PROJECTION_KEY
from tests.test_pdf_pages import document


class _Pages:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        entries = []
        for source in request.sources:
            assert isinstance(source, SourceObservation)
            evidence = TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY))
            for suffix in ("", "\nSecondary memory of this same page."):
                entries.append(
                    MemoryEntryInput(
                        kind="page",
                        text=evidence.content + suffix,
                        sources=(source,),
                    )
                )
        return tuple(entries)


def test_queries_distinct_pages_and_exact_citations_survive_restarts(tmp_path: Path) -> None:
    async def scenario() -> None:
        registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
        reports = (
            (
                "NORTHSTAR_2025_10K",
                document(
                    "Geographic operations: international countries and markets include Norway and Chile in 2025.",
                    "Legal proceedings and litigation contingencies: the 2025 lawsuit remains pending.",
                    "Consolidated income and cash flows 2025: operating income 123; depreciation amortization 45; revenue 900.",
                    "",
                ),
            ),
            (
                "NOVA_2025_10K",
                document(
                    "Geographic operations 2025: international countries and markets include Japan.",
                    "Legal proceedings and litigation 2025: settled all lawsuits.",
                ),
            ),
        )
        observations, pages_by_name = [], {}
        for document_id, raw in reports:
            for page in parse_pdf_document(PDFDocumentInput(document_id=document_id, content=raw)):
                observation = project_source_for_transport(registry, await registry.resolve(page))
                observations.append(observation)
                pages_by_name[observation.name] = page
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'pdf.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_Pages()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Reports", summary="Raw pages", idempotency_key="reports")
            )
            other = await runtime.scopes.create(ScopeDraft(title="Other", summary="Isolated", idempotency_key="other"))
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            for observation in (*observations, observations[0]):
                await runtime.ingestion.submit(
                    SubmitSourceObservation(scope_id=scope.scope_id, observation=observation)
                )
            await runtime.ingestion.submit(
                SubmitSourceObservation(scope_id=other.scope_id, observation=observations[-1])
            )
            memory = runtime.memory.for_scope(scope.scope_id)
            for _ in range(len(observations) + 1):
                await memory.flush()
            assert not (await memory.flush()).processed
            # Text resembling a page but lacking a captured PDF Source cannot become a page citation.
            await memory.remember(
                RememberMemoryRequest(
                    entries=(
                        MemoryEntryInput(
                            kind="unbound",
                            text="NORTHSTAR_2025_10K\nLegal proceedings litigation lawsuit countries markets " * 5,
                        ),
                    )
                )
            )
            await runtime.memory.for_scope(other.scope_id).flush()

        saved = []
        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            cases = (
                ("Which countries does Northstar operate in during FY2025?", "NORTHSTAR_2025_10K", 1),
                ("What legal battles involve Northstar in FY2025?", "NORTHSTAR_2025_10K", 2),
                ("What is Northstar EBITDA in FY2025 including D&A?", "NORTHSTAR_2025_10K", 3),
                ("Where are Nova geographic operations in FY2025?", "NOVA_2025_10K", 1),
            )
            for question, document_id, page_number in cases:
                citations = await search_pdf_pages(memory, question, limit=1)
                assert len(citations) == 1
                entry = (await memory.get(GetMemoryEntryRequest(citation=citations[0]))).entry
                page = pages_by_name[entry.sources[0].source_id]
                assert (page.document_id, page.page_number) == (document_id, page_number)
                saved.append((citations[0], entry.text, entry.sources[0]))
            citations = await search_pdf_pages(memory, "Northstar legal litigation countries markets 2025", limit=20)
            assert citations
            source_ids = []
            for citation in citations:
                entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                assert len(entry.sources) == 1 and entry.sources[0].source_type == "pdf-page"
                source_ids.append(entry.sources[0].source_id)
            assert len(source_ids) == len(set(source_ids))
            assert await search_pdf_pages(memory, "qzxunfindable", limit=20) == ()
            isolated = await search_pdf_pages(runtime.memory.for_scope(other.scope_id), "legal proceedings", limit=20)
            assert len(isolated) == 1
            with pytest.raises(ValueError):
                await search_pdf_pages(memory, "legal", limit=True)
            with pytest.raises(ValueError):
                await search_pdf_pages(memory, " ")

        async with open_builtin_runtime(config) as runtime:
            for citation, text, source_ref in saved:
                entry = (
                    await runtime.memory.for_scope(scope.scope_id).get(GetMemoryEntryRequest(citation=citation))
                ).entry
                assert entry.text == text and entry.sources == (source_ref,)
        async with open_builtin_contexts(config) as contexts:
            journal = await (await contexts.get(scope.scope_id)).sources.journal.entries()
            assert len(journal) == len(observations)
            for item in journal:
                page = pages_by_name[item.source_ref.source_id]
                assert isinstance(item.source, SourceObservation)
                evidence = TextEvidence.model_validate(item.source.projection(TEXT_EVIDENCE_PROJECTION_KEY))
                assert evidence.content == f"{page.document_id}\n{page.text}"
                assert evidence.metadata == {
                    "document_id": page.document_id,
                    "document_sha256": page.document_sha256,
                    "page_number": page.page_number,
                }

    asyncio.run(scenario())


def test_large_report_retains_late_evidence(tmp_path: Path) -> None:
    async def scenario() -> None:
        # More than a candidate window of repeated boilerplate must not exclude the
        # actual evidence before reranking. The section begins late on its physical page.
        boilerplate = "Cobalt 2025 legal proceedings litigation lawsuit antitrust " * 12
        noise = "Internal procedural appendix about contracts, storage and administrative details. " * 90
        target = (
            noise
            + "\nItem 3. Legal Proceedings.\nAn antitrust lawsuit was settled in 2025 without admitting liability."
        )
        raw = document(*(f"Exhibit {index}\n{boilerplate}" for index in range(180)), target)
        pages = parse_pdf_document(PDFDocumentInput(document_id="COBALT_GROUP_2025_10K", content=raw))
        registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
        observations = tuple([project_source_for_transport(registry, await registry.resolve(page)) for page in pages])
        expected = observations[-1].name
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'large-pdf.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_Pages()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Large report", summary="Whole pages", idempotency_key="large")
            )
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            for observation in observations:
                await runtime.ingestion.submit(
                    SubmitSourceObservation(scope_id=scope.scope_id, observation=observation)
                )
            memory = runtime.memory.for_scope(scope.scope_id)
            for _ in range(len(observations) + 1):
                if not (await memory.flush()).processed:
                    break
            assert not (await memory.flush()).processed
        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            for limit in (1, 20):
                citations = await search_pdf_pages(
                    memory, "What happened in the Cobalt Group FY2025 antitrust lawsuit?", limit
                )
                assert 0 < len(citations) <= limit
                records = [await memory.get(GetMemoryEntryRequest(citation=citation)) for citation in citations]
                assert expected in {record.entry.sources[0].source_id for record in records}
                assert len({record.entry.sources[0].source_id for record in records}) == len(records)
            assert await search_pdf_pages(memory, "Cobalt Group 2025 quuxunmatched") == ()

    asyncio.run(scenario())


def test_complete_long_pdf_pages_survive_hash_validation_restart_and_index_rebuild(tmp_path: Path) -> None:
    async def scenario() -> None:
        text = "Financial evidence 123.45 and retained detail. " * 500
        label = "LONG_REPORT_2025_10K"
        raw = document(text)
        page = parse_pdf_document(PDFDocumentInput(document_id=label, content=raw))[0]
        assert len(page.text.encode()) > 8192
        registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
        observation = project_source_for_transport(registry, await registry.resolve(page))
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'long.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_Pages()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Long page", summary="Evidence", idempotency_key="long")
            )
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            for _ in range(2):
                await runtime.ingestion.submit(
                    SubmitSourceObservation(scope_id=scope.scope_id, observation=observation)
                )
            memory = runtime.memory.for_scope(scope.scope_id)
            await memory.flush()
            assert not (await memory.flush()).processed
            citations = await search_pdf_pages(memory, "Financial evidence retained detail", 1)
            assert len(citations) == 1
            original = await memory.get(GetMemoryEntryRequest(citation=citations[0]))
            assert original.entry.text == f"{label}\n{text}".strip()
        async with open_builtin_contexts(config) as contexts:
            context = await contexts.get(scope.scope_id)
            memory_service = context.artifacts.memory
            head = await memory_service.head(context.artifacts.memory_artifact_id)
            bodies = await memory_service.entries(head)
            assert any(body.text == original.entry.text for body in bodies)
            await memory_service.rebuild_projections()
            assert (await memory_service.validate_citation(citations[0])).text == original.entry.text
            journal = await context.sources.journal.entries()
            assert len(journal) == 1
        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            assert (await memory.get(GetMemoryEntryRequest(citation=citations[0]))).entry == original.entry
            found = await search_pdf_pages(memory, "Financial evidence retained detail", 1)
            assert found == citations

    asyncio.run(scenario())


def test_actual_text_evidence_survives_source_transport_and_restart(tmp_path: Path) -> None:
    from tests.test_pdf_pages import actual_text_document

    async def scenario() -> None:
        registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
        pages = parse_pdf_document(PDFDocumentInput(document_id="MARKED_REPORT", content=actual_text_document("form")))
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'marked.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_Pages()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Marked text", summary="Evidence", idempotency_key="marked")
            )
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            for page in pages:
                observation = project_source_for_transport(registry, await registry.resolve(page))
                await runtime.ingestion.submit(
                    SubmitSourceObservation(scope_id=scope.scope_id, observation=observation)
                )
            memory = runtime.memory.for_scope(scope.scope_id)
            while (await memory.flush()).processed:
                pass
        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            for word in ("fine", "flow"):
                citations = await search_pdf_pages(memory, word, 1)
                assert len(citations) == 1
                entry = (await memory.get(GetMemoryEntryRequest(citation=citations[0]))).entry
                assert entry.text == f"MARKED_REPORT\n{word} 123"

    asyncio.run(scenario())

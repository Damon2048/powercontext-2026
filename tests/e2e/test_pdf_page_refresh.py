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

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    BuiltinRuntime,
    GetMemoryEntryRequest,
    RetireMemoryEntryRequest,
    ReviseMemoryEntryRequest,
    SubmitSourceObservation,
    open_builtin_runtime,
)
from powercontext.builtin.runtime.source_lifecycle import SourceLifecycleEvent
from powercontext.builtin.scope import ScopeDraft
from powercontext.sources import (
    SourceDefinitionRegistry,
    SourceObservation,
    SourceRef,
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


class _PageEvidence:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        entries = []
        for source in request.sources:
            assert isinstance(source, SourceObservation)
            evidence = TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY))
            entries.append(MemoryEntryInput(kind="page", text=evidence.content, sources=(source,)))
        return tuple(entries)


async def _capture_page(runtime: BuiltinRuntime, scope_id: str, document_id: str, text: str) -> SourceRef:
    registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
    page = parse_pdf_document(PDFDocumentInput(document_id=document_id, content=document(text)))[0]
    observation = project_source_for_transport(registry, await registry.resolve(page))
    receipt = await runtime.ingestion.submit(SubmitSourceObservation(scope_id=scope_id, observation=observation))
    memory = runtime.memory.for_scope(scope_id)
    while (await memory.flush()).processed:
        pass
    return receipt.source_ref


def test_pdf_queries_refresh_after_new_pages_and_body_revisions(tmp_path) -> None:
    async def scenario() -> None:
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'updates.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_PageEvidence()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Reports", summary="Refresh", idempotency_key="reports")
            )
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            source = await _capture_page(runtime, scope.scope_id, "ASTER_2025_10K", "Quartz supply commitments 10.")
            memory = runtime.memory.for_scope(scope.scope_id)
            original = (await search_pdf_pages(memory, "Aster quartz commitments", 1))[0]
            assert await search_pdf_pages(memory, "Aster quartz commitments", 1) == (original,)
            assert await search_pdf_pages(memory, "Aster sapphire warranty", 1) == ()

            added = await _capture_page(
                runtime, scope.scope_id, "ASTER_2025_EXHIBIT", "Sapphire warranty obligations 20."
            )
            found = await search_pdf_pages(memory, "Aster sapphire warranty", 1)
            assert len(found) == 1
            assert (await memory.get(GetMemoryEntryRequest(citation=found[0]))).entry.sources == (added,)

            current = next(record for record in (await memory.list()).entries if record.entry.sources == (source,))
            revised = await memory.revise(
                ReviseMemoryEntryRequest(
                    citation=current.citation,
                    kind="page",
                    text="ASTER_2025_10K\nEmerald purchase obligations 30.",
                )
            )
            assert revised.entry is not None
            assert await search_pdf_pages(memory, "Aster quartz commitments", 1) == ()
            assert await search_pdf_pages(memory, "Aster emerald purchase", 1) == (revised.entry.citation,)
            assert (await memory.get(GetMemoryEntryRequest(citation=original))).entry.text.endswith(
                "Quartz supply commitments 10."
            )
        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            assert (await memory.get(GetMemoryEntryRequest(citation=original))).entry.text.endswith(
                "Quartz supply commitments 10."
            )
            assert await search_pdf_pages(memory, "Aster emerald purchase", 1) == (revised.entry.citation,)

    asyncio.run(scenario())


def test_pdf_queries_drop_retired_pages_and_refresh_an_empty_head(tmp_path) -> None:
    async def scenario() -> None:
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'retired.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_PageEvidence()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Reports", summary="Retire", idempotency_key="reports")
            )
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            await _capture_page(runtime, scope.scope_id, "ASTER_2025_10K", "Quartz supply commitments 10.")
            memory = runtime.memory.for_scope(scope.scope_id)
            original = (await search_pdf_pages(memory, "Aster quartz commitments", 1))[0]
            await memory.retire(RetireMemoryEntryRequest(citation=original, reason="Evidence retired"))
            assert await search_pdf_pages(memory, "Aster quartz commitments", 1) == ()
            assert (await memory.get(GetMemoryEntryRequest(citation=original))).entry.text.endswith(
                "Quartz supply commitments 10."
            )
            source = await _capture_page(
                runtime, scope.scope_id, "ASTER_2025_EXHIBIT", "Quartz supply commitments renewed at 20."
            )
            renewed = await search_pdf_pages(memory, "Aster quartz commitments", 1)
            assert len(renewed) == 1
            assert (await memory.get(GetMemoryEntryRequest(citation=renewed[0]))).entry.sources == (source,)

    asyncio.run(scenario())


def test_pdf_queries_follow_source_withdrawal_and_restoration_with_scope_isolation(tmp_path) -> None:
    async def scenario() -> None:
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'withdrawal.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_PageEvidence()) as runtime:
            assert runtime.scopes is not None
            left = await runtime.scopes.create(ScopeDraft(title="Left", summary="Reports", idempotency_key="left"))
            right = await runtime.scopes.create(ScopeDraft(title="Right", summary="Reports", idempotency_key="right"))
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            source = await _capture_page(runtime, left.scope_id, "ASTER_2025_10K", "Quartz supply commitments 10.")
            await _capture_page(runtime, right.scope_id, "ASTER_2025_10K", "Quartz supply commitments 99.")
            left_memory = runtime.memory.for_scope(left.scope_id)
            right_memory = runtime.memory.for_scope(right.scope_id)
            original = (await search_pdf_pages(left_memory, "Aster quartz commitments", 1))[0]
            other = (await search_pdf_pages(right_memory, "Aster quartz commitments", 1))[0]
            lifecycle = runtime.lifecycle.for_scope(left.scope_id)
            await lifecycle.register_source("page-source", source, revision=1)
            await lifecycle.register_memory("page-memory", original, parents=("page-source",), policy="all")
            event = SourceLifecycleEvent(
                node_id="page-source", revision=1, sequence=1, available=False, reason="Source withdrawn"
            )
            await lifecycle.apply(event)
            assert await search_pdf_pages(left_memory, "Aster quartz commitments", 1) == ()
            assert await search_pdf_pages(right_memory, "Aster quartz commitments", 1) == (other,)
            assert (await left_memory.get(GetMemoryEntryRequest(citation=original))).entry.text.endswith(
                "Quartz supply commitments 10."
            )
            await lifecycle.apply(event.model_copy(update={"sequence": 2, "available": True, "reason": "Restored"}))
            restored = (await search_pdf_pages(left_memory, "Aster quartz commitments", 1))[0]
            assert restored.entry_version_id == original.entry_version_id
            assert (await left_memory.get(GetMemoryEntryRequest(citation=restored))).entry.sources == (source,)

    asyncio.run(scenario())

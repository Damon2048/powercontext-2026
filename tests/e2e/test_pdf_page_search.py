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

from powercontext.sources.pdf_pages import search_pdf_pages
from tests.e2e.test_pdf_page_evidence import _Pages


def test_multi_statement_question_preserves_both_components_and_ignores_navigation(tmp_path) -> None:
    async def scenario() -> None:
        from powercontext.builtin.persistence.sqlite import SQLiteConfig
        from powercontext.builtin.runtime import (
            BuiltinConfig,
            GetMemoryEntryRequest,
            SubmitSourceObservation,
            open_builtin_runtime,
        )
        from powercontext.builtin.scope import ScopeDraft
        from powercontext.sources import SourceDefinitionRegistry, manifest_for_definition, project_source_for_transport
        from powercontext.sources.pdf_pages import PDF_PAGE_SOURCE_DEFINITION, PDFDocumentInput, parse_pdf_document
        from tests.test_pdf_pages import document

        rows = (
            "Consolidated Statement of Income\n2025 2024\nRevenue 900 800\nOperating income 120 110\nNet income 90 80",
            "Consolidated Statement of Cash Flows\n2025 2024\nDepreciation and amortization 45 40\nCapital expenditures 20 25",
            "Table of Contents\nItem 1. Business 5\nItem 2. Properties 30\nItem 3. Legal Proceedings 31\n"
            "Item 4. Safety 40\nItem 5. Statements of Income 60\nItem 6. Statements of Cash Flows 70",
            "Our Operations\nNorthern Region and Southern Region operating locations are discussed below.",
            "Item 2. Properties.\nSee Item 1 and Item 4 for further information.\n"
            "Item 3. Legal Proceedings.\nWe face no material litigation. See Item 2 and Item 5.",
        )
        registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
        observations = [
            project_source_for_transport(registry, await registry.resolve(page))
            for page in parse_pdf_document(PDFDocumentInput(document_id="ASTER_2025_10K", content=document(*rows)))
        ]
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'statements.db'}"))
        async with open_builtin_runtime(config, candidate_pipeline=_Pages()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Statements", summary="Components", idempotency_key="multi")
            )
            await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
            for observation in observations:
                await runtime.ingestion.submit(
                    SubmitSourceObservation(scope_id=scope.scope_id, observation=observation)
                )
            memory = runtime.memory.for_scope(scope.scope_id)
            for _ in observations:
                await memory.flush()
            citations = await search_pdf_pages(
                memory, "What is Aster FY2025 EBITDA from operating income plus depreciation and amortization?", 2
            )
            assert len(citations) == 2
            source_ids = {
                (await memory.get(GetMemoryEntryRequest(citation=citation))).entry.sources[0].source_id
                for citation in citations
            }
            assert {observation.name for observation in observations[:2]} <= source_ids
            legal = await search_pdf_pages(memory, "Did Aster have legal battles in FY2025?", 1)
            assert (await memory.get(GetMemoryEntryRequest(citation=legal[0]))).entry.sources[
                0
            ].source_id == observations[4].name

    asyncio.run(scenario())

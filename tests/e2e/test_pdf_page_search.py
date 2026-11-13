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

import pytest

from powercontext.sources.pdf_pages import search_pdf_pages
from tests.e2e.test_pdf_page_evidence import _Pages


@pytest.mark.parametrize("heading", ["Consolidated Statements of\nIncome", "Consolidated\nStatements of\nIncome"])
def test_wrapped_statement_titles_retain_evidence_among_segment_discussions(tmp_path, heading) -> None:
    statement = (
        f"{heading}\n2025 2024\nNet revenue 900 800\nOperating income 120 110\nNet income 90 80\n"
        + "Other comprehensive changes and financial details 123 456.\n" * 50
    )
    discussions = tuple(
        f"Consolidated segment discussion {index}\n"
        "2025 2024 Operating income operating profit net revenues net income. "
        * 3
        + "\nSee the\nConsolidated Statements of\nIncome\nfor further details."
        for index in range(25)
    )
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("ASTER_2025_10K", (*discussions, statement))],
            [("What was Aster operating income in FY2025?", 20)],
        )
    )
    assert ("ASTER_2025_10K", 26) in results[0]


def test_investment_is_searchable_as_a_topic_without_matching_an_analyst_role(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("ASTER_2025_10K", ("Investment 123.", "Other unrelated activity 99."))],
            [
                ("What is Aster investment?", 1),
                ("What are Aster investments?", 1),
                ("As an investment analyst, what is Aster investment amount?", 1),
                ("As an investment analyst, explain Aster quuxunmatched.", 20),
            ],
        )
    )
    assert results == [[("ASTER_2025_10K", 1)], [("ASTER_2025_10K", 1)], [("ASTER_2025_10K", 1)], []]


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


async def _search_reports(tmp_path, reports, queries):
    """Exercise ingestion, a persisted head and public search after reopening."""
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

    registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
    observations, locations = [], {}
    for label, texts in reports:
        for page in parse_pdf_document(PDFDocumentInput(document_id=label, content=document(*texts))):
            observation = project_source_for_transport(registry, await registry.resolve(page))
            observations.append(observation)
            locations[observation.name] = (label, page.page_number)
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'ranking.db'}"))
    async with open_builtin_runtime(config, candidate_pipeline=_Pages()) as runtime:
        assert runtime.scopes is not None
        scope = await runtime.scopes.create(ScopeDraft(title="Reports", summary="Ranking", idempotency_key="ranking"))
        await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
        for observation in observations:
            await runtime.ingestion.submit(SubmitSourceObservation(scope_id=scope.scope_id, observation=observation))
        memory = runtime.memory.for_scope(scope.scope_id)
        for _ in range(len(observations) + 1):
            if not (await memory.flush()).processed:
                break
    results = []
    async with open_builtin_runtime(config) as runtime:
        memory = runtime.memory.for_scope(scope.scope_id)
        for question, limit in queries:
            citations = await search_pdf_pages(memory, question, limit)
            result = []
            for citation in citations:
                entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                result.append(locations[entry.sources[0].source_id])
            assert len(result) == len(set(result)) <= limit
            results.append(result)
    return results


def test_abbreviations_retrieve_evidence_without_other_financial_query_words(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                (
                    "CYPRESS_2025_10K",
                    (
                        "Depreciation and amortization 37 29",
                        "Consolidated Statement of Income\nNet income 92 81",
                        "Administrative terminology and policies.",
                    ),
                )
            ],
            [("Cypress FY2025 D&A?", 1), ("Cypress FY2025 P&L?", 1)],
        )
    )
    assert results == [[("CYPRESS_2025_10K", 1)], [("CYPRESS_2025_10K", 2)]]


def test_company_name_match_does_not_discard_opaque_report_identity(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("CYPRESS_2025_10K", ("Cypress ordinary operations and policies.",)),
                ("filing-84e2", ("Cypress\nDefined benefit pension obligations and retirement liabilities 450.",)),
            ],
            [("What are Cypress defined benefit pension obligations?", 1)],
        )
    )
    assert results == [[("filing-84e2", 1)]]


def test_report_period_and_financial_qualifiers_are_preserved(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("CYPRESS_2024_10K", ("Unadjusted operating income 900 for 2024 and 2023.",)),
                (
                    "CYPRESS_2025_10K",
                    (
                        "Adjusted operating income 900 for 2025 and 2024.",
                        "Unadjusted operating income 820 for 2025 and 2024.",
                    ),
                ),
            ],
            [("Cypress FY2025 unadjusted operating income?", 1)],
        )
    )
    assert results == [[("CYPRESS_2025_10K", 2)]]


def test_specific_note_is_not_displaced_by_repeated_generic_statement_headings(tmp_path) -> None:
    rows = (
        *(
            f"Consolidated Statements of Income\nRevenue and income tax expense for business unit {index}."
            for index in range(24)
        ),
        "Tax reconciliation\nForeign tax credits reduced the effective income tax rate by 4 percent.",
    )
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("CYPRESS_2025_10K", rows)],
            [
                ("How did foreign tax credits affect Cypress effective income tax rate?", 1),
            ],
        )
    )
    assert results == [[("CYPRESS_2025_10K", 25)]]


def test_implicit_metric_recalls_each_underlying_statement_after_restart(tmp_path) -> None:
    rows = (
        "Consolidated Balance Sheets\nCurrent assets 900\nCurrent liabilities 450",
        "Consolidated Statement of Income\nNet income 90\nRevenue 700\nCost of sales 400",
        "Consolidated Statement of Cash Flows\nCash provided by operating activities 150\nCapital expenditures 40",
        "Financial overview\nOur current ratio and free cash flow are monitored by management.",
        "Consolidated Balance Sheets\nInventories 120\nAccounts receivable 80\nAccounts payable 60",
    )
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("ALDER_2025_10K", rows)],
            [
                ("What is Alder current ratio for FY2025?", 2),
                ("What is Alder free cash flow for FY2025?", 2),
                ("What is Alder cash conversion cycle for FY2025?", 3),
            ],
        )
    )
    assert ("ALDER_2025_10K", 1) in results[0]
    assert ("ALDER_2025_10K", 3) in results[1]
    assert {("ALDER_2025_10K", 2), ("ALDER_2025_10K", 5)} <= set(results[2])


def test_explicit_report_year_is_not_replaced_by_debt_maturity_year(tmp_path) -> None:
    text = "Long-term debt maturities\nDebt due in 2024 totals 300."
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("CYPRESS_2022_10K", (text,)), ("CYPRESS_2024_10K", (text,))],
            [
                ("According to Cypress's 2022 Form 10-K, what debt is due in 2024?", 1),
                ("In Cypress's annual report for 2022, what debt is due in 2024?", 1),
            ],
        )
    )
    assert results == [[("CYPRESS_2022_10K", 1)], [("CYPRESS_2022_10K", 1)]]


def test_explicit_report_year_takes_precedence_over_metric_fiscal_year(tmp_path) -> None:
    text = "Consolidated Statements of Income\nRevenue for fiscal year 2025 and 2024 was 900 and 800."
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("CYPRESS_2024_10K", (text,)), ("CYPRESS_2025_10K", (text,))],
            [("Using Cypress's 2024 annual report, what is the projected revenue for FY2025?", 1)],
        )
    )
    assert results == [[("CYPRESS_2024_10K", 1)]]

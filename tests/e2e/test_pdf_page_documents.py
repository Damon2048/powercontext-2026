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

from tests.e2e.test_pdf_page_search import _search_reports


def test_named_company_evidence_survives_many_richer_pages_from_another_company(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", ("Debt maturities\nLong-term borrowings total 300.",)),
                (
                    "BIRCH_2025_10K",
                    tuple(
                        f"Borrowings debt credit facility {i}.\nLong term debt short term borrowings "
                        "balance sheet debt maturities outstanding debt balance."
                        for i in range(25)
                    ),
                ),
            ],
            [("What are Aster long-term borrowings and debt maturities in FY2025?", 20)],
        )
    )
    assert results == [[("ASTER_2025_10K", 1)]]


def test_company_heading_identifies_opaque_documents_without_discarding_them(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("CYPRESS_2025_10K", ("Cypress ordinary operations and policies.",)),
                ("filing-84e2", ("Cypress\nDefined benefit pension obligations and retirement liabilities 450.",)),
                ("BIRCH_2025_10K", ("Defined benefit pension obligations and retirement liabilities 900.",)),
            ],
            [("What are Cypress defined benefit pension obligations?", 1)],
        )
    )
    assert results == [[("filing-84e2", 1)]]


def test_company_names_match_whole_words_and_explicit_initials(tmp_path) -> None:
    body = "Long-term borrowings and debt maturities total 300."
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("STAR_2025_10K", (body,)),
                ("STARBOARD_2025_10K", (body,)),
                ("NORTH_STAR_HOLDINGS_2025_10K", (body,)),
            ],
            [
                ("What are Star long-term borrowings?", 20),
                ("What are NSH long-term borrowings?", 20),
            ],
        )
    )
    assert results == [[("STAR_2025_10K", 1)], [("NORTH_STAR_HOLDINGS_2025_10K", 1)]]


def test_questions_naming_multiple_companies_keep_each_company(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", ("Long-term debt maturities and borrowings total 300.",)),
                ("BIRCH_2025_10K", ("Long-term debt maturities and borrowings total 400.",)),
                ("CEDAR_2025_10K", ("Long-term debt maturities and borrowings total 500.",)),
            ],
            [("Compare Aster and Birch long-term debt maturities and borrowings.", 20)],
        )
    )
    assert set(results[0]) == {("ASTER_2025_10K", 1), ("BIRCH_2025_10K", 1)}


def test_comparison_keeps_explicit_issuer_in_an_opaque_document(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", ("Long-term debt maturities and borrowings total 300.",)),
                ("filing-84e2", ("Issuer: Birch\nLong-term debt maturities and borrowings total 400.",)),
                ("CEDAR_2025_10K", ("Long-term debt maturities and borrowings total 500.",)),
            ],
            [("Compare Aster and Birch long-term debt maturities and borrowings.", 20)],
        )
    )
    assert set(results[0]) == {("ASTER_2025_10K", 1), ("filing-84e2", 1)}


def test_opaque_document_digits_do_not_identify_a_conflicting_report_year(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", ("Ordinary administrative procedures.",)),
                (
                    "filing-2024-84e2",
                    ("Issuer: Aster\n2025 annual report\nQuartz purchase commitments total 40.",),
                ),
                ("ASTER_2024_10K", ("Quartz purchase commitments total 90.",)),
            ],
            [("According to Aster's 2025 annual report, what are its quartz purchase commitments?", 1)],
        )
    )
    assert results == [[("filing-2024-84e2", 1)]]


def test_unresolved_company_and_topic_headings_do_not_filter_the_corpus(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("filing-a", ("Legal Proceedings\nPatent litigation settled with a licensing agreement.",)),
                ("filing-b", ("Debt Maturities\nLong-term borrowings total 300.",)),
            ],
            [("What legal proceedings concern Unlisted patent litigation?", 1)],
        )
    )
    assert results == [[("filing-a", 1)]]


def test_a_country_heading_does_not_override_a_named_issuer(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", ("International operations\nCountries include Japan and Chile.",)),
                (
                    "BIRCH_2025_10K",
                    (
                        "Japan\nInternational operations countries markets geographic segments Japan divisions businesses.",
                    ),
                ),
            ],
            [("What are Aster countries and international operations including Japan?", 20)],
        )
    )
    assert results == [[("ASTER_2025_10K", 1)]]


@pytest.mark.parametrize("holdings_id", ["ASTER_HOLDINGS_2025_10K", "filing-84e2"])
def test_longer_company_name_disambiguates_its_prefix_without_losing_comparisons(tmp_path, holdings_id) -> None:
    body = "Long-term debt maturities and borrowings total 300."
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", (f"Issuer: Aster\n{body}",)),
                (holdings_id, (f"Issuer: Aster Holdings\n{body}",)),
            ],
            [
                ("What are Aster Holdings long-term debt maturities?", 20),
                ("Compare Aster and Aster Holdings long-term debt maturities.", 20),
            ],
        )
    )
    assert results[0] == [(holdings_id, 1)]
    assert set(results[1]) == {("ASTER_2025_10K", 1), (holdings_id, 1)}


def test_generic_document_identity_does_not_route_to_an_unrelated_filing(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("filing", ("Ordinary administrative procedures.",)),
                ("pension", ("Ordinary administrative procedures.",)),
                (
                    "opaque-84",
                    ("Cypress defined benefit pension obligations and retirement liabilities total 450.",),
                ),
            ],
            [("What are Cypress defined benefit pension obligations according to the filing?", 1)],
        )
    )
    assert results == [[("opaque-84", 1)]]


def test_company_conjunctions_have_the_same_identity_in_questions(tmp_path) -> None:
    body = "Long-term debt maturities and borrowings total 300."
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("JOHNSON_JOHNSON_2025_10K", (body,)),
                ("PROCTER_GAMBLE_2025_10K", (body,)),
                ("JUNIPER_2025_10K", (body,)),
            ],
            [
                ("What are Johnson and Johnson long-term debt maturities?", 20),
                ("What are Procter & Gamble long-term debt maturities?", 20),
            ],
        )
    )
    assert results == [[("JOHNSON_JOHNSON_2025_10K", 1)], [("PROCTER_GAMBLE_2025_10K", 1)]]


def test_financial_abbreviation_headings_do_not_become_company_identities(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("filing-a", ("EPS\nTerminology only.",)),
                ("filing-b", ("Cypress EPS earnings per share 1.50.",)),
            ],
            [("What are Cypress EPS earnings per share?", 1)],
        )
    )
    assert results == [[("filing-b", 1)]]


def test_other_company_pages_do_not_dilute_the_named_company_evidence_scores(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                (
                    "CYPRESS_2025_10K",
                    (
                        "Tax reconciliation\nForeign tax credits reduced the effective income tax rate by 4 percent.",
                        "Consolidated Statements of Income\nRevenue and income tax expense for business unit.",
                    ),
                ),
                (
                    "BIRCH_2025_10K",
                    tuple(
                        "Foreign tax credits effective income tax rate foreign credits reduced tax rates."
                        for _ in range(25)
                    ),
                ),
            ],
            [("How did foreign tax credits affect Cypress effective income tax rate?", 1)],
        )
    )
    assert results == [[("CYPRESS_2025_10K", 1)]]


def test_same_company_appendices_and_attachments_remain_in_the_document_scope(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("ASTER_2025_10K", ("Debt maturities total 300.",)),
                ("ASTER_2025_APPENDIX", ("Quartz purchase commitments total 40.",)),
                ("ASTER_2025_ATTACHMENTS", ("Sapphire warranty obligations total 20.",)),
                ("BIRCH_2025_10K", ("Quartz purchase commitments and sapphire warranty obligations total 900.",)),
            ],
            [
                ("What are Aster quartz purchase commitments?", 1),
                ("What are Aster sapphire warranty obligations?", 1),
            ],
        )
    )
    assert results == [[("ASTER_2025_APPENDIX", 1)], [("ASTER_2025_ATTACHMENTS", 1)]]


def test_unrecognized_section_heading_cannot_become_an_issuer_filter(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                ("filing-a", ("Supply Agreements\nAdministrative cross-reference only.",)),
                (
                    "filing-b",
                    (
                        "Cypress disclosed sapphire supply agreements totaling 300 "
                        "under its multi-year purchase commitments.",
                    ),
                ),
            ],
            [("What are Cypress sapphire supply agreements?", 1)],
        )
    )
    assert results == [[("filing-b", 1)]]

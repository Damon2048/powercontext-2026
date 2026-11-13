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

from tests.e2e.test_pdf_page_search import _search_reports


def test_punctuation_document_identity_does_not_hide_stemmed_page_evidence(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("!!!", ("Cannibalized operations showed stable margins.",))],
            [("What happened after cannibalizing?", 1)],
        )
    )
    assert results == [[("!!!", 1)]]


def test_long_question_retains_evidence_for_late_query_terms(tmp_path) -> None:
    question = (
        "How did brand strategy, pricing, distribution, seasonality, competitiveness, innovation, advertising, "
        "channel incentives, customer relationships, supplier agreements, product mix, volume trends, promotions, "
        "packaging, retail placement and management assessments address cannibalization?"
    )
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [("!!!", ("Cannibalization declined.",))],
            [(question, 1)],
        )
    )
    assert results == [[("!!!", 1)]]

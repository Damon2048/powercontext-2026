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


def test_debt_maturity_year_remains_evidence_when_report_year_is_explicit(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                (
                    "ASTER_2025_10K",
                    tuple(f"Debt notes due in {year}. Principal outstanding 100." for year in range(2000, 2022)),
                )
            ],
            [("According to Aster's 2025 annual report, what debt notes are due in 2021?", 20)],
        )
    )
    assert ("ASTER_2025_10K", 22) in results[0]


def test_single_digit_duration_is_not_removed_from_question(tmp_path) -> None:
    results = asyncio.run(
        _search_reports(
            tmp_path,
            [
                (
                    "ASTER_2025_10K",
                    tuple(
                        f"Debt tranche matures in {months} months. Principal outstanding 100."
                        for months in range(1, 26)
                    ),
                )
            ],
            [("Which Aster debt tranche matures in 7 months?", 1)],
        )
    )
    assert results == [[("ASTER_2025_10K", 7)]]

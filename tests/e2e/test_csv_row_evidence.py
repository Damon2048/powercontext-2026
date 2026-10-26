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
import csv
import io
import json
from pathlib import Path

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryEntryInput
from powercontext.builtin.artifacts.memory.models import MemoryCitation
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    GetMemoryEntryRequest,
    SearchMemoryRequest,
    SubmitSourceObservation,
    open_builtin_contexts,
    open_builtin_runtime,
)
from powercontext.builtin.scope import ScopeDraft
from powercontext.sources import (
    TEXT_EVIDENCE_PROJECTION_KEY,
    SourceDefinitionRegistry,
    SourceObservation,
    TextEvidence,
    manifest_for_definition,
    project_source_for_transport,
)
from powercontext.sources.csv_rows import (
    CSV_ROW_SOURCE_DEFINITION,
    CSVDocumentInput,
    CSVRowInput,
    csv_row_source_id,
    parse_csv_document,
)


class CSVRecordPipeline:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        entries = []
        for source in request.sources:
            assert isinstance(source, SourceObservation)
            evidence = TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY))
            entries.append(
                MemoryEntryInput(
                    kind="csv-row",
                    text=evidence.content,
                    sources=(source,),
                )
            )
        return tuple(entries)


def test_all_row_evidence_and_exact_citations_survive_runtime_restarts(tmp_path: Path) -> None:
    columns = ("z_field", " id ", "a_field", "quote", "empty", "flags")
    records = [
        (f"evidencekey{index}", f" 航站:{index:02d}/% ", f"000{index}", 'first\r\n第二行 "quoted", value', "", "false")
        for index in range(12)
    ]
    output = io.StringIO(newline="")
    writer = csv.writer(output)
    writer.writerow(columns)
    writer.writerows(records)
    rows = parse_csv_document(
        CSVDocumentInput(document_id="原始记录:airports/%", primary_key=" id ", content=output.getvalue().encode())
    )
    assert len(rows) == len(records) == 12
    assert [row.values for row in rows] == records
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'csv-evidence.db'}"))
    registry = SourceDefinitionRegistry((CSV_ROW_SOURCE_DEFINITION,))

    async def scenario() -> None:
        async with open_builtin_runtime(config) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="CSV", summary="Captured row evidence", idempotency_key="csv-evidence")
            )
            await runtime.ingestion.register(manifest_for_definition(CSV_ROW_SOURCE_DEFINITION))
            for row in reversed(rows):
                observation = project_source_for_transport(registry, await registry.resolve(row))
                await runtime.ingestion.submit(
                    SubmitSourceObservation(scope_id=scope.scope_id, observation=observation)
                )

        citations: list[tuple[MemoryCitation, CSVRowInput]] = []
        async with open_builtin_runtime(config, candidate_pipeline=CSVRecordPipeline()) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            source_count = 0
            for _ in range(len(rows) + 1):
                result = await memory.flush()
                if not result.processed:
                    break
                source_count += result.source_count
            assert source_count == len(rows)
            for row in rows:
                result = await memory.search(SearchMemoryRequest(query=row.values[0], mode="fts", limit=20))
                target_id = csv_row_source_id(row.document_id, row.primary_key_value)
                matches = []
                for hit in result.hits:
                    citation = MemoryCitation(
                        memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
                    )
                    entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                    if any(source.source_id == target_id for source in entry.sources):
                        assert entry.text == json.dumps(
                            dict(zip(columns, row.values, strict=True)), ensure_ascii=False, separators=(",", ":")
                        )
                        matches.append(citation)
                assert len(matches) == 1
                citations.append((matches[0], row))

        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            for citation, row in citations:
                entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                assert json.loads(entry.text) == dict(zip(columns, row.values, strict=True))
                assert list(json.loads(entry.text)) == list(columns)
                assert [source.source_id for source in entry.sources] == [
                    csv_row_source_id(row.document_id, row.primary_key_value)
                ]

        async with open_builtin_contexts(config) as contexts:
            entries = await (await contexts.get(scope.scope_id)).sources.journal.entries()
            assert len(entries) == len(rows)
            persisted = {entry.source_ref.source_id: entry.source for entry in entries}
            for row in rows:
                identity = csv_row_source_id(row.document_id, row.primary_key_value)
                source = persisted[identity]
                assert isinstance(source, SourceObservation)
                evidence = TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY))
                expected = dict(zip(columns, row.values, strict=True))
                assert evidence == TextEvidence(
                    source_type="csv-row",
                    source_id=identity,
                    content=json.dumps(expected, ensure_ascii=False, separators=(",", ":")),
                    metadata={
                        "document_id": row.document_id,
                        "primary_key": row.primary_key,
                        "primary_key_value": row.primary_key_value,
                        "columns": list(columns),
                        "row": expected,
                    },
                )

    asyncio.run(scenario())

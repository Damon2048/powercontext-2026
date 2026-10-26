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
import json
from pathlib import Path
from typing import Literal

import pytest
from pydantic import JsonValue

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryCitation, MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    BuiltinRuntime,
    CommitConnectorCheckpoint,
    GetMemoryEntryRequest,
    SearchMemoryRequest,
    SubmitSourceObservation,
    open_builtin_contexts,
    open_builtin_runtime,
)
from powercontext.builtin.scope import ScopeDraft
from powercontext.errors import ConnectorSubmissionRejectedError
from powercontext.sources import (
    TEXT_EVIDENCE_PROJECTION_KEY,
    ConnectorBinding,
    ConnectorRunResult,
    ConnectorRunStatus,
    SourceDefinitionRegistry,
    SourceObservation,
    SourceRef,
    TextEvidence,
    manifest_for_definition,
    project_source_for_transport,
)
from powercontext.sources.connectors import ConnectorLifecycle
from powercontext.sources.pi_session import (
    PI_EVENT_SOURCE_DEFINITION,
    PiEventInput,
    PiSessionConnector,
    PiSessionInput,
    parse_pi_session,
)

Failure = Literal["reject", "raise"] | None


def _write(path: Path, records: list[dict[str, JsonValue]]) -> None:
    rows = [{"type": "session", "version": 3, "id": "branch-history"}, *records]
    path.write_text("\n".join(json.dumps(row, ensure_ascii=False) for row in rows) + "\n", encoding="utf-8")


def _message(event_id: str, parent: str | None, role: str, content: JsonValue) -> dict[str, JsonValue]:
    return {"type": "message", "id": event_id, "parentId": parent, "message": {"role": role, "content": content}}


class _RuntimeBoundary:
    def __init__(self, runtime: BuiltinRuntime, failure: Failure = None) -> None:
        self.runtime = runtime
        self.failure = failure
        self.registry = SourceDefinitionRegistry((PI_EVENT_SOURCE_DEFINITION,))

    async def submit(
        self, binding: ConnectorBinding, item_id: str, definition_name: str, value: object, /
    ) -> SourceRef:
        assert isinstance(value, PiEventInput)
        assert definition_name == "pi-event"
        if value.event_id == "fail" and self.failure == "reject":
            raise ConnectorSubmissionRejectedError("simulated durable rejection")  # noqa: TRY003
        if value.event_id == "fail" and self.failure == "raise":
            raise RuntimeError("simulated sink failure")  # noqa: TRY003
        source = await self.registry.resolve(value)
        assert source.name == item_id
        receipt = await self.runtime.ingestion.submit(
            SubmitSourceObservation(
                scope_id=binding.scope_id, observation=project_source_for_transport(self.registry, source)
            )
        )
        return receipt.source_ref

    async def load(self, binding: ConnectorBinding, /) -> JsonValue | None:
        return (await self.runtime.ingestion.checkpoint(binding)).checkpoint

    async def save(
        self, binding: ConnectorBinding, checkpoint: JsonValue | None, /, *, expected: JsonValue | None
    ) -> None:
        await self.runtime.ingestion.commit(
            CommitConnectorCheckpoint(binding=binding, checkpoint=checkpoint, expected=expected)
        )


async def _run(
    config: BuiltinConfig, path: Path, leaf: str | None = None, *, failure: Failure = None
) -> ConnectorRunResult:
    async with open_builtin_runtime(config) as runtime:
        assert runtime.scopes is not None
        scope = await runtime.scopes.create(
            ScopeDraft(title="Pi history", summary="Raw branch evidence", idempotency_key="pi-history")
        )
        binding = ConnectorBinding(
            scope_id=scope.scope_id, binding_id="pi", connector_name="pi-session-history", connector_version="1"
        )
        await runtime.ingestion.register(manifest_for_definition(PI_EVENT_SOURCE_DEFINITION))
        boundary = _RuntimeBoundary(runtime, failure)
        return await ConnectorLifecycle(sink=boundary, checkpoints=boundary).run(
            PiSessionConnector(path, leaf), binding
        )


async def _state(
    config: BuiltinConfig, binding: ConnectorBinding
) -> tuple[JsonValue | None, dict[str, SourceObservation]]:
    async with open_builtin_runtime(config) as runtime:
        checkpoint = (await runtime.ingestion.checkpoint(binding)).checkpoint
    async with open_builtin_contexts(config) as contexts:
        entries = await (await contexts.get(binding.scope_id)).sources.journal.entries()
        sources = {}
        for entry in entries:
            assert isinstance(entry.source, SourceObservation)
            event = PiEventInput.model_validate(entry.source.payload)
            sources[event.event_id] = entry.source
        assert len(entries) == len(sources)
    return checkpoint, sources


class _ChunkPipeline:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        entries = []
        for source in request.sources:
            assert isinstance(source, SourceObservation)
            full = TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY)).content
            for offset in range(0, len(full), 1500):
                part = full[offset : offset + 1500]
                if part.strip():
                    entries.append(MemoryEntryInput(kind="pi-event", text=part, sources=(source,)))
        return tuple(entries)


def test_branch_switch_append_repair_and_all_event_citations_keep_complete_sources(tmp_path: Path) -> None:
    path = tmp_path / "session.jsonl"
    large_result = "resultmarker\n" + "完整工具输出 中文\n" * 1800 + "tooltailmarker"
    records: list[dict[str, JsonValue]] = [
        _message("root", None, "user", "rootmarker shared request"),
        {"type": "model_change", "id": "control", "parentId": "root"},
        _message("left-user", "control", "user", "leftmarker retained request"),
        _message(
            "calls",
            "left-user",
            "assistant",
            [
                {"type": "text", "text": "callmarker"},
                {"type": "toolCall", "name": "read", "id": "call-1", "arguments": {"path": "中文.txt"}},
            ],
        ),
        {
            "type": "message",
            "id": "result",
            "parentId": "calls",
            "message": {
                "role": "toolResult",
                "toolName": "read",
                "toolCallId": "call-1",
                "content": [{"type": "text", "text": large_result}],
            },
        },
        {
            "type": "compaction",
            "id": "compact",
            "parentId": "result",
            "summary": "compactmarker summary",
            "firstKeptEntryId": "compact",
        },
        {"type": "custom_message", "id": "custom", "parentId": "compact", "content": "custommarker evidence"},
        _message("right", "control", "assistant", "rightmarker alternate response"),
    ]
    _write(path, records)
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'history.db'}"))

    async def scenario() -> None:
        first = await _run(config, path, "custom")
        assert len(first.items) == 6
        switched = await _run(config, path, "right")
        assert switched.previous_checkpoint == first.committed_checkpoint
        assert len(switched.items) == 1
        replay = await _run(config, path)
        assert replay.items == ()
        assert replay.committed_checkpoint == switched.committed_checkpoint
        records.append(_message("tail", "right", "assistant", "appendmarker appended response"))
        _write(path, records)
        appended = await _run(config, path)
        assert len(appended.items) == 1

        # The changed event belongs to the other branch and its projection is
        # unchanged: checksums must cover the whole original record.
        records[2]["audit"] = {"changed": True}
        records.append(_message("last", "tail", "assistant", "repairmarker final response"))
        _write(path, records)
        with pytest.raises(ValueError):
            await _run(config, path)
        checkpoint, saved = await _state(config, first.binding)
        assert checkpoint == appended.committed_checkpoint
        assert len(saved) == 8 and "last" not in saved
        records[2].pop("audit")
        _write(path, records)
        repaired = await _run(config, path)
        assert repaired.previous_checkpoint == appended.committed_checkpoint
        assert len(repaired.items) == 1

        path.write_bytes(path.read_bytes() + b"{incomplete json}\n")
        with pytest.raises(ValueError):
            await _run(config, path)
        assert (await _state(config, first.binding))[0] == repaired.committed_checkpoint
        _write(path, records)
        assert (await _run(config, path)).items == ()
        checkpoint, saved = await _state(config, first.binding)
        assert checkpoint == repaired.committed_checkpoint
        assert len(saved) == 9
        expected = {
            event.event_id: event
            for leaf in ("custom", "last")
            for event in parse_pi_session(PiSessionInput(content=path.read_bytes(), leaf_id=leaf))
        }
        assert set(saved) == set(expected)
        for event_id, source in saved.items():
            assert PiEventInput.model_validate(source.payload) == expected[event_id]
            assert (
                TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY)).content
                == expected[event_id].content
            )
        result = TextEvidence.model_validate(saved["result"].projection(TEXT_EVIDENCE_PROJECTION_KEY))
        assert result.content == f"toolResult: [tool_result read call-1] {large_result}"
        assert len(result.content.encode()) > 8192

        citations: list[MemoryCitation] = []
        queries = {
            "root": "rootmarker",
            "left-user": "leftmarker",
            "calls": "callmarker",
            "result": "tooltailmarker",
            "compact": "compactmarker",
            "custom": "custommarker",
            "right": "rightmarker",
            "tail": "appendmarker",
            "last": "repairmarker",
        }
        async with open_builtin_runtime(config, candidate_pipeline=_ChunkPipeline()) as runtime:
            memory = runtime.memory.for_scope(first.binding.scope_id)
            flushed = 0
            for _ in range(len(saved) + 1):
                batch = await memory.flush()
                if not batch.processed:
                    break
                flushed += batch.source_count
            assert flushed == len(saved)
            for event_id, query in queries.items():
                page = await memory.search(SearchMemoryRequest(query=query, mode="fts", limit=100))
                matches = []
                for hit in page.hits:
                    citation = MemoryCitation(
                        memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
                    )
                    entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                    if saved[event_id].name in {ref.source_id for ref in entry.sources}:
                        assert entry.text in expected[event_id].content
                        matches.append(citation)
                assert matches, event_id
                citations.extend(matches)
        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(first.binding.scope_id)
            for citation in citations:
                entry = await memory.get(GetMemoryEntryRequest(citation=citation))
                assert entry.entry.entry_id == citation.entry_id
                assert entry.entry.entry_version_id == citation.entry_version_id
        assert (await _state(config, first.binding))[1] == saved

    asyncio.run(scenario())


@pytest.mark.parametrize("failure", ["reject", "raise"])
def test_partial_durable_submissions_do_not_advance_progress_and_replay_safely(
    tmp_path: Path, failure: Literal["reject", "raise"]
) -> None:
    path = tmp_path / "session.jsonl"
    records = [_message("root", None, "user", "original request")]
    _write(path, records)
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'partial.db'}"))

    async def scenario() -> None:
        initial = await _run(config, path)
        records.extend([
            _message("accepted", "root", "assistant", "accepted before failure"),
            _message("fail", "accepted", "assistant", "retry this event"),
            _message("tail", "fail", "user", "final request"),
        ])
        _write(path, records)
        if failure == "raise":
            with pytest.raises(RuntimeError, match="simulated sink failure"):
                await _run(config, path, failure=failure)
        else:
            incomplete = await _run(config, path, failure=failure)
            assert incomplete.status is ConnectorRunStatus.INCOMPLETE
            assert incomplete.committed_checkpoint == initial.committed_checkpoint
        checkpoint, stored = await _state(config, initial.binding)
        assert checkpoint == initial.committed_checkpoint
        assert set(stored) == {"root", "accepted"}
        retried = await _run(config, path)
        assert retried.previous_checkpoint == initial.committed_checkpoint
        assert retried.status is ConnectorRunStatus.COMPLETE
        assert len(retried.items) == 3
        assert set((await _state(config, initial.binding))[1]) == {"root", "accepted", "fail", "tail"}
        replay = await _run(config, path)
        assert replay.items == ()
        assert replay.committed_checkpoint == retried.committed_checkpoint

    asyncio.run(scenario())

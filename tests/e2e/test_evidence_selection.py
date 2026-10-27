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

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryCitation, MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    CaptureSource,
    ContextAssembly,
    GetMemoryEntryRequest,
    PrepareContextRequest,
    SearchMemoryRequest,
    open_builtin_runtime,
)
from powercontext.builtin.runtime.prepared_context import (
    PreparedContextBuilder,
    PreparedMemoryCandidates,
    PreparedMemoryFragment,
)
from powercontext.builtin.scope import ScopeDraft
from powercontext.builtin.sources import ContentSource


class LiteralPipeline:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        return tuple(
            MemoryEntryInput(kind="evidence", text=source.content, sources=(source,))
            for source in request.sources
            if isinstance(source, ContentSource)
        )


def test_fragment_citations_resolve_in_their_own_scopes_and_survive_restart(tmp_path: Path) -> None:
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'evidence.db'}"))
    text = (
        "Administrative background record. " * 40
        + "海洋 Cobalt sensors are calibrated at 37 degrees. "
        + "Additional administrative background. " * 40
        + "Amber valves are adjusted to 19 degrees."
    )

    async def scenario() -> None:
        saved: list[PreparedMemoryFragment] = []
        async with open_builtin_runtime(config, candidate_pipeline=LiteralPipeline()) as runtime:
            assert runtime.scopes is not None
            shared = await runtime.scopes.create(
                ScopeDraft(title="Shared", summary="Shared evidence", idempotency_key="shared")
            )
            local = await runtime.scopes.create(
                ScopeDraft(
                    title="Local",
                    summary="Local evidence",
                    idempotency_key="local",
                    context_references=(shared.scope_id,),
                )
            )
            groups: list[PreparedMemoryCandidates] = []
            for scope in (local, shared):
                await runtime.sources.for_scope(scope.scope_id).capture(
                    CaptureSource(source_id="raw", content=text, metadata={})
                )
                memory = runtime.memory.for_scope(scope.scope_id)
                while (await memory.flush()).processed:
                    pass
                page = await memory.search(SearchMemoryRequest(query="cobalt calibration", mode="fts", limit=16))
                groups.append(
                    PreparedMemoryCandidates(scope_id=scope.scope_id, memory_ref=page.memory_ref, hits=page.hits)
                )
            request = PrepareContextRequest(query="cobalt calibration", max_bytes=1800, evidence_selection=True)
            built = PreparedContextBuilder().build_scopes_result(
                request=request, current_scope_id=local.scope_id, memory_candidates=groups
            )
            assert {fragment.address.memory.scope_id for fragment in built.fragments} == {
                local.scope_id,
                shared.scope_id,
            }
            assert all("37" in fragment.text for fragment in built.fragments)
            for fragment in built.fragments:
                address = fragment.address
                citation = MemoryCitation(
                    memory_ref=address.memory.artifact,
                    entry_id=address.entry_id,
                    entry_version_id=address.entry_version_id,
                )
                entry = await runtime.memory.for_scope(address.memory.scope_id).get(
                    GetMemoryEntryRequest(citation=citation)
                )
                assert entry.entry.text[fragment.start : fragment.end] == fragment.text
                assert entry.entry.sources[0].source_id == "raw"
                saved.append(fragment)
            ordinary = await runtime.context.for_scope(local.scope_id).prepare(
                PrepareContextRequest(query="cobalt calibration", max_bytes=1800)
            )
            assert ordinary.content is not None
            assert all("start" not in item for item in json.loads(ordinary.content.splitlines()[-2])["items"])
            for query, needle in (("cobalt calibration", "37"), ("amber valves adjustment", "19")):
                prepared = await runtime.context.for_scope(local.scope_id).prepare(
                    PrepareContextRequest(query=query, max_bytes=1800, evidence_selection=True)
                )
                assert prepared.content is not None and needle in prepared.content
                assert prepared.content_bytes == len(prepared.content.encode("utf-8")) <= 1800
                for item in json.loads(prepared.content.splitlines()[-2])["items"]:
                    citation = MemoryCitation.model_validate(item["citation"])
                    entry = await runtime.memory.for_scope(item["citation"]["scope_id"]).get(
                        GetMemoryEntryRequest(citation=citation)
                    )
                    assert item["content"] == entry.entry.text[item["start"] : item["end"]]
            missing = await runtime.context.for_scope(local.scope_id).prepare(
                PrepareContextRequest(query="no_matching_literal_nonce", evidence_selection=True)
            )
            assert missing.content is None and missing.content_bytes == 0
        async with open_builtin_runtime(config) as runtime:
            for fragment in saved:
                address = fragment.address
                citation = MemoryCitation(
                    memory_ref=address.memory.artifact,
                    entry_id=address.entry_id,
                    entry_version_id=address.entry_version_id,
                )
                entry = await runtime.memory.for_scope(address.memory.scope_id).get(
                    GetMemoryEntryRequest(citation=citation)
                )
                assert fragment.text == entry.entry.text[fragment.start : fragment.end]
            # Selection explicitly chooses the Memory-only JSON envelope.
            prepared = await runtime.context.for_scope(local.scope_id).prepare(
                PrepareContextRequest(
                    query="amber valves",
                    max_bytes=1800,
                    evidence_selection=True,
                    include_code=True,
                    assembly=ContextAssembly(sections=()),
                )
            )
            assert prepared.content is not None and "19" in prepared.content
            assert "BEGIN_POWERCONTEXT_PREPARED_CONTEXT_V1" in prepared.content

    asyncio.run(scenario())

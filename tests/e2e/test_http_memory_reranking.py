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

import httpx

from powercontext.builtin.artifacts.memory import MemoryCitation, MemoryEntryInput, MemoryHit
from powercontext.builtin.artifacts.memory.http_reranker import HTTPMemoryReranker
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    GetMemoryEntryRequest,
    RememberMemoryRequest,
    SearchMemoryRequest,
    open_builtin_runtime,
)
from powercontext.builtin.runtime.config import RuntimeConfig
from powercontext.builtin.scope import ScopeDraft


def test_batched_http_selection_preserves_exact_memory_versions_after_restart(tmp_path: Path) -> None:
    scores = {1: 0.1, 2: 0.9, 3: 0.95, 4: 0.9, 5: -0.2, 6: 0.9}
    sent: list[dict[str, object]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        sent.extend(body["candidates"])
        return httpx.Response(
            200,
            json={
                "scores": [
                    {"rank": item["rank"], "score": scores[item["rank"]]} for item in reversed(body["candidates"])
                ]
            },
        )

    config = BuiltinConfig(
        database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'http-reranking.db'}"),
        runtime=RuntimeConfig(memory_rerank_candidate_limit=6),
    )

    async def scenario() -> None:
        saved: list[tuple[MemoryCitation, MemoryHit]] = []
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reranker = HTTPMemoryReranker(
                "https://reranker.invalid/score", client=client, batch_size=2, policy_id="test-http"
            )
            async with open_builtin_runtime(config, memory_reranker=reranker) as runtime:
                assert runtime.scopes is not None
                scope = await runtime.scopes.create(
                    ScopeDraft(title="HTTP scores", summary="Exact Memory references", idempotency_key="http-reranking")
                )
                memory = runtime.memory.for_scope(scope.scope_id)
                await memory.remember(
                    RememberMemoryRequest(
                        entries=tuple(
                            MemoryEntryInput(kind="fact", text=f"Project record {index}.") for index in range(6)
                        )
                    )
                )
                page = await memory.search(SearchMemoryRequest(query="project", mode="fts", limit=3))
                trace = page.rerank
                assert trace is not None
                assert trace.policy_id == "test-http"
                assert trace.selected_ranks == (3, 2, 4)
                assert trace.usage.requests == 3
                assert len(trace.candidate_hits) == len(sent) == 6
                assert page.hits == tuple(trace.candidate_hits[rank - 1] for rank in (3, 2, 4))
                for rank, hit in enumerate(trace.candidate_hits, start=1):
                    assert {"rank": rank, "text": hit.text} in sent
                    citation = MemoryCitation(
                        memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
                    )
                    entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                    assert entry.entry_id == hit.entry_id
                    assert entry.entry_version_id == hit.entry_version_id
                    assert entry.text == hit.text
                    saved.append((citation, hit))
            assert not client.is_closed

        async with open_builtin_runtime(config) as runtime:
            memory = runtime.memory.for_scope(scope.scope_id)
            for citation, hit in saved:
                entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
                assert entry.text == hit.text
                assert entry.entry_id == hit.entry_id
                assert entry.entry_version_id == hit.entry_version_id

    asyncio.run(scenario())

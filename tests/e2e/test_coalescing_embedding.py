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
from pathlib import Path

from powercontext.builtin.artifacts.memory import EmbeddingProfile, MemoryCitation, MemoryEntryInput, MemoryHit
from powercontext.builtin.inference import EmbeddingResult, InferenceUsage
from powercontext.builtin.inference.coalescing import CoalescingEmbeddingModel
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_contexts


def test_scope_writes_share_four_batches_and_persist_exact_search_identities(tmp_path: Path) -> None:
    texts = tuple(f"Record {index}: calibrated sensor result." for index in range(24))

    class OfflineEmbedding:
        profile = EmbeddingProfile(profile_id="coalescing-e2e", model="offline", dimension=len(texts))

        def __init__(self) -> None:
            self.calls: list[tuple[str, ...]] = []

        async def embed(self, values: tuple[str, ...], /) -> EmbeddingResult:
            self.calls.append(values)
            return EmbeddingResult(
                vectors=tuple(tuple(float(text == value) for text in texts) for value in values),
                usage=InferenceUsage(requests=1, input_tokens=len(values) * 7, output_tokens=0),
            )

    async def scenario() -> None:
        base = OfflineEmbedding()
        model = CoalescingEmbeddingModel(base, max_batch_size=6, coalesce_ms=0, cache_size=48)
        barrier = asyncio.Barrier(6)

        class StartTogether:
            profile = model.profile

            def __init__(self) -> None:
                self.arrivals = 0

            async def embed(self, values: tuple[str, ...], /) -> EmbeddingResult:
                if self.arrivals < 6:
                    self.arrivals += 1
                    await barrier.wait()
                return await model.embed(values)

        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'coalescing.db'}"))
        saved: list[tuple[str, MemoryHit]] = []
        async with open_builtin_contexts(config, embedding_model=StartTogether()) as contexts:
            scopes = tuple(f"coalescing-{index}" for index in range(6))
            services = [(await contexts.get(scope)).artifacts.memory for scope in scopes]
            entries = tuple(MemoryEntryInput(kind="fact", text=text) for text in texts)
            memories = await asyncio.wait_for(
                asyncio.gather(*(service.remember(memory=None, entries=entries) for service in services)), timeout=30
            )
            assert len(base.calls) == 4
            assert all(len(batch) == 6 for batch in base.calls)
            assert sorted(text for batch in base.calls for text in batch) == sorted(texts)
            for index, (scope, service, memory) in enumerate(zip(scopes, services, memories, strict=True)):
                assert memory is not None
                result = await service.search(texts[index], memories=(memory,), mode="vector", limit=1)
                hit = result.hits[0]
                assert hit.text == texts[index]
                saved.append((scope, hit))
            assert len(base.calls) == 4

        # A fresh wrapper has no cached vectors. Persisted indexes still work,
        # and the same new query is shared across independently stored scopes.
        restarted = CoalescingEmbeddingModel(base, max_batch_size=6, coalesce_ms=0, cache_size=48)
        async with open_builtin_contexts(config, embedding_model=restarted) as contexts:
            for scope, hit in saved:
                service = (await contexts.get(scope)).artifacts.memory
                citation = MemoryCitation(
                    memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
                )
                entry = await service.validate_citation(citation)
                assert entry.text == hit.text
                assert entry.entry_id == hit.entry_id
                assert entry.entry_version_id == hit.entry_version_id
                memory = await service.revision(hit.memory_ref)
                result = await service.search(texts[0], memories=(memory,), mode="vector", limit=1)
                assert result.hits[0].text == texts[0]
            assert base.calls[4:] == [(texts[0],)]

    asyncio.run(scenario())

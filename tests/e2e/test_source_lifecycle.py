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
import sqlite3
from pathlib import Path
from typing import Any, cast

import pytest
from sqlalchemy.exc import IntegrityError

from powercontext.artifacts import ArtifactRef
from powercontext.builtin.artifacts.memory import EmbeddingProfile, MemoryCitation, MemoryEntryInput
from powercontext.builtin.inference import EmbeddingResult
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.records import ArtifactWrite
from powercontext.builtin.runtime import (
    BuiltinConfig,
    BuiltinRuntime,
    CaptureSource,
    ContextAssembly,
    ContextAssemblySection,
    GetMemoryEntryRequest,
    GetTopicMemoryRequest,
    PrepareContextRequest,
    RememberMemoryRequest,
    SearchMemoryRequest,
    SearchTopicMemoryRequest,
    open_builtin_contexts,
    open_builtin_runtime,
)
from powercontext.builtin.runtime.source_lifecycle import SourceLifecycleError, SourceLifecycleEvent
from powercontext.builtin.scope import ScopeDraft
from powercontext.sources import SourceRef


class OfflineEmbedding:
    profile = EmbeddingProfile(profile_id="lifecycle-test", model="offline", dimension=2)

    async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
        # The survivor ranks behind withdrawn neighbors but clears semantic admission.
        return EmbeddingResult(vectors=tuple((0.8, 0.6) if "surviving" in text else (1.0, 0.0) for text in texts))


async def seed(runtime: BuiltinRuntime, key: str = "scope") -> tuple[str, SourceRef, MemoryCitation, ArtifactRef]:
    assert runtime.scopes is not None
    scope = await runtime.scopes.create(ScopeDraft(title=key, summary="Lifecycle fixture", idempotency_key=key))
    sid = scope.scope_id
    source = await runtime.sources.for_scope(sid).capture(
        CaptureSource(source_id="raw", content="Original evidence.", metadata={})
    )
    lifecycle = runtime.lifecycle.for_scope(sid)
    await lifecycle.register_source("z-root", source.source_ref, revision=3)
    result = await runtime.memory.for_scope(sid).remember(
        RememberMemoryRequest(entries=(MemoryEntryInput(kind="fact", text="lifecycle fact original body"),))
    )
    assert result.entry is not None
    citation = result.entry.citation
    await lifecycle.register_memory("b-fact", citation, parents=("z-root",), policy="all")
    created = await runtime.records.for_scope(sid).create_artifact(
        "topic-memory",
        ArtifactWrite(
            content={"title": "lifecycle topic", "summary": "lifecycle summary", "detail": "Original detail."}
        ),
    )
    topic = ArtifactRef(family="topic-memory", artifact_id=created.artifact_id, revision=created.revision)
    await lifecycle.register_topic("a-topic", topic, parents=("b-fact",), policy="any")
    return sid, source.source_ref, citation, topic


@pytest.mark.parametrize("boundary", ["memory_revision", "graph_state"])
def test_storage_failure_rolls_back_native_state_and_same_event_recovers_after_restart(
    tmp_path: Path, boundary: str
) -> None:
    path = tmp_path / "lifecycle.db"
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{path}"))
    withdrawal = SourceLifecycleEvent(node_id="z-root", revision=3, sequence=1, available=False, reason="withdraw")

    async def scenario() -> None:
        async with open_builtin_runtime(config) as runtime:
            sid, source, citation, topic = await seed(runtime)
            lifecycle = runtime.lifecycle.for_scope(sid)
            before = (await runtime.memory.for_scope(sid).list()).memory_ref
            assert before is not None
            with sqlite3.connect(path) as connection:
                if boundary == "memory_revision":
                    connection.execute(
                        "CREATE TRIGGER fail_lifecycle AFTER INSERT ON pc_artifacts WHEN NEW.family = 'memory' "
                        "BEGIN SELECT RAISE(ABORT, 'controlled lifecycle failure'); END"
                    )
                else:
                    connection.execute(
                        "CREATE TRIGGER fail_lifecycle BEFORE UPDATE ON pc_source_lifecycle_nodes "
                        "BEGIN SELECT RAISE(ABORT, 'controlled lifecycle failure'); END"
                    )
            with pytest.raises(IntegrityError, match="controlled lifecycle failure"):
                await lifecycle.apply(withdrawal)
            assert (await runtime.memory.for_scope(sid).list()).memory_ref == before
            assert await lifecycle.resolve("z-root", purpose="generation") == source
            assert await lifecycle.resolve("b-fact", purpose="generation") == citation
            assert (await runtime.topic_memory.for_scope(sid).search(SearchTopicMemoryRequest(query="lifecycle"))).hits
        with sqlite3.connect(path) as connection:
            connection.execute("DROP TRIGGER fail_lifecycle")
        async with open_builtin_runtime(config) as runtime:
            lifecycle = runtime.lifecycle.for_scope(sid)
            assert await lifecycle.apply(withdrawal) == []
            memory = runtime.memory.for_scope(sid)
            retired = await memory.list(include_inactive=True)
            assert retired.memory_ref is not None
            assert retired.memory_ref.revision == before.revision + 1
            assert retired.entries[0].state == "inactive"
            assert not (await memory.search(SearchMemoryRequest(query="lifecycle", mode="fts"))).hits
            assert not (
                await runtime.topic_memory.for_scope(sid).search(SearchTopicMemoryRequest(query="lifecycle"))
            ).hits
            assert not (await runtime.topic_memory.for_scope(sid).browse(limit=10))
            assert (
                await memory.get(GetMemoryEntryRequest(citation=citation))
            ).entry.text == "lifecycle fact original body"
            assert (
                await runtime.topic_memory.for_scope(sid).get(GetTopicMemoryRequest(artifact=topic))
            ).topic.as_ref() == topic
            assert await lifecycle.resolve("b-fact", purpose="audit") == citation
            for node in ("z-root", "b-fact", "a-topic"):
                with pytest.raises(SourceLifecycleError):
                    await lifecycle.resolve(node, purpose="generation")
            assert await lifecycle.apply(withdrawal) == []
            assert (await memory.list(include_inactive=True)).memory_ref == retired.memory_ref
            restored = withdrawal.model_copy(update={"sequence": 2, "available": True})
            assert await lifecycle.apply(restored) == ["a-topic", "b-fact", "z-root"]
            assert (await memory.list()).entries[0].entry.entry_version_id == citation.entry_version_id
            assert (await memory.search(SearchMemoryRequest(query="lifecycle", mode="fts"))).hits
            assert (await runtime.topic_memory.for_scope(sid).search(SearchTopicMemoryRequest(query="lifecycle"))).hits

    asyncio.run(scenario())


def test_scope_isolation_idempotent_bindings_and_event_sequence_errors(tmp_path: Path) -> None:
    async def scenario() -> None:
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'isolated.db'}"))
        async with open_builtin_runtime(config) as runtime:
            left, source, citation, topic = await seed(runtime, "left")
            right, *_ = await seed(runtime, "right")
            lifecycle = runtime.lifecycle.for_scope(left)
            event = SourceLifecycleEvent(node_id="z-root", revision=3, sequence=5, available=False, reason="withdraw")
            await lifecycle.apply(event)
            before = (await runtime.memory.for_scope(left).list(include_inactive=True)).memory_ref
            await lifecycle.register_source("z-root", source, revision=3)
            await lifecycle.register_memory("b-fact", citation, parents=("z-root",), policy="all")
            await lifecycle.register_topic("a-topic", topic, parents=("b-fact",), policy="any")
            assert (await runtime.memory.for_scope(left).list(include_inactive=True)).memory_ref == before
            assert (await runtime.memory.for_scope(right).list()).entries[0].state == "active"
            assert (
                await runtime.topic_memory.for_scope(right).search(SearchTopicMemoryRequest(query="lifecycle"))
            ).hits
            invalid = [
                event.model_copy(update={"sequence": 4}),
                event.model_copy(update={"reason": "different reason"}),
                event.model_copy(update={"available": True}),
                event.model_copy(update={"revision": 4, "sequence": 6}),
                event.model_copy(update={"node_id": "b-fact", "sequence": 6}),
            ]
            for value in invalid:
                with pytest.raises(SourceLifecycleError):
                    await lifecycle.apply(value)
            with pytest.raises(SourceLifecycleError):
                await lifecycle.register_source("z-root", source, revision=4)
            with pytest.raises(SourceLifecycleError):
                await lifecycle.register_source(
                    "missing", SourceRef(source_type="content", source_id="absent"), revision=1
                )
            for parents in ((), ("absent",), ("z-root", "z-root"), ("new",)):
                with pytest.raises(SourceLifecycleError):
                    await lifecycle.register_memory("new", citation, parents=parents, policy="all")
            with pytest.raises(SourceLifecycleError):
                await lifecycle.resolve("b-fact", purpose=cast(Any, "unknown"))
            with pytest.raises(SourceLifecycleError):
                await lifecycle.resolve("unknown", purpose="audit")
            with pytest.raises(SourceLifecycleError):
                await runtime.lifecycle.for_scope(right).register_memory(
                    "foreign", citation, parents=("z-root",), policy="any"
                )
            assert (await runtime.memory.for_scope(left).list(include_inactive=True)).memory_ref == before

    asyncio.run(scenario())


def test_large_lifecycle_versions_and_long_node_ids_persist_without_new_memory_revisions(tmp_path: Path) -> None:
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'large-version.db'}"))
    node_id = " 根节点 " * 100
    event = SourceLifecycleEvent(node_id=node_id, revision=2**70, sequence=2**80, available=False, reason="撤回")

    async def scenario() -> None:
        async with open_builtin_runtime(config) as runtime:
            sid, source, *_ = await seed(runtime)
            service = runtime.lifecycle.for_scope(sid)
            await service.register_source(node_id, source, revision=event.revision)
            await service.apply(event)
        async with open_builtin_runtime(config) as runtime:
            service = runtime.lifecycle.for_scope(sid)
            await service.register_source(node_id, source, revision=event.revision)
            assert await service.resolve(node_id, purpose="audit") == source
            with pytest.raises(SourceLifecycleError):
                await service.resolve(node_id, purpose="generation")
            before = (await runtime.memory.for_scope(sid).list()).memory_ref
            await service.apply(event)
            assert (await runtime.memory.for_scope(sid).list()).memory_ref == before

    asyncio.run(scenario())


def test_topic_eligibility_filters_before_fts_and_vector_candidate_limits_and_survives_restart(tmp_path: Path) -> None:
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'vectors.db'}"))
    embedding = OfflineEmbedding()

    async def scenario() -> None:
        async with open_builtin_runtime(config, embedding_model=embedding) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="Vectors", summary="Eligibility", idempotency_key="vector")
            )
            sid = scope.scope_id
            service = runtime.lifecycle.for_scope(sid)
            for name in ("withdrawn", "surviving"):
                receipt = await runtime.sources.for_scope(sid).capture(
                    CaptureSource(source_id=name, content=name, metadata={})
                )
                await service.register_source(name, receipt.source_ref, revision=1)
            survivor: ArtifactRef | None = None
            for index in range(41):
                name = "surviving" if index == 40 else f"withdrawn{index}"
                created = await runtime.records.for_scope(sid).create_artifact(
                    "topic-memory",
                    ArtifactWrite(
                        content={"title": name, "summary": f"common {name}", "detail": f"common detail {name}"}
                    ),
                )
                ref = ArtifactRef(family="topic-memory", artifact_id=created.artifact_id, revision=created.revision)
                await service.register_topic(
                    name + "-topic", ref, parents=("surviving" if index == 40 else "withdrawn",), policy="all"
                )
                if index == 40:
                    survivor = ref
            assert survivor is not None
            await service.apply(
                SourceLifecycleEvent(node_id="withdrawn", revision=1, sequence=1, available=False, reason="withdraw")
            )
            app = runtime.topic_memory.for_scope(sid)
            for allow_embedding in (False, True):
                result = await app.search(
                    SearchTopicMemoryRequest(query="common", limit=1), allow_embedding=allow_embedding
                )
                assert [hit.artifact_ref for hit in result.hits] == [survivor]
            prepared = await runtime.context.for_scope(sid).prepare(
                PrepareContextRequest(
                    query="common",
                    max_bytes=4096,
                    assembly=ContextAssembly(sections=(ContextAssemblySection(family="topic-memory", limit=1),)),
                )
            )
            assert prepared.content is not None
            assert "surviving" in prepared.content and "withdrawn" not in prepared.content
        async with open_builtin_contexts(config, embedding_model=embedding) as contexts:
            result = await contexts.search_topic_memories(
                sid, "semantic", limit=1, mode="vector", query_vector=(1.0, 0.0), embedding_profile=embedding.profile
            )
            assert [hit.artifact_ref for hit in result.hits] == [survivor]
            assert "topic_vector" in result.hits[0].matched_by
        async with open_builtin_runtime(config, embedding_model=embedding) as runtime:
            await runtime.lifecycle.for_scope(sid).apply(
                SourceLifecycleEvent(node_id="withdrawn", revision=1, sequence=2, available=True, reason="restore")
            )
            assert len(await runtime.topic_memory.for_scope(sid).browse(limit=100)) == 41

    asyncio.run(scenario())

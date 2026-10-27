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

"""Execute single-statement Memory candidates against the embedded seekdb engine."""

from __future__ import annotations

import math
import re
from collections.abc import Iterator
from contextlib import contextmanager
from time import perf_counter
from typing import Any

import pytest
from sqlalchemy import Engine, event, select

from powercontext.builtin.artifacts.memory import (
    EmbeddingProfile,
    MemoryCitation,
    MemoryEntryInput,
    MemorySearchRequest,
)
from powercontext.builtin.artifacts.memory.fusion import admit_fts_candidates, admit_vector_candidates, fuse_rankings
from powercontext.builtin.inference import EmbeddingResult
from powercontext.builtin.persistence.memory_index import CompositeMemoryIndex
from powercontext.builtin.persistence.oceanbase.memory_index import OceanBaseMemoryFTSIndex, OceanBaseMemoryVectorIndex
from powercontext.builtin.persistence.seekdb import SeekDBConfig
from powercontext.builtin.persistence.seekdb.memory_index import SeekDBMemoryIndex
from powercontext.builtin.persistence.tables import MEMORY_ENTRY_HEADS_TABLE
from powercontext.builtin.runtime import BuiltinConfig, open_builtin_contexts
from powercontext.builtin.tags import MemoryEntryTagTarget, TagFilter

pytest.importorskip("pylibseekdb")

PROFILE = EmbeddingProfile(
    profile_id="native-hybrid-regression-v1", model="offline", dimension=384, distance="l2", normalization="unit"
)


class _Embedding:
    profile = PROFILE

    async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
        # A dense, deterministic unit vector for each numeric record/query. No model/network.
        vectors = []
        for text in texts:
            match = re.search(r"\d+", text)
            assert match is not None
            number = int(match[0])
            values = tuple(math.sin((number + 1) * (dimension + 1) * 0.031) for dimension in range(384))
            norm = math.sqrt(sum(value * value for value in values))
            vectors.append(tuple(value / norm for value in values))
        return EmbeddingResult(vectors=tuple(vectors))


@contextmanager
def _candidates() -> Iterator[list[tuple[str, Any]]]:
    statements: list[tuple[str, Any]] = []

    def record(_connection, _cursor, statement, parameters, _context, _executemany):
        if "AGAINST" in statement.upper() or "l2_distance(" in statement.lower():
            statements.append((statement, parameters))

    event.listen(Engine, "before_cursor_execute", record)
    try:
        yield statements
    finally:
        event.remove(Engine, "before_cursor_execute", record)


@pytest.mark.asyncio
async def test_native_hybrid_matches_dual_queries_and_preserves_current_identity(tmp_path) -> None:
    config = BuiltinConfig(database=SeekDBConfig(path=tmp_path / "db"))
    model = _Embedding()
    combined = SeekDBMemoryIndex(PROFILE)
    dual = CompositeMemoryIndex(OceanBaseMemoryFTSIndex(), OceanBaseMemoryVectorIndex(PROFILE))
    latencies = []
    saved: list[tuple[str, MemoryCitation, str]] = []
    async with open_builtin_contexts(config, embedding_model=model) as contexts:
        for scope in ("research-a", "research-b", "research-c"):
            memory = (await contexts.get(scope)).artifacts.memory
            head = await memory.remember(
                memory=None,
                entries=tuple(
                    MemoryEntryInput(kind="fact", text=f"Protein pathway record {index}: original evidence 证据.")
                    for index in range(172)
                ),
                mode="append",
            )
            assert head is not None
            latest = await memory.remember(
                memory=head,
                entries=(MemoryEntryInput(kind="fact", text="Protein pathway record 172: appended."),),
                mode="append",
            )
            assert latest is not None
            async with contexts.database.transaction() as connection:
                old_rows = (
                    await connection.scalars(
                        select(MEMORY_ENTRY_HEADS_TABLE.c.head_revision).where(
                            MEMORY_ENTRY_HEADS_TABLE.c.scope_id == scope,
                            MEMORY_ENTRY_HEADS_TABLE.c.memory_artifact_id == latest.artifact_id,
                        )
                    )
                ).all()
                assert min(old_rows) < latest.revision

            for query_number in range(20):
                query = f"Protein pathway record {query_number}"
                vector = (await model.embed((query,))).vectors[0]
                request = MemorySearchRequest(
                    query=query,
                    analyzed_query=query,
                    memories=(latest.as_ref(),),
                    candidate_limit=40,
                    mode="hybrid",
                    query_vector=vector,
                    embedding_profile=PROFILE,
                )
                async with contexts.database.transaction() as connection:
                    with _candidates() as statements:
                        selected = await combined.search(connection, scope, request)
                    assert len(statements) == 1
                    baseline = await dual.search(connection, scope, request)
                    assert selected.fts == baseline.fts
                    assert selected.vector == baseline.vector
                    assert len(selected.fts) == len(selected.vector) == 40
                    if query_number == 0:
                        statement, parameters = statements[0]
                        plan = chr(10).join(
                            str(row[0])
                            for row in (await connection.exec_driver_sql(f"EXPLAIN {statement}", parameters)).all()
                        )
                        assert "TEXT RETRIEVAL SCAN" in plan
                        assert "VECTOR INDEX" in plan
                expected = fuse_rankings(
                    fts=admit_fts_candidates(query, baseline.fts),
                    vector=admit_vector_candidates(baseline.vector),
                    limit=10,
                )
                started = perf_counter()
                with _candidates() as statements:
                    result = await memory.search(query, memories=(latest,), mode="hybrid", limit=10)
                latencies.append((perf_counter() - started) * 1000)
                assert len(statements) == 1
                assert result.hits == expected
                assert len({(hit.entry_id, hit.entry_version_id) for hit in result.hits}) == len(result.hits)
                assert result.hits == (await memory.search(query, memories=(latest,), mode="hybrid", limit=10)).hits
                for hit_index, hit in enumerate(result.hits):
                    assert hit.memory_ref == latest.as_ref()
                    assert hit.matched_by and set(hit.matched_by) <= {"fts", "vector"}
                    citation = MemoryCitation(
                        memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
                    )
                    assert (await memory.validate_citation(citation)).text == hit.text
                    if hit_index == 0:
                        saved.append((scope, citation, hit.text))

            # More than a full candidate window of closer untagged rows cannot starve tagged rows.
            entries = await memory.entries(latest)
            for index, entry in enumerate(entries[-3:]):
                target = MemoryEntryTagTarget(artifact_id=latest.artifact_id, entry_id=entry.entry_id)
                tags = await contexts.records.get_tags(scope, target)
                await contexts.records.replace_tags(
                    scope,
                    target,
                    ("chosen", "shared") if index < 2 else ("shared",),
                    expected_etag=tags.etag,
                )
            for tag_filter, count in (
                (TagFilter(tags=("chosen", "shared"), match="all"), 2),
                (TagFilter(tags=("chosen", "shared"), match="any"), 3),
                (TagFilter(tags=("missing",)), 0),
            ):
                request = request.model_copy(update={"candidate_limit": 2, "tag_filter": tag_filter})
                async with contexts.database.transaction() as connection:
                    with _candidates() as statements:
                        selected = await combined.search(connection, scope, request)
                    assert len(statements) == 1
                    baseline = await dual.search(connection, scope, request)
                    statement, parameters = statements[0]
                    plan = chr(10).join(
                        str(row[0])
                        for row in (await connection.exec_driver_sql(f"EXPLAIN {statement}", parameters)).all()
                    )
                    assert "TEXT RETRIEVAL SCAN" in plan
                    assert "VECTOR INDEX" in plan
                assert selected == baseline
                assert len(selected.fts) == len(selected.vector) == min(count, 2)
                assert all(hit.entry_id in {entry.entry_id for entry in entries[-3:]} for hit in selected.fts)

    async with open_builtin_contexts(config, embedding_model=model) as reopened:
        for scope, citation, text in saved:
            memory = (await reopened.get(scope)).artifacts.memory
            assert (await memory.validate_citation(citation)).text == text
            head = await memory.revision(citation.memory_ref)
            result = await memory.search(text, memories=(head,), mode="hybrid", limit=10)
            assert any(hit.entry_version_id == citation.entry_version_id for hit in result.hits)
    print(f"Native synthetic Memory.search p50: {sorted(latencies)[len(latencies) // 2]:.2f} ms")

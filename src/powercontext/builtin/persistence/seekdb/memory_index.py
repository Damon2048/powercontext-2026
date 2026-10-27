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

"""seekdb Memory candidates from a single native FULLTEXT/vector statement."""

from __future__ import annotations

from pyobvector import VECTOR
from sqlalchemy import bindparam, text
from sqlalchemy.ext.asyncio import AsyncConnection
from typing_extensions import override

from powercontext.builtin.artifacts.memory import (
    CapabilityNotSupportedError,
    EmbeddingProfile,
    MemorySearchChannels,
    MemorySearchRequest,
)
from powercontext.builtin.artifacts.memory.canonical import validate_embedding
from powercontext.builtin.persistence.memory_index import CompositeMemoryIndex, memory_channel_hits
from powercontext.builtin.persistence.oceanbase.memory_index import OceanBaseMemoryFTSIndex, OceanBaseMemoryVectorIndex
from powercontext.builtin.persistence.tags import memory_tag_parameters, memory_tag_sql

_HYBRID_SQL = """
SELECT * FROM (
    SELECT 'fts' AS channel, m.memory_artifact_id, m.head_revision,
           m.entry_id, m.entry_version_id, v.text, NULL AS distance,
           -MATCH(m.searchable_text) AGAINST (:query) AS ordering
    FROM pc_memory_entry_heads AS m
    JOIN pc_memory_entry_versions AS v
      ON v.scope_id = m.scope_id
     AND v.memory_artifact_id = m.memory_artifact_id
     AND v.entry_version_id = m.entry_version_id
    WHERE m.scope_id = :scope_id
      AND m.memory_artifact_id IN :memory_artifact_ids
      AND MATCH(m.searchable_text) AGAINST (:query)
      {tags}
    ORDER BY ordering, m.memory_artifact_id, m.entry_id, m.entry_version_id
    LIMIT :candidate_limit
) AS fts_candidates
UNION ALL
SELECT * FROM (
    SELECT 'vector' AS channel, m.memory_artifact_id, m.head_revision,
           m.entry_id, m.entry_version_id, v.text,
           l2_distance(m.embedding, :query_vector) AS distance,
           l2_distance(m.embedding, :query_vector) AS ordering
    FROM pc_memory_vector_entries AS m
    {vector_tags_join}
    JOIN pc_memory_entry_versions AS v
      ON v.scope_id = m.scope_id
     AND v.memory_artifact_id = m.memory_artifact_id
     AND v.entry_version_id = m.entry_version_id
    WHERE m.scope_id = :scope_id
      AND m.memory_artifact_id IN :memory_artifact_ids
    ORDER BY l2_distance(m.embedding, :query_vector) APPROXIMATE
    LIMIT :candidate_limit
) AS vector_candidates
ORDER BY channel, ordering, memory_artifact_id, entry_id, entry_version_id
"""


_VECTOR_TAGS_JOIN = """
JOIN (
    SELECT tags.scope_id, tags.artifact_id, tags.target_id
    FROM pc_artifact_tags AS tags
    WHERE tags.scope_id = :scope_id
      AND tags.family = 'memory'
      AND tags.artifact_id IN :memory_artifact_ids
      AND tags.target_type = 'memory_entry'
      AND tags.tag_key_hash IN :tag_hashes
      AND tags.tag_key IN :tag_keys
    GROUP BY tags.scope_id, tags.artifact_id, tags.target_id
    HAVING COUNT(*) >= :tag_minimum
) AS selected_tags
  ON selected_tags.scope_id = m.scope_id
 AND selected_tags.artifact_id = m.memory_artifact_id
 AND selected_tags.target_id = m.entry_id
"""


class SeekDBMemoryIndex(CompositeMemoryIndex):
    """Keep native projections and single-channel behavior; combine hybrid reads."""

    def __init__(self, profile: EmbeddingProfile) -> None:
        self._vector = OceanBaseMemoryVectorIndex(profile)
        super().__init__(OceanBaseMemoryFTSIndex(), self._vector)
        parameters = (
            bindparam("memory_artifact_ids", expanding=True),
            bindparam("query_vector", type_=VECTOR(profile.dimension)),
        )
        self._hybrid_sql = text(_HYBRID_SQL.format(tags="", vector_tags_join="")).bindparams(*parameters)
        # A correlated tag subquery can be evaluated after ANN top-k in seekdb.
        # Join the qualifying identity set so tagged rows participate before LIMIT.
        self._tagged_hybrid_sql = text(
            _HYBRID_SQL.format(tags=memory_tag_sql("m"), vector_tags_join=_VECTOR_TAGS_JOIN)
        ).bindparams(
            *parameters,
            bindparam("tag_keys", expanding=True),
            bindparam("tag_hashes", expanding=True),
        )

    @override
    async def search(
        self,
        connection: AsyncConnection,
        scope_id: str,
        request: MemorySearchRequest,
        /,
    ) -> MemorySearchChannels:
        if request.mode != "hybrid":
            return await super().search(connection, scope_id, request)
        if request.embedding_profile != self._vector.profile or request.query_vector is None:
            raise CapabilityNotSupportedError("embedding-profile")
        if not await self._vector.vector_complete(connection, scope_id, request.memories, self._vector.profile):
            raise CapabilityNotSupportedError("vector")
        rows = (
            (
                await connection.execute(
                    self._hybrid_sql if request.tag_filter is None else self._tagged_hybrid_sql,
                    {
                        "scope_id": scope_id,
                        "memory_artifact_ids": tuple(memory.artifact_id for memory in request.memories),
                        "query": request.analyzed_query,
                        "query_vector": validate_embedding(
                            request.query_vector, dimension=self._vector.profile.dimension
                        ),
                        "candidate_limit": request.candidate_limit,
                        **memory_tag_parameters(request.tag_filter),
                    },
                )
            )
            .mappings()
            .all()
        )
        # Rows retain per-channel order; the existing service owns admission and fusion.
        # Requested refs are authoritative, including unchanged older projection rows.
        return MemorySearchChannels(
            fts=memory_channel_hits((row for row in rows if row["channel"] == "fts"), request.memories),
            vector=memory_channel_hits((row for row in rows if row["channel"] == "vector"), request.memories),
        )

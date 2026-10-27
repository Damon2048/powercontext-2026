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

"""Scope-local dependency registrations and durable eligibility state."""

from __future__ import annotations

import hashlib
from typing import Literal

from pydantic import BaseModel, ConfigDict, JsonValue
from sqlalchemy import insert, select, update
from sqlalchemy.ext.asyncio import AsyncConnection

from powercontext.builtin.persistence.codec import dump_model, load_model, stored_bytes
from powercontext.builtin.persistence.tables import SOURCE_LIFECYCLE_NODES_TABLE


class StoredLifecycleNode(BaseModel):
    """An immutable binding with its latest committed eligibility and event."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    node_id: str
    kind: Literal["source", "memory", "topic"]
    reference: dict[str, JsonValue]
    parents: tuple[str, ...] = ()
    policy: Literal["all", "any"] = "all"
    revision: int | None = None
    available: bool = True
    event: dict[str, JsonValue] | None = None


class SourceLifecycleRepository:
    """Join the caller's transaction, including native Memory state writes."""

    async def load(self, connection: AsyncConnection, scope_id: str) -> dict[str, StoredLifecycleNode]:
        table = SOURCE_LIFECYCLE_NODES_TABLE
        rows = (
            await connection.execute(
                select(table.c.payload).where(table.c.scope_id == scope_id).order_by(table.c.position)
            )
        ).scalars()
        nodes = [
            load_model(StoredLifecycleNode, stored_bytes(row, column="payload"), kind="lifecycle", name="node")
            for row in rows
        ]
        return {node.node_id: node for node in nodes}

    async def save(
        self, connection: AsyncConnection, scope_id: str, node: StoredLifecycleNode, *, position: int | None = None
    ) -> None:
        table = SOURCE_LIFECYCLE_NODES_TABLE
        # Node IDs have no public length limit. Hash only the storage key;
        # preserve the exact caller identity in the authoritative payload.
        key = hashlib.sha256(node.node_id.encode("utf-8")).hexdigest()
        values = {
            "kind": node.kind,
            "artifact_id": node.reference.get("artifact_id") if node.kind == "topic" else None,
            "available": node.available,
            "payload": dump_model(node, kind="lifecycle", name="node"),
        }
        if position is None:
            await connection.execute(
                update(table).where(table.c.scope_id == scope_id, table.c.node_key == key).values(**values)
            )
        else:
            await connection.execute(insert(table).values(scope_id=scope_id, node_key=key, position=position, **values))


async def unavailable_topic_ids(connection: AsyncConnection, scope_id: str) -> tuple[str, ...]:
    """Read only unavailable Topic identities for pre-ranking eligibility filters."""

    table = SOURCE_LIFECYCLE_NODES_TABLE
    rows = await connection.scalars(
        select(table.c.artifact_id)
        .where(table.c.scope_id == scope_id, table.c.kind == "topic", table.c.available.is_(False))
        .distinct()
    )
    return tuple(str(value) for value in rows)

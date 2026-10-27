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

"""Durable Source eligibility propagated through immutable evidence dependencies."""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, StrictStr, field_validator
from sqlalchemy.ext.asyncio import AsyncConnection

from powercontext.artifacts import ArtifactRef
from powercontext.builtin.artifacts.memory import MemoryCitation, MemoryEntryVersion
from powercontext.builtin.artifacts.memory.errors import InvalidMemoryCitationError, MemoryEntryNotFoundError
from powercontext.builtin.artifacts.memory.service import MemoryService
from powercontext.builtin.persistence.database import AsyncDatabase
from powercontext.builtin.persistence.errors import RepositoryNotFoundError
from powercontext.builtin.persistence.source_lifecycle import SourceLifecycleRepository, StoredLifecycleNode
from powercontext.builtin.persistence.sources import SourceRepository
from powercontext.builtin.persistence.topic_memory import TopicMemoryRepository
from powercontext.builtin.sources import validate_scope_id
from powercontext.errors import ArtifactNotFoundError
from powercontext.sources import SourceRef

if TYPE_CHECKING:
    from powercontext.builtin.runtime.application import BuiltinRuntime


class SourceLifecycleError(ValueError):
    """A lifecycle registration, event or requested use violates its contract."""


class SourceLifecycleEvent(BaseModel):
    """One strictly typed, replayable state event for a registered Source."""

    model_config = ConfigDict(extra="forbid", frozen=True)
    node_id: StrictStr
    reason: StrictStr
    revision: StrictInt = Field(gt=0)
    sequence: StrictInt = Field(gt=0)
    available: StrictBool

    @field_validator("node_id", "reason")
    @classmethod
    def nonblank(cls, value: str) -> str:
        _require_text(value)
        return value


@dataclass(frozen=True, slots=True)
class SourceLifecycleStorage:
    """Relational resources bound by the composition root for one Scope."""

    database: AsyncDatabase
    sources: SourceRepository
    topics: TopicMemoryRepository
    memory: Callable[[AsyncConnection], MemoryService]


class SourceLifecycleApplication:
    """Select lifecycle operations for one registered Runtime Scope."""

    def __init__(self, runtime: BuiltinRuntime, storage: Callable[[str], SourceLifecycleStorage] | None) -> None:
        self._runtime = runtime
        self._storage = storage

    def for_scope(self, scope_id: str) -> ScopedSourceLifecycle:
        return ScopedSourceLifecycle(self._runtime, validate_scope_id(scope_id), self._storage)


class ScopedSourceLifecycle:
    """Atomically commit graph state, native Memory status and event progress."""

    def __init__(
        self, runtime: BuiltinRuntime, scope_id: str, storage: Callable[[str], SourceLifecycleStorage] | None
    ) -> None:
        self._runtime = runtime
        self.scope_id = scope_id
        self._factory = storage

    def _storage(self) -> SourceLifecycleStorage:
        if self._factory is None:
            raise SourceLifecycleError("lifecycle storage is not configured")  # noqa: TRY003
        return self._factory(self.scope_id)

    async def register_source(self, node_id: str, source_ref: SourceRef, *, revision: int) -> None:
        _require_text(node_id)
        if type(revision) is not int or revision < 1 or not isinstance(source_ref, SourceRef):
            raise SourceLifecycleError("Source registration requires a reference and positive integer revision")  # noqa: TRY003
        await self._register(
            StoredLifecycleNode(
                node_id=node_id, kind="source", reference=source_ref.model_dump(mode="json"), revision=revision
            )
        )

    async def register_memory(
        self, node_id: str, citation: MemoryCitation, *, parents: tuple[str, ...], policy: Literal["all", "any"]
    ) -> None:
        if not isinstance(citation, MemoryCitation):
            raise SourceLifecycleError("Memory registration requires an exact citation")  # noqa: TRY003
        await self._register(_derived(node_id, "memory", citation, parents, policy))

    async def register_topic(
        self, node_id: str, artifact_ref: ArtifactRef, *, parents: tuple[str, ...], policy: Literal["all", "any"]
    ) -> None:
        if not isinstance(artifact_ref, ArtifactRef) or artifact_ref.family != "topic-memory":
            raise SourceLifecycleError("Topic registration requires a Topic Memory reference")  # noqa: TRY003
        await self._register(_derived(node_id, "topic", artifact_ref, parents, policy))

    async def _register(self, node: StoredLifecycleNode) -> None:
        storage = self._storage()
        repository = SourceLifecycleRepository()
        async with (
            self._runtime._scope_operation(self.scope_id),
            self._runtime._locked(self.scope_id),
            storage.database.transaction() as connection,
        ):
            nodes = await repository.load(connection, self.scope_id)
            previous = nodes.get(node.node_id)
            if previous is not None:
                binding = previous.model_copy(update={"available": True, "event": None})
                if binding != node:
                    raise SourceLifecycleError("node ID is already bound to another registration")  # noqa: TRY003
                return
            if any(parent not in nodes for parent in node.parents):
                raise SourceLifecycleError("all parents must be registered before their child")  # noqa: TRY003
            await self._validate_reference(connection, storage, node)
            if node.parents:
                available = (all if node.policy == "all" else any)(nodes[parent].available for parent in node.parents)
                node = node.model_copy(update={"available": available})
            nodes[node.node_id] = node
            await _sync_memories(connection, storage, nodes, "lifecycle registration")
            await repository.save(connection, self.scope_id, node, position=len(nodes))

    async def _validate_reference(
        self, connection: AsyncConnection, storage: SourceLifecycleStorage, node: StoredLifecycleNode
    ) -> None:
        try:
            if node.kind == "source":
                await storage.sources.get(connection, self.scope_id, SourceRef.model_validate(node.reference))
            elif node.kind == "topic":
                await storage.topics.get_exact(connection, self.scope_id, ArtifactRef.model_validate(node.reference))
            else:
                await storage.memory(connection).validate_citation(MemoryCitation.model_validate(node.reference))
        except (
            RepositoryNotFoundError,
            ArtifactNotFoundError,
            InvalidMemoryCitationError,
            MemoryEntryNotFoundError,
        ) as error:
            raise SourceLifecycleError("registered reference must exist and be readable in this Scope") from error  # noqa: TRY003

    async def apply(self, event: SourceLifecycleEvent) -> list[str]:
        if not isinstance(event, SourceLifecycleEvent):
            raise SourceLifecycleError("apply requires a validated SourceLifecycleEvent")  # noqa: TRY003
        storage = self._storage()
        repository = SourceLifecycleRepository()
        async with (
            self._runtime._scope_operation(self.scope_id),
            self._runtime._locked(self.scope_id),
            storage.database.transaction() as connection,
        ):
            nodes = await repository.load(connection, self.scope_id)
            source = nodes.get(event.node_id)
            if source is None or source.kind != "source" or source.revision != event.revision:
                raise SourceLifecycleError("event must match a registered Source and lifecycle revision")  # noqa: TRY003
            payload = event.model_dump(mode="json")
            if source.event is not None:
                latest = SourceLifecycleEvent.model_validate(source.event)
                if event.sequence < latest.sequence or (event.sequence == latest.sequence and event != latest):
                    raise SourceLifecycleError("event sequence is stale or conflicts with a committed event")  # noqa: TRY003
                if event == latest:
                    return sorted(node_id for node_id, node in nodes.items() if node.available)
            updated = dict(nodes)
            updated[event.node_id] = source.model_copy(update={"available": event.available, "event": payload})
            # Parents must precede children at registration, so persisted order
            # is topological even when lexical node order is different.
            for node_id, node in nodes.items():
                if node.kind != "source":
                    available = (all if node.policy == "all" else any)(
                        updated[parent].available for parent in node.parents
                    )
                    updated[node_id] = node.model_copy(update={"available": available})
            await _sync_memories(connection, storage, updated, event.reason)
            for node_id, node in updated.items():
                if node != nodes[node_id]:
                    await repository.save(connection, self.scope_id, node)
            return sorted(node_id for node_id, node in updated.items() if node.available)

    async def resolve(
        self, node_id: str, *, purpose: Literal["generation", "audit"]
    ) -> SourceRef | MemoryCitation | ArtifactRef:
        _require_text(node_id)
        if not isinstance(purpose, str) or purpose not in {"generation", "audit"}:
            raise SourceLifecycleError("unknown lifecycle resolution purpose")  # noqa: TRY003
        storage = self._storage()
        async with self._runtime._scope_operation(self.scope_id), storage.database.transaction() as connection:
            nodes = await SourceLifecycleRepository().load(connection, self.scope_id)
            node = nodes.get(node_id)
            if node is None or (purpose == "generation" and not node.available):
                raise SourceLifecycleError("node is unknown or unavailable for generation")  # noqa: TRY003
            model = {"source": SourceRef, "memory": MemoryCitation, "topic": ArtifactRef}[node.kind]
            return model.model_validate(node.reference)


def _require_text(value: str) -> None:
    if not isinstance(value, str) or not value.strip():
        raise SourceLifecycleError("lifecycle text fields must be nonblank strings")  # noqa: TRY003


def _derived(
    node_id: str,
    kind: Literal["memory", "topic"],
    reference: MemoryCitation | ArtifactRef,
    parents: tuple[str, ...],
    policy: Literal["all", "any"],
) -> StoredLifecycleNode:
    _require_text(node_id)
    if (
        not isinstance(policy, str)
        or policy not in {"all", "any"}
        or not isinstance(parents, (tuple, list))
        or not parents
    ):
        raise SourceLifecycleError("derived nodes require parents and an all/any policy")  # noqa: TRY003
    for parent in parents:
        _require_text(parent)
    if node_id in parents or len(set(parents)) != len(parents):
        raise SourceLifecycleError("parents must be distinct and cannot include the child")  # noqa: TRY003
    return StoredLifecycleNode(
        node_id=node_id,
        kind=kind,
        reference=reference.model_dump(mode="json"),
        parents=tuple(sorted(parents)),
        policy=policy,
    )


def _memory_bindings(nodes: dict[str, StoredLifecycleNode]) -> dict[str, dict[str, tuple[str, bool]]]:
    groups: dict[str, dict[str, tuple[str, bool]]] = defaultdict(dict)
    for node in nodes.values():
        if node.kind == "memory":
            citation = MemoryCitation.model_validate(node.reference)
            entries = groups[citation.memory_ref.artifact_id]
            previous = entries.get(citation.entry_id)
            if previous is not None and previous[0] != citation.entry_version_id:
                raise SourceLifecycleError("one Memory entry cannot bind different body versions")  # noqa: TRY003
            entries[citation.entry_id] = (
                citation.entry_version_id,
                node.available and (previous is None or previous[1]),
            )
    return groups


async def _sync_memories(
    connection: AsyncConnection, storage: SourceLifecycleStorage, nodes: dict[str, StoredLifecycleNode], reason: str
) -> None:
    service = storage.memory(connection)
    for artifact_id, desired in _memory_bindings(nodes).items():
        current = await service.head(artifact_id)
        bodies = {entry.entry_id: entry for entry in await service.entries(current)}
        states = {entry.entry_id: entry.state for entry in current.content.manifest.entries}
        deactivate: list[MemoryEntryVersion] = []
        reactivate: list[MemoryEntryVersion] = []
        for entry_id, (version_id, available) in desired.items():
            body = bodies.get(entry_id)
            if body is None or body.entry_version_id != version_id:
                raise SourceLifecycleError("registered Memory body version is no longer current")  # noqa: TRY003
            if available and states[entry_id] != "active":
                reactivate.append(body)
            elif not available and states[entry_id] == "active":
                deactivate.append(body)
        if deactivate:
            current = await service.forget(current, entries=deactivate, reason=reason)
        if reactivate:
            await service.reactivate(current, entries=reactivate, reason=reason)


__all__ = ["SourceLifecycleError", "SourceLifecycleEvent"]

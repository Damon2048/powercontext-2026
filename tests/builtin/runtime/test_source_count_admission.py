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
from typing import Any

import pytest
from pydantic import ValidationError

from powercontext.builtin.artifacts.topic_memory import TOPIC_MEMORY_SOURCE_WINDOW_BINDING
from powercontext.builtin.persistence.cursors import SourceCursorRepository
from powercontext.builtin.persistence.processing_intents import ArtifactProcessingIntentRepository
from powercontext.builtin.persistence.sources import SourceRepository
from powercontext.builtin.persistence.sqlite import SQLiteConfig, SQLiteProfile
from powercontext.builtin.persistence.supervision import ArtifactProcessingLeaseRepository
from powercontext.builtin.persistence.tables import SHARED_TABLES
from powercontext.builtin.runtime.config import RuntimeConfig
from powercontext.builtin.runtime.processing_discovery import SourceProcessingPendingProvider
from powercontext.builtin.sources import BUILTIN_SOURCE_REGISTRY, SourceCursor
from powercontext.builtin.sources.content import ContentSource
from powercontext.builtin.triggers import SOURCE_WINDOW_TRIGGER_NAME
from powercontext.sources import SourceMaterialization


@pytest.mark.parametrize("field", ["memory_source_count_threshold", "topic_memory_source_count_threshold"])
@pytest.mark.parametrize("value", [False, True, "2", 2.0, 0, -1])
def test_count_configuration_rejects_coercion(field: str, value: Any) -> None:
    with pytest.raises(ValidationError):
        RuntimeConfig.model_validate({field: value})


def test_count_configuration_round_trips_for_worker_and_preserves_disabled_defaults() -> None:
    defaults = RuntimeConfig()
    assert defaults.memory_source_count_threshold is None
    assert defaults.topic_memory_source_count_threshold is None
    configured = RuntimeConfig(memory_source_count_threshold=3, topic_memory_source_count_threshold=7)
    restored = RuntimeConfig.model_validate_json(configured.model_dump_json())
    assert restored.memory_source_count_threshold == 3
    assert restored.topic_memory_source_count_threshold == 7


def test_count_uses_success_cursor_and_replays_do_not_accept_extra_invocations() -> None:
    async def scenario() -> None:
        async with SQLiteProfile.open(SQLiteConfig(), tables=SHARED_TABLES) as profile:
            sources = SourceRepository(BUILTIN_SOURCE_REGISTRY)
            intents = ArtifactProcessingIntentRepository()
            cursors = SourceCursorRepository()
            binding = SOURCE_WINDOW_TRIGGER_NAME
            async with profile.database.transaction() as connection:
                lease = await ArtifactProcessingLeaseRepository().start_single_process_term(connection, "test-holder")
                for index in range(3):
                    source = ContentSource(
                        name=f"source-{index}", content=f"raw {index}", materialization=SourceMaterialization.CAPTURED
                    )
                    await sources.add(connection, "scope", source)
                    await sources.add(connection, "scope", source)
            fence = lease.fence("single-process")
            provider = SourceProcessingPendingProvider(profile.database, binding, "memory", source_count_threshold=3)
            await provider.reconcile(None, 100, fence=fence)
            await provider.reconcile(None, 100, fence=fence)
            async with profile.database.transaction() as connection:
                intent = await intents.load(connection, "scope", binding)
                assert intent is not None
                assert intent.requested_generation == 1 and intent.handled_generation == 0
                assert intent.dirty_generation == 3
                # A successful single window advances the cursor, without
                # claiming that the other two Source identities were consumed.
                await cursors.save(connection, "scope", binding, SourceCursor(sequence=1), expected_generation=None)
                await intents.acknowledge(connection, "scope", binding, 1)
            await provider.reconcile(None, 100, fence=fence)
            async with profile.database.transaction() as connection:
                intent = await intents.load(connection, "scope", binding)
                assert intent is not None
                assert intent.requested_generation == intent.handled_generation == 1
                await sources.add(
                    connection,
                    "scope",
                    ContentSource(
                        name="extra", content="fourth raw event", materialization=SourceMaterialization.CAPTURED
                    ),
                )
            await provider.reconcile(None, 100, fence=fence)
            async with profile.database.transaction() as connection:
                intent = await intents.load(connection, "scope", binding)
                assert intent is not None
                assert intent.requested_generation == 2 and intent.handled_generation == 1
            # Changing admission policy cannot revoke an already accepted retry.
            disabled = SourceProcessingPendingProvider(profile.database, binding, "memory")
            await disabled.reconcile(None, 100, fence=fence)
            async with profile.database.transaction() as connection:
                intent = await intents.load(connection, "scope", binding)
                assert intent is not None and intent.requested_generation == 2

    asyncio.run(scenario())


def test_bounded_pages_and_family_cursors_admit_independently() -> None:
    async def scenario() -> None:
        async with SQLiteProfile.open(SQLiteConfig(), tables=SHARED_TABLES) as profile:
            sources = SourceRepository(BUILTIN_SOURCE_REGISTRY)
            intents = ArtifactProcessingIntentRepository()
            bindings = (SOURCE_WINDOW_TRIGGER_NAME, TOPIC_MEMORY_SOURCE_WINDOW_BINDING)
            async with profile.database.transaction() as connection:
                lease = await ArtifactProcessingLeaseRepository().start_single_process_term(connection, "page-holder")
                for scope in ("a", "b", "c"):
                    for index in range(3):
                        await sources.add(
                            connection,
                            scope,
                            ContentSource(
                                name=f"source-{index}", content="raw", materialization=SourceMaterialization.CAPTURED
                            ),
                        )
                await SourceCursorRepository().save(
                    connection, "a", bindings[0], SourceCursor(sequence=2), expected_generation=None
                )
            fence = lease.fence("single-process")
            memory = SourceProcessingPendingProvider(profile.database, bindings[0], "memory", source_count_threshold=2)
            topic = SourceProcessingPendingProvider(
                profile.database, bindings[1], "topic-memory", source_count_threshold=3
            )
            assert await memory.reconcile(None, 2, fence=fence) == "b"
            assert await topic.reconcile(None, 2, fence=fence) == "b"
            async with profile.database.transaction() as connection:
                for scope, expected in (("a", (0, 1)), ("b", (1, 1)), ("c", (0, 0))):
                    for binding, count in zip(bindings, expected, strict=True):
                        intent = await intents.load(connection, scope, binding)
                        assert intent is not None and intent.requested_generation == count
            assert await memory.reconcile("b", 2, fence=fence) is None
            assert await topic.reconcile("b", 2, fence=fence) is None
            async with profile.database.transaction() as connection:
                for binding in bindings:
                    intent = await intents.load(connection, "c", binding)
                    assert intent is not None and intent.requested_generation == 1

    asyncio.run(scenario())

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
import gzip
import json
from pathlib import Path

import pytest

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    CaptureSource,
    PrepareContextRequest,
    RememberMemoryRequest,
    open_builtin_runtime,
)
from powercontext.builtin.runtime.context_pack import (
    ContextPack,
    ContextPackDelta,
    apply_context_pack_delta,
)
from powercontext.builtin.scope import ScopeDraft
from powercontext.builtin.sources import ContentSource


class _MeetingPipeline:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        return tuple(
            MemoryEntryInput(kind="meeting-turn", text=source.content, sources=(source,))
            for source in request.sources
            if isinstance(source, ContentSource)
        )


def test_runtime_incremental_transport_keeps_empty_results_and_authorization(tmp_path: Path) -> None:
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'empty.db'}"))

    async def scenario() -> None:
        async with open_builtin_runtime(config) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(
                    title="Empty transport", summary="Normal prepare compatibility", idempotency_key="empty-pack"
                )
            )
            context = runtime.context.for_scope(scope.scope_id)
            request = PrepareContextRequest(query="project")
            assert (await context.prepare(request)).content is None
            first = await context.prepare_incremental(request)
            assert isinstance(first, ContextPack) and first.items == ()
            receiver = ContextPack.from_bytes(first.to_bytes())
            await runtime.memory.for_scope(scope.scope_id).remember(
                RememberMemoryRequest(entries=(MemoryEntryInput(kind="fact", text="Project transport evidence."),))
            )
            full = await context.prepare(request)
            assert full.content
            delta = await context.prepare_incremental(request, base_pack=ContextPack.from_bytes(receiver.to_bytes()))
            assert isinstance(delta, ContextPackDelta)
            receiver = apply_context_pack_delta(receiver, ContextPackDelta.from_bytes(delta.to_bytes()))
            assert b"".join(receiver.items) == full.content.encode()
            empty_request = PrepareContextRequest(query="unknownnoncewithnomatchingfacts")
            assert (await context.prepare(empty_request)).content is None
            empty_delta = await context.prepare_incremental(empty_request, base_pack=receiver)
            assert isinstance(empty_delta, ContextPackDelta)
            assert (
                b"".join(apply_context_pack_delta(receiver, ContextPackDelta.from_bytes(empty_delta.to_bytes())).items)
                == b""
            )

            async def deny(scopes: tuple[str, ...]) -> None:
                assert scopes == (scope.scope_id,)
                raise PermissionError("scope denied")  # noqa: TRY003

            with pytest.raises(PermissionError):
                await context.prepare_incremental(request, authorize_scopes=deny)

    asyncio.run(scenario())


def test_forty_round_qmsum_sequence_counts_all_wire_bytes_and_reports_comparisons(tmp_path: Path) -> None:
    """A reproducible local cost sequence; this is not the hidden scoring workload.

    Begin with eight original turns, append one at rounds 10/20/30 (zero
    based), and change the query at rounds 20/30. Every response is checked
    against ordinary prepare before counting its actual encoded wire bytes.
    """

    fixture = json.loads((Path(__file__).parents[1] / "fixtures/context_pack_qmsum.json").read_text(encoding="utf-8"))
    turns = fixture["turns"]
    assert len(turns) == 11
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{tmp_path / 'forty-rounds.db'}"))

    async def scenario() -> None:
        async with open_builtin_runtime(config, candidate_pipeline=_MeetingPipeline()) as runtime:
            assert runtime.scopes is not None
            scope = await runtime.scopes.create(
                ScopeDraft(title="QMSum ES2004a", summary="Forty-round transport costs", idempotency_key="pack-cost")
            )
            sources = runtime.sources.for_scope(scope.scope_id)
            memory = runtime.memory.for_scope(scope.scope_id)
            context = runtime.context.for_scope(scope.scope_id)
            for turn in turns[:8]:
                await sources.capture(
                    CaptureSource(source_id=f"turn-{turn['turn_index']}", content=turn["text"], metadata={})
                )
            for _ in range(9):
                if not (await memory.flush()).processed:
                    break

            receiver: ContextPack | None = None
            raw_full_bytes = incremental_bytes = full_pack_bytes = gzip_bytes = 0
            contents: set[bytes] = set()
            for round_number in range(40):
                if round_number in {10, 20, 30}:
                    turn = turns[7 + round_number // 10]
                    await sources.capture(
                        CaptureSource(source_id=f"turn-{turn['turn_index']}", content=turn["text"], metadata={})
                    )
                    for _ in range(2):
                        if not (await memory.flush()).processed:
                            break
                query = "remote" if round_number < 20 else "design" if round_number < 30 else "control"
                request = PrepareContextRequest(query=query, max_bytes=16000)
                ordinary = await context.prepare(request)
                assert ordinary.content
                raw = ordinary.content.encode("utf-8")
                raw_full_bytes += len(raw)
                full_pack_bytes += len(ContextPack.from_content(raw).to_bytes())
                gzip_bytes += len(gzip.compress(raw, compresslevel=9, mtime=0))
                contents.add(raw)

                # Sender and receiver use separately decoded objects. The
                # only shared state between rounds is the received wire data.
                sender_base = None if receiver is None else ContextPack.from_bytes(receiver.to_bytes())
                response = await context.prepare_incremental(request, base_pack=sender_base)
                wire = response.to_bytes()
                incremental_bytes += len(wire)
                if receiver is None:
                    assert isinstance(response, ContextPack)
                    receiver = ContextPack.from_bytes(wire)
                else:
                    assert isinstance(response, ContextPackDelta)
                    receiver = apply_context_pack_delta(
                        ContextPack.from_bytes(receiver.to_bytes()), ContextPackDelta.from_bytes(wire)
                    )
                assert b"".join(receiver.items) == raw

            net_saving = 1 - incremental_bytes / raw_full_bytes
            assert len(contents) >= 4
            assert net_saving >= 0.45
            print(
                "CONTEXT_PACK_COST "
                + json.dumps(
                    {
                        "rounds": 40,
                        "distinct_contexts": len(contents),
                        "raw_full_bytes": raw_full_bytes,
                        "incremental_bytes": incremental_bytes,
                        "full_v1_pack_bytes": full_pack_bytes,
                        "gzip_bytes": gzip_bytes,
                        "net_saving": net_saving,
                        "saving_vs_full_v1_pack": 1 - incremental_bytes / full_pack_bytes,
                        "saving_vs_gzip": 1 - incremental_bytes / gzip_bytes,
                    },
                    sort_keys=True,
                )
            )

    asyncio.run(scenario())

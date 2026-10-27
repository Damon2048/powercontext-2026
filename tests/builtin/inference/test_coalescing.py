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
import gc
from collections.abc import Coroutine
from typing import Any

import pytest

from powercontext.builtin.artifacts.memory import EmbeddingProfile
from powercontext.builtin.inference import EmbeddingResult, InferenceUsage, embed_query
from powercontext.builtin.inference.coalescing import CoalescingEmbeddingModel


class MeteredEmbedding:
    profile = EmbeddingProfile(profile_id="coalescing-tests", model="offline", dimension=1)

    def __init__(self) -> None:
        self.calls: list[tuple[str, ...]] = []
        self.usage = InferenceUsage(requests=3, input_tokens=7, output_tokens=2)

    async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
        self.calls.append(texts)
        return EmbeddingResult(vectors=tuple((float(len(text)),) for text in texts), usage=self.usage)


class GatedEmbedding(MeteredEmbedding):
    def __init__(self) -> None:
        super().__init__()
        self.started: asyncio.Queue[tuple[str, ...]] = asyncio.Queue()
        self.release = asyncio.Event()
        self.fail = False

    async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
        self.started.put_nowait(texts)
        await self.release.wait()
        if self.fail:
            raise RuntimeError("provider failed")  # noqa: TRY003
        return await super().embed(texts)


def run(scenario: Coroutine[Any, Any, None]) -> None:
    async def bounded() -> None:
        await asyncio.wait_for(scenario, timeout=10)

    asyncio.run(bounded())


@pytest.mark.parametrize("cache_size", [0, 1])
def test_late_waiters_share_executing_work_and_cache_disabled_requests_repeat(cache_size: int) -> None:
    async def scenario() -> None:
        base = GatedEmbedding()
        model = CoalescingEmbeddingModel(base, coalesce_ms=0, cache_size=cache_size)
        assert model.profile is base.profile
        first = asyncio.create_task(model.embed(("shared", "shared")))
        assert await base.started.get() == ("shared",)
        late = asyncio.create_task(model.embed(("shared",)))
        await asyncio.sleep(0)
        base.release.set()
        first_result, late_result = await asyncio.gather(first, late)
        assert first_result.vectors == ((6.0,), (6.0,))
        assert late_result.vectors == ((6.0,),)
        assert first_result.usage == late_result.usage == base.usage
        assert base.calls == [("shared",)]
        again = await model.embed(("shared",))
        assert again.usage.requests == (0 if cache_size else 3)
        assert len(base.calls) == (1 if cache_size else 2)

    run(scenario())


def test_usage_counts_distinct_batches_not_texts_or_reused_provider_usage_objects() -> None:
    async def scenario() -> None:
        base = MeteredEmbedding()
        model = CoalescingEmbeddingModel(base, max_batch_size=2, coalesce_ms=0)
        whole, overlap = await asyncio.gather(
            model.embed(("a", "bb", "ccc", "dddd", "a")),
            model.embed(("dddd", "bb", "dddd")),
        )
        assert base.calls == [("a", "bb"), ("ccc", "dddd")]
        assert whole.vectors == ((1.0,), (2.0,), (3.0,), (4.0,), (1.0,))
        assert overlap.vectors == ((4.0,), (2.0,), (4.0,))
        assert whole.usage == overlap.usage == InferenceUsage(requests=6, input_tokens=14, output_tokens=4)
        mixed = await model.embed(("bb", "eeeee", "a", "eeeee"))
        assert mixed.vectors == ((2.0,), (5.0,), (1.0,), (5.0,))
        assert mixed.usage == base.usage
        assert base.calls[-1] == ("eeeee",)
        cached = await model.embed(("a", "eeeee"))
        assert cached.usage.requests == 0

    run(scenario())


def test_unknown_token_counts_remain_unknown_when_aggregating_batches() -> None:
    class PartialUsage(MeteredEmbedding):
        async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
            result = await super().embed(texts)
            if texts == ("unknown",):
                result.usage = InferenceUsage(requests=2, input_tokens=None, output_tokens=None)
            return result

    async def scenario() -> None:
        result = await CoalescingEmbeddingModel(PartialUsage(), max_batch_size=1, coalesce_ms=0).embed((
            "known",
            "unknown",
        ))
        assert result.usage == InferenceUsage(requests=5)

    run(scenario())


@pytest.mark.parametrize("cancel_before_dispatch", [False, True])
def test_cancelling_caller_keeps_all_shared_batches_and_usage_intact(cancel_before_dispatch: bool) -> None:
    async def scenario() -> None:
        base = GatedEmbedding()
        model = CoalescingEmbeddingModel(base, max_batch_size=1, coalesce_ms=0)
        cancelled = asyncio.create_task(model.embed(("one", "twice", "one")))
        survivor = asyncio.create_task(model.embed(("twice", "one")))
        if cancel_before_dispatch:
            await asyncio.sleep(0)
        else:
            assert await base.started.get() == ("one",)
            assert await base.started.get() == ("twice",)
        cancelled.cancel()
        with pytest.raises(asyncio.CancelledError):
            await cancelled
        base.release.set()
        result = await survivor
        assert result.vectors == ((5.0,), (3.0,))
        assert result.usage == InferenceUsage(requests=6, input_tokens=14, output_tokens=4)
        assert base.calls == [("one",), ("twice",)]

    run(scenario())


def test_failure_of_one_batch_does_not_cancel_other_batches_or_their_waiters() -> None:
    class FlakyEmbedding(GatedEmbedding):
        async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
            if texts == ("bad",) and not self.fail:
                self.fail = True
                raise RuntimeError("temporary")
            return await MeteredEmbedding.embed(self, texts)

    async def scenario() -> None:
        base = FlakyEmbedding()
        model = CoalescingEmbeddingModel(base, max_batch_size=1, coalesce_ms=0)
        failed, survived = await asyncio.gather(
            model.embed(("bad", "good")), model.embed(("good", "good")), return_exceptions=True
        )
        assert isinstance(failed, RuntimeError)
        assert isinstance(survived, EmbeddingResult)
        assert survived.vectors == ((4.0,), (4.0,))
        assert survived.usage == base.usage
        retry = await model.embed(("good", "bad"))
        assert retry.vectors == ((4.0,), (3.0,))
        assert retry.usage == base.usage
        assert base.calls == [("good",), ("bad",)]

    run(scenario())


@pytest.mark.parametrize("invalid_count", [0, 1, 3])
def test_vector_count_failure_is_atomic_and_shared_waiters_can_retry(invalid_count: int) -> None:
    class WrongCount(MeteredEmbedding):
        async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
            result = await super().embed(texts)
            if len(self.calls) == 1:
                result.vectors = ((9.0,),) * invalid_count
            return result

    async def scenario() -> None:
        base = WrongCount()
        model = CoalescingEmbeddingModel(base, coalesce_ms=0)
        outcomes = await asyncio.gather(model.embed(("one", "two")), model.embed(("two",)), return_exceptions=True)
        assert all(isinstance(outcome, ValueError) for outcome in outcomes)
        assert (await model.embed(("two", "one"))).vectors == ((3.0,), (3.0,))
        assert base.calls == [("one", "two"), ("two", "one")]

    run(scenario())


def test_abandoned_failure_is_observed_and_does_not_poison_retry() -> None:
    async def scenario() -> None:
        loop = asyncio.get_running_loop()
        unhandled: list[dict[str, Any]] = []
        previous_handler = loop.get_exception_handler()
        loop.set_exception_handler(lambda _loop, context: unhandled.append(context))
        try:
            base = GatedEmbedding()
            base.fail = True
            model = CoalescingEmbeddingModel(base, coalesce_ms=0)
            abandoned = asyncio.create_task(model.embed(("orphan",)))
            await base.started.get()
            abandoned.cancel()
            with pytest.raises(asyncio.CancelledError):
                await abandoned
            base.release.set()
            await asyncio.sleep(0)
            await asyncio.sleep(0)
            gc.collect()
            assert not unhandled
            base.fail = False
            assert (await model.embed(("orphan",))).vectors == ((6.0,),)
            assert base.calls == [("orphan",)]
        finally:
            loop.set_exception_handler(previous_handler)

    run(scenario())


def test_provider_cancellation_is_local_to_its_batch() -> None:
    class CancelledProvider(MeteredEmbedding):
        async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
            if texts == ("cancel",):
                raise asyncio.CancelledError
            return await super().embed(texts)

    async def scenario() -> None:
        model = CoalescingEmbeddingModel(CancelledProvider(), max_batch_size=1, coalesce_ms=0)
        results = await asyncio.gather(model.embed(("cancel",)), model.embed(("good",)), return_exceptions=True)
        assert isinstance(results[0], asyncio.CancelledError)
        assert isinstance(results[1], EmbeddingResult)
        assert results[1].vectors == ((4.0,),)

    run(scenario())


def test_query_embeddings_keep_provider_semantics_and_symmetric_cache_reuse() -> None:
    class AsymmetricEmbedding(MeteredEmbedding):
        def __init__(self) -> None:
            super().__init__()
            self.queries: list[tuple[str, ...]] = []

        async def embed_query(self, texts: tuple[str, ...], /) -> EmbeddingResult:
            self.queries.append(texts)
            return EmbeddingResult(vectors=tuple((-float(len(text)),) for text in texts), usage=self.usage)

    async def scenario() -> None:
        base = AsymmetricEmbedding()
        model = CoalescingEmbeddingModel(base, coalesce_ms=0)
        documents, queries = await asyncio.gather(model.embed(("same",)), embed_query(model, ("same", "same")))
        assert documents.vectors == ((4.0,),)
        assert queries.vectors == ((-4.0,), (-4.0,))
        assert base.calls == base.queries == [("same",)]
        assert (await embed_query(model, ("same",))).usage.requests == 0
        assert (await model.embed(("same",))).usage.requests == 0
        symmetric = MeteredEmbedding()
        shared = CoalescingEmbeddingModel(symmetric, coalesce_ms=0)
        await shared.embed(("same",))
        assert (await embed_query(shared, ("same",))).usage.requests == 0
        assert symmetric.calls == [("same",)]

    run(scenario())


@pytest.mark.parametrize("batch_size", [0, -1, True, 1.5])
def test_invalid_batch_size(batch_size: Any) -> None:
    with pytest.raises(ValueError):
        CoalescingEmbeddingModel(MeteredEmbedding(), max_batch_size=batch_size)


@pytest.mark.parametrize("cache_size", [-1, True, 1.5])
def test_invalid_cache_size(cache_size: Any) -> None:
    with pytest.raises(ValueError):
        CoalescingEmbeddingModel(MeteredEmbedding(), cache_size=cache_size)


@pytest.mark.parametrize("delay", [-1, True, "5", float("nan"), float("inf"), 10**400])
def test_invalid_coalescing_window(delay: Any) -> None:
    with pytest.raises(ValueError):
        CoalescingEmbeddingModel(MeteredEmbedding(), coalesce_ms=delay)

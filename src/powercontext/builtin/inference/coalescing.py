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

"""Coalesce embedding work across callers on one event loop."""

from __future__ import annotations

import asyncio
import math
from collections import OrderedDict
from dataclasses import dataclass

from powercontext.builtin.inference.models import EmbeddingResult, EmbeddingVector, InferenceUsage
from powercontext.builtin.inference.protocols import EmbeddingModel, QueryEmbeddingModel, embed_query


@dataclass(eq=False, frozen=True, slots=True)
class _BatchUsage:
    # Identity distinguishes requests even when a provider reuses its usage object.
    usage: InferenceUsage


@dataclass(frozen=True, slots=True)
class _TextResult:
    vector: EmbeddingVector
    batch: _BatchUsage


def _observe_exception(future: asyncio.Future[_TextResult]) -> None:
    # All callers may have been cancelled before a shared request fails.
    if not future.cancelled():
        future.exception()


class CoalescingEmbeddingModel:
    """Share pending texts and cache successful vectors with bounded LRU storage.

    Each caller reports the full provider usage of each batch it awaited once.
    Cancelling a caller leaves shared work running, including successful cache
    population. Query-specific embeddings use a separate namespace when the
    underlying model supports them; symmetric models share the document cache.
    """

    def __init__(
        self,
        model: EmbeddingModel,
        *,
        max_batch_size: int = 64,
        coalesce_ms: float = 5.0,
        cache_size: int = 1024,
    ) -> None:
        if type(max_batch_size) is not int or max_batch_size <= 0:
            raise ValueError("max_batch_size must be a positive integer")  # noqa: TRY003
        if type(cache_size) is not int or cache_size < 0:
            raise ValueError("cache_size must be a nonnegative integer")  # noqa: TRY003
        if isinstance(coalesce_ms, bool) or not isinstance(coalesce_ms, (int, float)):
            raise ValueError("coalesce_ms must be finite and nonnegative")  # noqa: TRY003, TRY004
        try:
            delay = float(coalesce_ms) / 1000
        except OverflowError as error:
            raise ValueError("coalesce_ms must be finite and nonnegative") from error  # noqa: TRY003
        if not math.isfinite(delay) or delay < 0:
            raise ValueError("coalesce_ms must be finite and nonnegative")  # noqa: TRY003
        self.profile = model.profile
        self._model = model
        self._max_batch_size = max_batch_size
        self._delay = delay
        self._cache_size = cache_size
        self._cache: OrderedDict[tuple[bool, str], EmbeddingVector] = OrderedDict()
        self._inflight: dict[tuple[bool, str], asyncio.Future[_TextResult]] = {}
        self._pending: dict[bool, dict[str, asyncio.Future[_TextResult]]] = {False: {}, True: {}}
        self._scheduled: asyncio.TimerHandle | None = None
        self._tasks: set[asyncio.Task[None]] = set()

    async def embed(self, texts: tuple[str, ...], /) -> EmbeddingResult:
        """Return vectors in input order, sharing duplicates and pending work."""
        return await self._embed(texts, query=False)

    async def embed_query(self, texts: tuple[str, ...], /) -> EmbeddingResult:
        """Preserve query/document distinctions of asymmetric providers."""
        return await self._embed(texts, query=isinstance(self._model, QueryEmbeddingModel))

    async def _embed(self, texts: tuple[str, ...], *, query: bool) -> EmbeddingResult:
        if any(not isinstance(text, str) for text in texts):
            raise ValueError("embedding inputs must be strings")  # noqa: TRY003
        loop = asyncio.get_running_loop()
        vectors: dict[str, EmbeddingVector] = {}
        waiting: dict[str, asyncio.Future[_TextResult]] = {}
        # Register the entire call before yielding so duplicates always share work.
        for text in texts:
            key = (query, text)
            if key in self._cache:
                vectors[text] = self._cache[key]
                self._cache.move_to_end(key)
            elif key in self._inflight:
                waiting[text] = self._inflight[key]
            else:
                future: asyncio.Future[_TextResult] = loop.create_future()
                future.add_done_callback(_observe_exception)
                self._inflight[key] = future
                self._pending[query][text] = future
                waiting[text] = future
        if any(self._pending.values()) and self._scheduled is None:
            # Even a zero window dispatches on the next loop turn.
            self._scheduled = loop.call_later(self._delay, self._dispatch)
        results = await asyncio.gather(*(asyncio.shield(future) for future in waiting.values()))
        batches: set[_BatchUsage] = set()
        for text, result in zip(waiting, results, strict=True):
            vectors[text] = result.vector
            batches.add(result.batch)
        usages = [batch.usage for batch in batches]
        return EmbeddingResult(
            vectors=tuple(vectors[text] for text in texts),
            usage=InferenceUsage(
                requests=sum(usage.requests for usage in usages),
                input_tokens=(
                    None
                    if any(usage.input_tokens is None for usage in usages)
                    else sum(usage.input_tokens or 0 for usage in usages)
                ),
                output_tokens=(
                    None
                    if any(usage.output_tokens is None for usage in usages)
                    else sum(usage.output_tokens or 0 for usage in usages)
                ),
            ),
        )

    def _dispatch(self) -> None:
        self._scheduled = None
        for query, pending in self._pending.items():
            items = tuple(pending.items())
            pending.clear()
            for start in range(0, len(items), self._max_batch_size):
                batch = items[start : start + self._max_batch_size]
                task = asyncio.create_task(self._run_batch(query, batch))
                self._tasks.add(task)
                task.add_done_callback(self._tasks.discard)

    async def _run_batch(self, query: bool, items: tuple[tuple[str, asyncio.Future[_TextResult]], ...]) -> None:
        texts = tuple(text for text, _future in items)
        try:
            result = await embed_query(self._model, texts) if query else await self._model.embed(texts)
            if len(result.vectors) != len(texts):
                raise ValueError("embedding vector count does not match batch text count")  # noqa: TRY003, TRY301
            batch = _BatchUsage(result.usage.model_copy())
            for (text, future), vector in zip(items, result.vectors, strict=True):
                if self._cache_size:
                    self._cache[(query, text)] = vector
                    self._cache.move_to_end((query, text))
                    if len(self._cache) > self._cache_size:
                        self._cache.popitem(last=False)
                future.set_result(_TextResult(vector, batch))
        except asyncio.CancelledError:
            for _text, future in items:
                future.cancel()
            raise
        except Exception as error:
            for _text, future in items:
                future.set_exception(error)
        finally:
            for text, _future in items:
                del self._inflight[(query, text)]


__all__ = ["CoalescingEmbeddingModel"]

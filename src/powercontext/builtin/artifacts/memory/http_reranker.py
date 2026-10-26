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

"""HTTP scoring of Memory candidates with stable selection across batches."""

from __future__ import annotations

import math

import httpx

from powercontext.builtin.artifacts.memory.models import MemoryHit
from powercontext.builtin.artifacts.memory.reranking import MemoryRerankDecision
from powercontext.builtin.inference import InferenceUsage


class HTTPMemoryReranker:
    """Score every candidate using a caller-owned client, then select globally.

    The client retains ownership of authentication, timeout and transport
    configuration. Redirects are rejected so a batch cannot silently trigger
    additional requests or send evidence to a different scoring endpoint.
    """

    def __init__(
        self,
        endpoint: str,
        *,
        client: httpx.AsyncClient,
        batch_size: int = 32,
        policy_id: str = "http-cross-encoder-v1",
    ) -> None:
        if type(batch_size) is not int or batch_size < 1:
            raise ValueError("rerank batch_size must be a positive integer")  # noqa: TRY003
        self.policy_id = policy_id
        self._endpoint = endpoint
        self._client = client
        self._batch_size = batch_size

    async def rerank(
        self,
        query: str,
        candidates: tuple[MemoryHit, ...],
        limit: int,
        /,
    ) -> MemoryRerankDecision:
        """Return original ranks ordered by score descending, then rank ascending."""

        if not candidates:
            raise ValueError("rerank requires at least one candidate")  # noqa: TRY003
        if type(limit) is not int or not 1 <= limit <= len(candidates):
            raise ValueError("rerank limit must be an integer between one and the candidate count")  # noqa: TRY003

        scores: dict[int, int | float] = {}
        requests = 0
        for offset in range(0, len(candidates), self._batch_size):
            batch = candidates[offset : offset + self._batch_size]
            response = await self._client.post(
                self._endpoint,
                json={
                    "query": query,
                    "candidates": [
                        {"rank": rank, "text": candidate.text} for rank, candidate in enumerate(batch, start=offset + 1)
                    ],
                },
                follow_redirects=False,
            )
            requests += 1
            response.raise_for_status()
            scores.update(_batch_scores(response, set(range(offset + 1, offset + len(batch) + 1))))

        ordered = sorted(scores, key=lambda rank: (-scores[rank], rank))
        return MemoryRerankDecision(
            selected_ranks=tuple(ordered[:limit]),
            usage=InferenceUsage(requests=requests),
        )


def _batch_scores(response: httpx.Response, expected_ranks: set[int]) -> dict[int, int | float]:
    payload = response.json(object_pairs_hook=_unique_json_object)
    if not isinstance(payload, dict) or set(payload) != {"scores"} or not isinstance(payload["scores"], list):
        raise ValueError("rerank response must contain exactly one scores array")  # noqa: TRY003

    scores: dict[int, int | float] = {}
    for record in payload["scores"]:
        if not isinstance(record, dict) or set(record) != {"rank", "score"}:
            raise ValueError("rerank score records must contain exactly rank and score")  # noqa: TRY003
        rank = record["rank"]
        score = record["score"]
        if type(rank) is not int or rank not in expected_ranks or rank in scores:
            raise ValueError("rerank response ranks must cover the current batch exactly once")  # noqa: TRY003
        if type(score) not in (int, float) or (isinstance(score, float) and not math.isfinite(score)):
            raise ValueError("rerank scores must be finite numbers")  # noqa: TRY003
        # Keep integer scores exact rather than rounding them through a float.
        scores[rank] = score

    if set(scores) != expected_ranks:
        raise ValueError("rerank response must score every candidate in the current batch")  # noqa: TRY003
    return scores


def _unique_json_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("rerank JSON objects must not contain duplicate fields")  # noqa: TRY003
        result[key] = value
    return result


__all__ = ["HTTPMemoryReranker"]

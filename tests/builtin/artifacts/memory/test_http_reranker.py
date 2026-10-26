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
import json
import math
from typing import Any

import httpx
import pytest

from powercontext.artifacts import ArtifactRef
from powercontext.builtin.artifacts.memory import MemoryHit
from powercontext.builtin.artifacts.memory.http_reranker import HTTPMemoryReranker

ENDPOINT = "https://reranker.invalid/score"


def _candidates(count: int) -> tuple[MemoryHit, ...]:
    return tuple(
        MemoryHit(
            memory_ref=ArtifactRef(family="memory", artifact_id=f"memory-{rank % 2}", revision=3),
            entry_id=f"entry-{rank}",
            entry_version_id=f"version-{rank}",
            text=f'原始候选 {rank}: "quoted"\ntext',
            score=1.0 / rank,
            matched_by=("fts",),
        )
        for rank in range(1, count + 1)
    )


@pytest.mark.parametrize("count,batch_size,limit", [(1, 32, 1), (4, 2, 2), (8, 3, 8), (173, 7, 10), (173, 32, 10)])
def test_every_global_rank_is_scored_once_before_stable_global_selection(
    count: int, batch_size: int, limit: int
) -> None:
    candidates = _candidates(count)
    original = tuple(candidate.model_dump() for candidate in candidates)
    received: list[list[int]] = []
    scores = {rank: (rank * 37) % 17 - 8 for rank in range(1, count + 1)}

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.method == "POST"
        assert str(request.url) == ENDPOINT
        assert request.headers["X-Scoring-Client"] == "caller-owned"
        body = json.loads(request.content)
        assert set(body) == {"query", "candidates"}
        assert body["query"] == "保留原始 query\n和空格 "
        assert 1 <= len(body["candidates"]) <= batch_size
        batch = []
        for candidate in body["candidates"]:
            assert set(candidate) == {"rank", "text"}
            rank = candidate["rank"]
            assert type(rank) is int
            assert candidate["text"] == candidates[rank - 1].text
            batch.append(rank)
        received.append(batch)
        return httpx.Response(200, json={"scores": [{"rank": rank, "score": scores[rank]} for rank in reversed(batch)]})

    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler), headers={"X-Scoring-Client": "caller-owned"}
        ) as client:
            reranker = HTTPMemoryReranker(ENDPOINT, client=client, batch_size=batch_size)
            decision = await reranker.rerank("保留原始 query\n和空格 ", candidates, limit)
            assert not client.is_closed
            assert reranker.policy_id == "http-cross-encoder-v1"
        expected = tuple(sorted(scores, key=lambda rank: (-scores[rank], rank))[:limit])
        assert decision.selected_ranks == expected
        assert decision.discarded_rank_count == 0
        assert decision.used_fallback is False
        assert decision.usage.requests == len(received) == math.ceil(count / batch_size)
        assert sorted(rank for batch in received for rank in batch) == list(range(1, count + 1))
        assert tuple(candidate.model_dump() for candidate in candidates) == original

    asyncio.run(scenario())


def test_later_batch_winner_and_cross_batch_tie_use_original_ranks() -> None:
    scores = {1: 0.1, 2: 0.9, 3: 0.95, 4: 0.9}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={"scores": [{"rank": item["rank"], "score": scores[item["rank"]]} for item in body["candidates"]]},
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reranker = HTTPMemoryReranker(ENDPOINT, client=client, batch_size=2)
            assert (await reranker.rerank("query", _candidates(4), 2)).selected_ranks == (3, 2)

    asyncio.run(scenario())


def test_finite_integer_scores_remain_exact_beyond_float_precision_and_range() -> None:
    scores = {1: 2**53, 2: 2**53 + 1, 3: -(10**400), 4: 10**400, 5: 1.25}

    def handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content)
        return httpx.Response(
            200,
            json={"scores": [{"rank": item["rank"], "score": scores[item["rank"]]} for item in body["candidates"]]},
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reranker = HTTPMemoryReranker(ENDPOINT, client=client, batch_size=2)
            decision = await reranker.rerank("q", _candidates(5), 5)
            assert decision.selected_ranks == (4, 2, 1, 5, 3)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "payload",
    [
        None,
        [],
        {},
        {"scores": None},
        {"scores": {}},
        {"scores": []},
        {"scores": [None]},
        {"scores": [[1, 0.5]]},
        {"scores": [{"rank": 1}]},
        {"scores": [{"score": 0.5}]},
        {"scores": [{"rank": 1, "score": 0.5}], "extra": None},
        {"scores": [{"rank": 1, "score": 0.5, "extra": None}]},
        {"scores": [{"rank": 1, "score": 0.5}, {"rank": 1, "score": 0.6}]},
        *({"scores": [{"rank": rank, "score": 0.5}]} for rank in (0, -1, 2, 1.0, "1", True, None)),
        *(
            {"scores": [{"rank": 1, "score": score}]}
            for score in ("0.5", True, False, None, [], {}, float("nan"), float("inf"), -float("inf"))
        ),
    ],
)
def test_invalid_response_schema_and_numeric_types_fail_with_value_error(payload: object) -> None:
    async def scenario() -> None:
        transport = httpx.MockTransport(lambda _request: httpx.Response(200, content=json.dumps(payload).encode()))
        async with httpx.AsyncClient(transport=transport) as client:
            with pytest.raises(ValueError):
                await HTTPMemoryReranker(ENDPOINT, client=client).rerank("q", _candidates(1), 1)

    asyncio.run(scenario())


@pytest.mark.parametrize(
    "body",
    [
        b"not json",
        b'{"scores":',
        b'{"scores":[{"rank":1,"score":0.5}]}\xff',
        b'{"scores":[],"scores":[{"rank":1,"score":0.5}]}',
        b'{"scores":[{"rank":2,"rank":1,"score":0.5}]}',
        b'{"scores":[{"rank":1,"score":0.5,"score":0.6}]}',
    ],
)
def test_malformed_json_and_duplicate_object_fields_are_rejected(body: bytes) -> None:
    async def scenario() -> None:
        async with httpx.AsyncClient(
            transport=httpx.MockTransport(lambda _request: httpx.Response(200, content=body))
        ) as client:
            with pytest.raises(ValueError):
                await HTTPMemoryReranker(ENDPOINT, client=client).rerank("q", _candidates(1), 1)

    asyncio.run(scenario())


def test_response_cannot_substitute_a_rank_from_another_valid_batch() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        batch = json.loads(request.content)["candidates"]
        foreign_rank = next(rank for rank in range(1, 5) if rank not in {item["rank"] for item in batch})
        return httpx.Response(
            200,
            json={"scores": [{"rank": batch[0]["rank"], "score": 0.8}, {"rank": foreign_rank, "score": 1.0}]},
        )

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(ValueError):
                await HTTPMemoryReranker(ENDPOINT, client=client, batch_size=2).rerank("q", _candidates(4), 1)

    asyncio.run(scenario())


@pytest.mark.parametrize("batch_size", [0, -1, True, False, 1.5, "2", None])
def test_invalid_batch_size_is_a_value_error(batch_size: Any) -> None:
    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda _: httpx.Response(500))) as client:
            with pytest.raises(ValueError):
                HTTPMemoryReranker(ENDPOINT, client=client, batch_size=batch_size)

    asyncio.run(scenario())


@pytest.mark.parametrize("limit", [0, -1, 3, True, False, 1.0, "1", None])
def test_invalid_limit_is_rejected_without_sending_a_request(limit: Any) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(500)

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            reranker = HTTPMemoryReranker(ENDPOINT, client=client)
            with pytest.raises(ValueError):
                await reranker.rerank("q", _candidates(2), limit)
            with pytest.raises(ValueError):
                await reranker.rerank("q", (), 1)
        assert requests == []

    asyncio.run(scenario())


@pytest.mark.parametrize("status", [302, 429, 503])
def test_non_success_status_preserves_httpx_error_even_when_client_follows_redirects(status: int) -> None:
    requests: list[httpx.Request] = []

    def handler(request: httpx.Request) -> httpx.Response:
        requests.append(request)
        return httpx.Response(status, headers={"Location": "https://other.invalid/score"}, content=b"not json")

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler), follow_redirects=True) as client:
            with pytest.raises(httpx.HTTPStatusError) as captured:
                await HTTPMemoryReranker(ENDPOINT, client=client).rerank("q", _candidates(1), 1)
            assert captured.value.response.status_code == status
            assert captured.value.request.url == ENDPOINT
            assert not client.is_closed
        assert len(requests) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("error_class", [httpx.ConnectError, httpx.ReadTimeout, httpx.WriteError])
def test_transport_errors_keep_their_original_type_and_identity(error_class: type[httpx.TransportError]) -> None:
    original = error_class("offline scoring failure")

    def handler(_request: httpx.Request) -> httpx.Response:
        raise original

    async def scenario() -> None:
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with pytest.raises(error_class) as captured:
                await HTTPMemoryReranker(ENDPOINT, client=client).rerank("q", _candidates(1), 1)
            assert captured.value is original
            assert not client.is_closed

    asyncio.run(scenario())

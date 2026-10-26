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

import pytest
from pydantic import JsonValue

from powercontext.sources import (
    TEXT_EVIDENCE_PROJECTION_KEY,
    SourceDefinitionRegistry,
    SourceMaterialization,
    TextEvidence,
    manifest_for_definition,
    project_source_for_transport,
)
from powercontext.sources.pi_session import PI_EVENT_SOURCE_DEFINITION, PiSessionInput, parse_pi_session


def _archive(
    records: list[dict[str, JsonValue]], *, session_id: str = "session", leaf_id: str | None = None
) -> PiSessionInput:
    header = {"type": "session", "version": 3, "id": session_id}
    content = "\n".join(json.dumps(row, ensure_ascii=False) for row in [header, *records]).encode()
    return PiSessionInput(content=content, leaf_id=leaf_id)


def test_raw_path_keeps_all_visible_events_around_control_and_compaction_nodes() -> None:
    records: list[dict[str, JsonValue]] = [
        {"type": "message", "id": "root", "parentId": None, "message": {"role": "user", "content": "  原文\n"}},
        {
            "type": "message",
            "id": "other",
            "parentId": "root",
            "message": {"role": "assistant", "content": "Other branch"},
        },
        {"type": "context_edit", "id": "edit", "parentId": "root", "targetId": "root", "replacement": None},
        {
            "type": "message",
            "id": "calls",
            "parentId": "edit",
            "message": {
                "role": "assistant",
                "content": [
                    {"type": "thinking", "thinking": "not projected"},
                    {"type": "text", "text": "before"},
                    {
                        "type": "toolCall",
                        "name": "read",
                        "id": "工具/1",
                        "arguments": {"z": 0, "a": {"y": "中文", "x": False}},
                    },
                    {"type": "image", "data": "not projected"},
                    {"type": "toolCall", "name": "stat", "id": "call-2", "arguments": {}},
                    {"type": "text", "text": "after\n"},
                ],
            },
            "timestamp": "2026-01-01T00:00:00Z",
            "details": {"unknown": [1, None, True]},
        },
        {
            "type": "message",
            "id": "result",
            "parentId": "calls",
            "message": {
                "role": "toolResult",
                "toolName": "read",
                "toolCallId": "工具/1",
                "content": [
                    {"type": "text", "text": "first"},
                    {"type": "text", "text": "second"},
                ],
                "isError": True,
            },
        },
        {
            "type": "message",
            "id": "bash",
            "parentId": "result",
            "message": {"role": "bashExecution", "command": "printf inert", "output": "  output\n", "content": []},
        },
        {
            "type": "compaction",
            "id": "compact",
            "parentId": "bash",
            "summary": "Summary",
            "firstKeptEntryId": "compact",
        },
        {"type": "branch_summary", "id": "summary", "parentId": "compact", "summary": "Branch summary"},
        {
            "type": "custom_message",
            "id": "custom",
            "parentId": "summary",
            "content": [
                {"type": "image", "data": "ignored"},
                {"type": "text", "text": "Custom"},
                {"type": "text", "text": " evidence "},
            ],
        },
        {"type": "model_change", "id": "last-control", "parentId": "custom", "modelId": "offline"},
    ]
    events = parse_pi_session(_archive(records))
    assert isinstance(events, tuple)
    assert [event.event_id for event in events] == ["root", "calls", "result", "bash", "compact", "summary", "custom"]
    assert [event.content for event in events] == [
        "user:   原文\n",
        'assistant: before\n[tool_call read 工具/1] {"a":{"x":false,"y":"中文"},"z":0}\n[tool_call stat call-2] {}\nafter\n',
        "toolResult: [tool_result read 工具/1] first\nsecond",
        "bashExecution: $ printf inert\n  output\n",
        "compaction: Summary",
        "branch_summary: Branch summary",
        "custom: Custom\n evidence ",
    ]
    assert events[1].parent_id == "edit"
    assert [event.event_id for event in parse_pi_session(_archive(records, leaf_id="other"))] == ["root", "other"]
    assert [event.event_id for event in parse_pi_session(_archive(records, leaf_id="edit"))] == ["root"]

    async def round_trip() -> None:
        registry = SourceDefinitionRegistry((PI_EVENT_SOURCE_DEFINITION,))
        manifest = manifest_for_definition(PI_EVENT_SOURCE_DEFINITION)
        assert (manifest.name, manifest.version) == ("pi-event", "1")
        for event in events:
            assert event.record == next(record for record in records if record["id"] == event.event_id)
            source = await registry.resolve(event)
            assert source.materialization is SourceMaterialization.CAPTURED
            assert await registry.read(source) == event
            observation = project_source_for_transport(registry, source)
            evidence = TextEvidence.model_validate(observation.projection(TEXT_EVIDENCE_PROJECTION_KEY))
            assert evidence == TextEvidence(
                source_type="pi-event",
                source_id=source.name,
                content=event.content,
                metadata={
                    "session_id": "session",
                    "event_id": event.event_id,
                    "parent_id": event.parent_id,
                    "event_type": event.event_type,
                    "role": event.role,
                },
            )

    asyncio.run(round_trip())


def test_empty_and_non_text_events_still_connect_the_selected_path() -> None:
    records: list[dict[str, JsonValue]] = [
        {"type": "message", "id": "a", "parentId": None, "message": {"role": "user", "content": "root"}},
        {
            "type": "message",
            "id": "b",
            "parentId": "a",
            "message": {
                "role": "assistant",
                "content": [{"type": "thinking", "thinking": "hidden"}, {"type": "image", "data": "hidden"}],
            },
        },
        {"type": "message", "id": "c", "parentId": "b", "message": {"role": "system", "content": "not evidence"}},
        {"type": "custom", "id": "d", "parentId": "c", "data": {"text": "not evidence"}},
        {"type": "custom_message", "id": "e", "parentId": "d", "content": []},
        {"type": "message", "id": "f", "parentId": "e", "message": {"role": "assistant", "content": "tail"}},
    ]
    assert [(event.event_id, event.parent_id) for event in parse_pi_session(_archive(records))] == [
        ("a", None),
        ("f", "e"),
    ]
    assert parse_pi_session(_archive([])) == ()
    assert parse_pi_session(_archive([{"type": "model_change", "id": "control", "parentId": None}])) == ()


def test_unicode_line_separators_in_json_strings_are_not_mistaken_for_jsonl_records() -> None:
    body = "正文\u2028and\u2029separators\u0085with\nnewline"
    value = _archive([{"type": "message", "id": "a", "parentId": None, "message": {"role": "user", "content": body}}])
    value = value.model_copy(update={"content": b"\xef\xbb\xbf" + value.content.replace(b"\n", b"\r\n")})
    assert parse_pi_session(value)[0].content == f"user: {body}"


@pytest.mark.parametrize(
    "header",
    [
        {},
        [],
        None,
        {"type": "session", "id": "s", "version": 2},
        {"type": "session", "id": "s", "version": 3.0},
        {"type": "session", "id": "", "version": 3},
        {"type": "session", "id": 3, "version": 3},
    ],
)
def test_invalid_header_is_a_value_error(header: JsonValue) -> None:
    with pytest.raises(ValueError):
        parse_pi_session(PiSessionInput(content=json.dumps(header).encode()))


@pytest.mark.parametrize(
    "bad_record",
    [
        None,
        [],
        {"type": "model_change", "id": "bad"},
        {"type": "model_change", "id": "bad", "parentId": "missing"},
        {"type": "model_change", "id": "bad", "parentId": "bad"},
        {"type": "model_change", "id": "a", "parentId": None},
        {"type": "model_change", "id": "bad", "parentId": 1},
        {"type": "model_change", "id": "", "parentId": None},
        {"type": "model_change", "id": 4, "parentId": None},
        {"type": "model_change", "id": "bad", "parentId": "future"},
        {"type": "message", "id": "bad", "parentId": None, "message": {"role": "user", "content": 12}},
    ],
)
def test_every_record_is_validated_even_outside_the_selected_branch(bad_record: JsonValue) -> None:
    good = {"type": "message", "id": "a", "parentId": None, "message": {"role": "user", "content": "valid"}}
    header = {"type": "session", "version": 3, "id": "s"}
    content = "\n".join(json.dumps(row) for row in (header, good, bad_record)).encode()
    with pytest.raises(ValueError):
        parse_pi_session(PiSessionInput(content=content, leaf_id="a"))


@pytest.mark.parametrize(
    "tail",
    [
        b"{bad json}",
        b"\xff",
        b'{"id":"b","id":"c","parentId":null,"type":"custom"}',
        b'{"type":"custom","id":"b","parentId":null,"data":NaN}',
        b'{"type":"custom","id":"b","parentId":null,"data":1e999}',
    ],
)
def test_corrupt_tail_fails_before_a_partial_result_can_escape(tail: bytes) -> None:
    value = _archive([
        {"type": "message", "id": "a", "parentId": None, "message": {"role": "user", "content": "valid"}}
    ])
    with pytest.raises(ValueError):
        parse_pi_session(PiSessionInput(content=value.content + b"\n" + tail, leaf_id="a"))


@pytest.mark.parametrize("leaf_id", ["missing", ""])
def test_explicit_leaf_must_exist(leaf_id: str) -> None:
    with pytest.raises(ValueError):
        parse_pi_session(_archive([], leaf_id=leaf_id))


def test_identity_is_bounded_unambiguous_and_independent_of_record_changes() -> None:
    pairs = [
        ("session:a", "b"),
        ("session", "a:b"),
        ("session", "a/b"),
        ("session", "a%2Fb"),
        ("会话" * 200, "事件" * 200),
    ]

    async def scenario() -> None:
        registry = SourceDefinitionRegistry((PI_EVENT_SOURCE_DEFINITION,))
        names = set()
        for session_id, event_id in pairs:
            record: dict[str, JsonValue] = {
                "type": "message",
                "id": event_id,
                "parentId": None,
                "message": {"role": "user", "content": "first"},
            }
            event = parse_pi_session(_archive([record], session_id=session_id))[0]
            source = await registry.resolve(event)
            assert 1 <= len(source.name) <= 256
            names.add(source.name)
            changed = event.model_copy(update={"content": "user: changed"})
            assert (await registry.resolve(changed)).name == source.name
        assert len(names) == len(pairs)

    asyncio.run(scenario())

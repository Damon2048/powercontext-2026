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

"""Capture immutable raw evidence from a selected Pi v3 session branch."""

from __future__ import annotations

import hashlib
import io
import json
from dataclasses import dataclass
from pathlib import Path
from typing import Literal, NoReturn, cast

from pydantic import BaseModel, ConfigDict, Field, JsonValue

from powercontext.sources.connectors import (
    ConnectorRunCompletion,
    ConnectorRunSession,
    ConnectorRunStatus,
    ConnectorSubmissionStatus,
)
from powercontext.sources.definitions import AdapterSourceDefinition, SourceDefinition
from powercontext.sources.models import Source, SourceMaterialization
from powercontext.sources.projections import TEXT_EVIDENCE_PROJECTION_KEY, TextEvidence


class PiSessionInput(BaseModel):
    """A complete offline Pi v3 JSONL snapshot and optional branch endpoint."""

    content: bytes
    leaf_id: str | None = None


class PiEventInput(BaseModel):
    """One original visible event, including the complete unmodified record."""

    session_id: str
    event_id: str
    parent_id: str | None
    event_type: str
    role: str
    content: str
    record: dict[str, JsonValue]


class PiEventSource(Source):
    """Captured event evidence with no Memory-entry text size restriction."""

    materialization: Literal[SourceMaterialization.CAPTURED] = SourceMaterialization.CAPTURED
    session_id: str
    event_id: str
    parent_id: str | None
    event_type: str
    role: str
    content: str
    record: dict[str, JsonValue]


@dataclass(frozen=True, slots=True)
class _PiArchive:
    session_id: str
    fingerprints: dict[str, str]
    events: tuple[PiEventInput, ...]


class _PiCheckpoint(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True)

    version: Literal[1] = 1
    session_id: str
    imported: dict[str, str] = Field(default_factory=dict)


def parse_pi_session(value: PiSessionInput) -> tuple[PiEventInput, ...]:
    """Return the raw visible ancestor chain, without applying context edits.

    Every JSON record and graph edge is validated before any events are
    returned. Compaction and branch summaries are additional evidence;
    neither replaces earlier records on the selected path.
    """

    return _parse_archive(value).events


def _parse_archive(value: PiSessionInput) -> _PiArchive:
    stream = io.StringIO(value.content.decode("utf-8-sig", errors="strict"), newline=None)
    header = _read_record(next(stream, ""))
    if header.get("type") != "session" or type(header.get("version")) is not int or header["version"] != 3:
        raise ValueError("Pi history must start with a version 3 session header")  # noqa: TRY003
    session_id = _required_string(header.get("id"), "session.id")
    _record_fingerprint(header)

    parents: dict[str, str | None] = {}
    fingerprints: dict[str, str] = {}
    visible: dict[str, PiEventInput] = {}
    for line in stream:
        if not line.strip():
            continue
        record = _read_record(line)
        event_id = _required_string(record.get("id"), "entry.id")
        event_type = _required_string(record.get("type"), "entry.type")
        if event_type == "session" or event_id in parents:
            raise ValueError("Pi history entries must have unique IDs and a single session header")  # noqa: TRY003
        if "parentId" not in record:
            raise ValueError("Pi history entries must declare parentId")  # noqa: TRY003
        parent = record["parentId"]
        if parent is not None and (not isinstance(parent, str) or parent not in parents):
            raise ValueError("Pi entry parentId must be null or reference an earlier entry")  # noqa: TRY003
        parents[event_id] = parent
        fingerprints[event_id] = _record_fingerprint(record)
        event = _visible_event(session_id, event_id, parent, event_type, record)
        if event is not None:
            visible[event_id] = event

    events = _selected_events(parents, visible, value.leaf_id)
    return _PiArchive(session_id=session_id, fingerprints=fingerprints, events=events)


def _selected_events(
    parents: dict[str, str | None], visible: dict[str, PiEventInput], leaf_id: str | None
) -> tuple[PiEventInput, ...]:
    leaf_id = leaf_id if leaf_id is not None else next(reversed(parents), None)
    if leaf_id is not None and leaf_id not in parents:
        raise ValueError("Pi leaf_id must reference an existing entry")  # noqa: TRY003
    path = []
    while leaf_id is not None:
        if leaf_id in visible:
            path.append(visible[leaf_id])
        leaf_id = parents[leaf_id]
    return tuple(reversed(path))


def _read_record(line: str) -> dict[str, JsonValue]:
    value = json.loads(line, object_pairs_hook=_unique_object, parse_constant=_invalid_json_constant)
    if not isinstance(value, dict):
        raise ValueError("Pi history records must be JSON objects")  # noqa: TRY003, TRY004 - Invalid archives use ValueError.
    return cast(dict[str, JsonValue], value)


def _unique_object(pairs: list[tuple[str, object]]) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Pi JSON objects must not contain duplicate fields")  # noqa: TRY003
        result[key] = value
    return result


def _invalid_json_constant(value: str) -> NoReturn:
    raise ValueError(f"Pi history contains a non-JSON number: {value}")  # noqa: TRY003


def _required_string(value: object, field: str) -> str:
    if not isinstance(value, str) or not value:
        raise ValueError(f"Pi {field} must be a non-empty string")  # noqa: TRY003
    return value


def _record_fingerprint(record: dict[str, JsonValue]) -> str:
    encoded = json.dumps(record, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False).encode()
    return hashlib.sha256(encoded).hexdigest()


def _visible_event(
    session_id: str,
    event_id: str,
    parent_id: str | None,
    event_type: str,
    record: dict[str, JsonValue],
) -> PiEventInput | None:
    if event_type == "message":
        message = record.get("message")
        if not isinstance(message, dict):
            raise ValueError("Pi message entries must contain a message object")  # noqa: TRY003
        role = _required_string(message.get("role"), "message.role")
        if role == "system":
            return None
        body = _message_body(message, role)
    elif event_type in {"compaction", "branch_summary"}:
        role = event_type
        body = _optional_text(record.get("summary"))
    elif event_type == "custom_message":
        role = "custom"
        body = _visible_content(record.get("content"), tool_calls=False)
    else:
        return None
    if not body:
        return None
    return PiEventInput(
        session_id=session_id,
        event_id=event_id,
        parent_id=parent_id,
        event_type=event_type,
        role=role,
        content=f"{role}: {body}",
        record=record,
    )


def _message_body(message: dict[str, JsonValue], role: str) -> str:
    if role == "bashExecution":
        command = _optional_text(message.get("command"))
        output = _optional_text(message.get("output"))
        return f"$ {command}\n{output}" if command or output else ""
    body = _visible_content(message.get("content"), tool_calls=True)
    if body and role == "toolResult":
        name = _required_string(message.get("toolName"), "toolResult.toolName")
        call_id = _required_string(message.get("toolCallId"), "toolResult.toolCallId")
        return f"[tool_result {name} {call_id}] {body}"
    return body


def _optional_text(value: JsonValue) -> str:
    if value is None:
        return ""
    if not isinstance(value, str):
        raise ValueError("Pi visible text fields must be strings")  # noqa: TRY003, TRY004 - Invalid archives use ValueError.
    return value


def _visible_content(value: JsonValue, *, tool_calls: bool) -> str:
    if isinstance(value, str):
        return value
    if value is None:
        return ""
    if not isinstance(value, list):
        raise ValueError("Pi message content must be a string or an array of blocks")  # noqa: TRY003, TRY004
    parts = []
    for block in value:
        if not isinstance(block, dict):
            raise ValueError("Pi content blocks must be JSON objects")  # noqa: TRY003, TRY004
        if block.get("type") == "text":
            parts.append(_optional_text(block.get("text")))
        elif tool_calls and block.get("type") == "toolCall":
            name = _required_string(block.get("name"), "toolCall.name")
            call_id = _required_string(block.get("id"), "toolCall.id")
            arguments = json.dumps(
                block.get("arguments", {}), ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False
            )
            parts.append(f"[tool_call {name} {call_id}] {arguments}")
    return "\n".join(parts)


def _event_source_id(session_id: str, event_id: str) -> str:
    # Hash a length-unambiguous pair so arbitrarily long provider IDs remain
    # stable, delimiter-safe and below the Source identity length bound.
    pair = json.dumps([session_id, event_id], ensure_ascii=False, separators=(",", ":")).encode()
    return f"pi:{hashlib.sha256(pair).hexdigest()}"


class _PiEventAdapter:
    input_class = PiEventInput
    name = "pi-event"
    source_class = PiEventSource

    async def resolve(self, value: PiEventInput, /) -> PiEventSource:
        return PiEventSource(name=_event_source_id(value.session_id, value.event_id), **value.model_dump())

    async def read(self, source: PiEventSource, /) -> PiEventInput:
        return PiEventInput.model_validate(source.model_dump())


class _PiTextEvidenceProjection:
    name = TEXT_EVIDENCE_PROJECTION_KEY.name
    version = TEXT_EVIDENCE_PROJECTION_KEY.version
    source_class = PiEventSource
    output_class: type[BaseModel] = TextEvidence

    def project(self, source: PiEventSource, /) -> TextEvidence:
        return TextEvidence(
            source_type="pi-event",
            source_id=source.name,
            content=source.content,
            metadata={
                "session_id": source.session_id,
                "event_id": source.event_id,
                "parent_id": source.parent_id,
                "event_type": source.event_type,
                "role": source.role,
            },
        )


PI_EVENT_SOURCE_DEFINITION: SourceDefinition[PiEventInput, PiEventSource, PiEventInput] = AdapterSourceDefinition(
    _PiEventAdapter(), projections=(_PiTextEvidenceProjection(),)
)


class PiSessionConnector:
    """Import one session's selected branch using lifecycle-owned progress.

    A binding belongs to one session identity. Replacing that session or
    deleting/changing an imported record is rejected before new submissions.
    JSON whitespace and object-key order do not change a record's checksum.
    """

    name = "pi-session-history"
    version = "1"
    source_definitions = frozenset({"pi-event"})

    def __init__(self, path: str | Path, leaf_id: str | None = None) -> None:
        self._path = Path(path)
        self._leaf_id = leaf_id

    async def run(self, session: ConnectorRunSession, /) -> ConnectorRunCompletion:
        archive = _parse_archive(PiSessionInput(content=self._path.read_bytes(), leaf_id=self._leaf_id))
        checkpoint = (
            _PiCheckpoint(session_id=archive.session_id)
            if session.checkpoint is None
            else _PiCheckpoint.model_validate(session.checkpoint)
        )
        if checkpoint.session_id != archive.session_id:
            raise ValueError("Pi Connector binding cannot change session identity")  # noqa: TRY003
        for event_id, fingerprint in checkpoint.imported.items():
            if archive.fingerprints.get(event_id) != fingerprint:
                raise ValueError(f"Previously imported Pi event was changed or removed: {event_id}")  # noqa: TRY003

        imported = dict(checkpoint.imported)
        for event in archive.events:
            if event.event_id in imported:
                continue
            outcome = await session.submit(_event_source_id(event.session_id, event.event_id), "pi-event", event)
            if outcome.status is not ConnectorSubmissionStatus.ACCEPTED:
                return ConnectorRunCompletion(status=ConnectorRunStatus.INCOMPLETE, checkpoint=session.checkpoint)
            imported[event.event_id] = archive.fingerprints[event.event_id]
        proposed = _PiCheckpoint(session_id=archive.session_id, imported=imported)
        return ConnectorRunCompletion(status=ConnectorRunStatus.COMPLETE, checkpoint=proposed.model_dump(mode="json"))


__all__ = [
    "PI_EVENT_SOURCE_DEFINITION",
    "PiEventInput",
    "PiEventSource",
    "PiSessionConnector",
    "PiSessionInput",
    "parse_pi_session",
]

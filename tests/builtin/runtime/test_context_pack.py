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

import base64
import hashlib
import json
import subprocess
import sys
from typing import Any

import pytest

from powercontext.builtin.runtime.context_pack import (
    ContextPack,
    ContextPackDelta,
    ContextPackError,
    apply_context_pack_delta,
)


@pytest.mark.parametrize("size", [0, 1, 48, 512, 600, 650, 700, 7000, 7400, 7500, 10000])
def test_pack_wire_and_self_counting_size_agree_with_an_independent_digest(size: int) -> None:
    items = (b"x" * size, "海洋🙂".encode(), b"")
    pack = ContextPack.build(items)
    wire = pack.to_bytes()
    payload = json.loads(wire)
    unsigned = {
        "schema": "powercontext.context-pack.v1",
        "items": [base64.b64encode(item).decode("ascii") for item in items],
    }
    canonical = json.dumps(unsigned, sort_keys=True, separators=(",", ":")).encode()
    assert set(payload) == {"schema", "items", "digest", "byte_count"}
    assert payload["digest"] == pack.digest == "sha256:" + hashlib.sha256(canonical).hexdigest()
    assert payload["byte_count"] == pack.byte_count == len(wire)
    assert wire == json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    assert ContextPack.from_bytes(wire) == pack


@pytest.mark.parametrize("text", ["", "abc\r\nxyz", "a海b洋c", "🙂a🙂b", "é\u2028line\u2029\x00end"])
@pytest.mark.parametrize("limit", [1, 2, 3, 4, 5, 7, 512])
def test_utf8_chunk_boundaries_preserve_every_original_byte(text: str, limit: int) -> None:
    if any(len(character.encode()) > limit for character in text):
        with pytest.raises(ContextPackError):
            ContextPack.from_content(text, chunk_bytes=limit)
        return
    pack = ContextPack.from_content(text, chunk_bytes=limit)
    assert b"".join(pack.items) == text.encode()
    assert all(len(item) <= limit and isinstance(item.decode(), str) for item in pack.items)
    assert ContextPack.from_content(text.encode(), chunk_bytes=limit) == pack
    assert ContextPack.from_content(text, chunk_bytes=limit).to_bytes() == pack.to_bytes()


@pytest.mark.parametrize("limit", [0, -1, True, False, 1.5, "3", None])
def test_invalid_chunk_limits_use_context_pack_errors(limit: Any) -> None:
    with pytest.raises(ContextPackError):
        ContextPack.from_content("text", chunk_bytes=limit)


@pytest.mark.parametrize("content", [b"\xff", b"\xed\xa0\x80", "\ud800", 3, False])
def test_invalid_content_uses_context_pack_errors(content: Any) -> None:
    with pytest.raises(ContextPackError):
        ContextPack.from_content(content)


def test_empty_content_and_build_have_a_consistent_empty_pack() -> None:
    empty = ContextPack.build(())
    assert ContextPack.from_content(None) == ContextPack.from_content("") == ContextPack.from_content(b"") == empty
    assert ContextPack.from_content("x" * 513).items == (b"x" * 512, b"x")
    with pytest.raises(ContextPackError):
        ContextPack.build((b"\xe6", b"\xb5\xb7"))


@pytest.mark.parametrize("prefix", [0, 1, 2])
def test_receiver_accepts_any_valid_common_prefix(prefix: int) -> None:
    base = ContextPack.build((b"first\n", "第二块".encode(), b"old"))
    target = ContextPack.build((b"first\n", "第二块".encode(), b"new", b"tail"))
    delta = ContextPackDelta(base.digest, target.digest, prefix, target.items[prefix:])
    payload = json.loads(delta.to_bytes())
    assert set(payload) == {"schema", "base_digest", "target_digest", "prefix_items", "appended"}
    assert payload["schema"] == "powercontext.context-pack-delta.v1"
    assert delta.byte_count == len(delta.to_bytes())
    assert delta.to_bytes() == json.dumps(payload, sort_keys=True, separators=(",", ":")).encode()
    received = ContextPackDelta.from_bytes(json.dumps(payload).encode())
    rebuilt = apply_context_pack_delta(ContextPack.from_bytes(base.to_bytes()), received)
    assert rebuilt == target
    assert rebuilt.to_bytes() == target.to_bytes()


def test_receiver_in_another_process_needs_only_the_serialized_base_and_delta() -> None:
    base = ContextPack.from_content("完整前缀\n" * 100)
    target = ContextPack.from_content("完整前缀\n" * 100 + "新的正文与 citation\n")
    delta = ContextPackDelta.between(base, target)
    receiver = """
import sys
from powercontext.builtin.runtime.context_pack import ContextPack, ContextPackDelta, apply_context_pack_delta
base, delta = sys.stdin.buffer.read().splitlines()
rebuilt = apply_context_pack_delta(ContextPack.from_bytes(base), ContextPackDelta.from_bytes(delta))
sys.stdout.buffer.write(rebuilt.to_bytes())
"""
    result = subprocess.run(
        [sys.executable, "-c", receiver],
        input=base.to_bytes() + b"\n" + delta.to_bytes(),
        capture_output=True,
        check=True,
        timeout=30,
    )
    assert result.stdout == target.to_bytes()


@pytest.mark.parametrize("is_delta", [False, True])
def test_wire_fields_must_be_complete_and_exclusive(is_delta: bool) -> None:
    base = ContextPack.build((b"body",))
    value = ContextPackDelta.between(base, base) if is_delta else base
    decode = ContextPackDelta.from_bytes if is_delta else ContextPack.from_bytes
    payload = json.loads(value.to_bytes())
    for field in payload:
        with pytest.raises(ContextPackError):
            decode(json.dumps({key: item for key, item in payload.items() if key != field}).encode())
    for field, item in (("extra", True), ("schema", "unknown")):
        with pytest.raises(ContextPackError):
            decode(json.dumps(payload | {field: item}).encode())


@pytest.mark.parametrize("is_delta", [False, True])
@pytest.mark.parametrize(
    "chunks",
    [None, "YQ==", [None], [1], ["%%%"], ["YQ"], ["YR=="], ["YQ== "], ["_w=="], ["海"], ["/w=="], ["5g==", "tbc="]],
)
def test_wire_chunks_require_canonical_base64_and_individually_valid_utf8(is_delta: bool, chunks: object) -> None:
    base = ContextPack.build((b"a",))
    value = ContextPackDelta.between(base, base) if is_delta else base
    decode = ContextPackDelta.from_bytes if is_delta else ContextPack.from_bytes
    payload = json.loads(value.to_bytes())
    payload["appended" if is_delta else "items"] = chunks
    with pytest.raises(ContextPackError):
        decode(json.dumps(payload).encode())


@pytest.mark.parametrize("field", ["digest", "byte_count"])
@pytest.mark.parametrize("value", [None, False, 1.0, 0, -1, "sha256:" + "0" * 64])
def test_complete_pack_checks_its_digest_and_declared_wire_size(field: str, value: object) -> None:
    payload = json.loads(ContextPack.build((b"a",)).to_bytes())
    payload[field] = value
    with pytest.raises(ContextPackError):
        ContextPack.from_bytes(json.dumps(payload).encode())


@pytest.mark.parametrize("prefix", [True, False, -1, 0.0, 1.5, "0", None])
def test_prefix_is_a_non_negative_integer(prefix: object) -> None:
    pack = ContextPack.build((b"a",))
    payload = json.loads(ContextPackDelta.between(pack, pack).to_bytes())
    payload["prefix_items"] = prefix
    with pytest.raises(ContextPackError):
        ContextPackDelta.from_bytes(json.dumps(payload).encode())


@pytest.mark.parametrize(
    "data",
    [
        b"",
        b"\xff",
        b"null",
        b"[]",
        b"{broken}",
        b'{"schema":"a","schema":"b"}',
        b'{"byte_count":' + b"9" * 5000 + b"}",
        b"[" * 1100 + b"]" * 1100,
    ],
)
def test_invalid_json_encoding_and_duplicate_fields_are_protocol_errors(data: bytes) -> None:
    for decode in (ContextPack.from_bytes, ContextPackDelta.from_bytes):
        with pytest.raises(ContextPackError):
            decode(data)


def test_base_identity_prefix_bounds_and_target_identity_are_checked() -> None:
    base = ContextPack.build((b"a", b"b"))
    target = ContextPack.build((b"a", b"c"))
    delta = ContextPackDelta.between(base, target)
    with pytest.raises(ContextPackError):
        apply_context_pack_delta(ContextPack.build((b"ab",)), delta)
    with pytest.raises(ContextPackError):
        apply_context_pack_delta(base, ContextPackDelta(base.digest, target.digest, 3, ()))
    with pytest.raises(ContextPackError):
        apply_context_pack_delta(base, ContextPackDelta(base.digest, target.digest, 1, (b"wrong",)))
    empty_delta = ContextPackDelta.between(target, ContextPack.build(()))
    assert apply_context_pack_delta(target, empty_delta).items == ()

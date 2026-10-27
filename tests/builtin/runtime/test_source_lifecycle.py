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

from typing import Any

import pytest
from pydantic import ValidationError

from powercontext.builtin.runtime.source_lifecycle import SourceLifecycleEvent


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("node_id", ""),
        ("node_id", " \n\t"),
        ("node_id", 1),
        ("reason", ""),
        ("reason", "\u2003"),
        ("reason", True),
        ("revision", 0),
        ("revision", -1),
        ("revision", True),
        ("revision", "1"),
        ("revision", 1.0),
        ("sequence", 0),
        ("sequence", -1),
        ("sequence", False),
        ("sequence", "1"),
        ("sequence", 1.0),
        ("available", 0),
        ("available", 1),
        ("available", "false"),
        ("available", None),
        ("extra", "unrecognized"),
    ],
)
def test_event_rejects_invalid_types_values_and_extra_fields(field: str, value: Any) -> None:
    payload = {"node_id": "source", "revision": 1, "sequence": 1, "available": False, "reason": "withdraw"}
    with pytest.raises(ValidationError):
        SourceLifecycleEvent.model_validate({**payload, field: value})


def test_event_preserves_identifiers_reasons_and_large_integer_versions() -> None:
    event = SourceLifecycleEvent(node_id=" 根节点 ", reason=" 已撤回 ", revision=2**70, sequence=2**80, available=False)
    assert event.node_id == " 根节点 "
    assert event.reason == " 已撤回 "
    assert SourceLifecycleEvent.model_validate_json(event.model_dump_json()) == event

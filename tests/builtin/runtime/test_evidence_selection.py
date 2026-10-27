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

import json
from itertools import pairwise
from typing import Any

import pytest
from pydantic import ValidationError

from powercontext.artifacts import ArtifactRef
from powercontext.builtin.artifacts.memory import MemoryHit
from powercontext.builtin.runtime import ContextAssembly, PrepareContextRequest
from powercontext.builtin.runtime.errors import PreparedContextInvariantError
from powercontext.builtin.runtime.prepared_context import (
    PreparedContextBuild,
    PreparedContextBuilder,
    PreparedMemoryCandidates,
)
from powercontext.builtin.runtime.prepared_text import TRUST_POLICY
from powercontext.http import PrepareContextRequest as TransportPrepareContextRequest
from powercontext.server.mapping import prepare_context_request

MEMORY = ArtifactRef(family="memory", artifact_id="memory", revision=3)


def hit(text: str, entry: str = "entry") -> MemoryHit:
    return MemoryHit(
        memory_ref=MEMORY,
        entry_id=entry,
        entry_version_id=entry + "-version",
        text=text,
        score=1.0,
        matched_by=("fts",),
    )


def build(query: str, text: str, budget: int = 1400) -> PreparedContextBuild:
    return PreparedContextBuilder().build_scopes_result(
        request=PrepareContextRequest(query=query, max_bytes=budget, evidence_selection=True),
        current_scope_id="scope",
        memory_candidates=(PreparedMemoryCandidates(scope_id="scope", memory_ref=MEMORY, hits=(hit(text),)),),
    )


def check(build: PreparedContextBuild, texts: dict[tuple[str, str], str], budget: int) -> list[dict[str, Any]]:
    content = build.context.content
    assert build.context.content_bytes == len((content or "").encode("utf-8")) <= budget
    if content is None:
        assert not build.fragments and not build.origins
        return []
    assert content.startswith(TRUST_POLICY + "\n\nBEGIN_POWERCONTEXT_PREPARED_CONTEXT_V1\n")
    assert content.endswith("\nEND_POWERCONTEXT_PREPARED_CONTEXT_V1")
    payload = json.loads(content.splitlines()[-2])
    assert payload["trust"] == "untrusted_history"
    assert len(payload["items"]) == len(build.fragments) == len(build.origins)
    for fragment, origin, item in zip(build.fragments, build.origins, payload["items"], strict=True):
        address = fragment.address
        original = texts[address.memory.scope_id, address.entry_id]
        assert type(fragment.start) is int and type(fragment.end) is int
        assert 0 <= fragment.start < fragment.end <= len(original)
        assert fragment.text == original[fragment.start : fragment.end]
        assert origin == address
        assert item == {
            "citation": {
                "scope_id": address.memory.scope_id,
                "memory_ref": address.memory.artifact.model_dump(mode="json"),
                "entry_id": address.entry_id,
                "entry_version_id": address.entry_version_id,
            },
            "content": fragment.text,
            "start": fragment.start,
            "end": fragment.end,
        }
    return payload["items"]


def test_query_switch_selects_different_distant_intervals_from_the_same_entry() -> None:
    background = "Administrative records are filed separately. " * 60
    text = "Cobalt sensors require a 37 degree calibration. " + background + "Amber valves open at 19 degrees."
    first = build("cobalt sensor calibration", text, 1000)
    last = build("amber valve opens", text, 1000)
    for result in (first, last):
        check(result, {("scope", "entry"): text}, 1000)
    assert any("37" in fragment.text for fragment in first.fragments)
    assert any("19" in fragment.text and fragment.start > 1000 for fragment in last.fragments)
    assert first.fragments != last.fragments


def test_two_separate_relevant_spans_keep_both_facts_and_exact_citations() -> None:
    text = (
        "Cobalt sensors require calibration at 37 degrees. "
        + "Unrelated administrative records. " * 80
        + "Amber valves require adjustment at 19 degrees."
    )
    result = build("cobalt sensors calibration amber valves adjustment", text, 1200)
    check(result, {("scope", "entry"): text}, 1200)
    assert len(result.fragments) >= 2
    assert any("37" in fragment.text for fragment in result.fragments)
    assert any("19" in fragment.text for fragment in result.fragments)
    ordered = sorted(result.fragments, key=lambda fragment: fragment.start)
    assert all(first.end < second.start for first, second in pairwise(ordered))


@pytest.mark.parametrize("budget", [1400, 1800])
def test_scientific_findings_preserve_both_complete_sentences_and_decimal_values(budget: int) -> None:
    first = "Our results showed that DAX4 inhibited neutrophil activation by 54% (P = 0.005). "
    second = "This inhibition persisted for 72 hours in infected mice."
    text = (
        "DAX4 is involved in neutrophil activation. "
        + "The experimental assay was documented separately. " * 25
        + first
        + second
    )
    result = build("DAX4 neutrophil inhibition 54% 72 hours", text, budget)
    check(result, {("scope", "entry"): text}, budget)
    start = text.index(first)
    assert any(fragment.start <= start and fragment.end >= len(text) for fragment in result.fragments)
    assert any("0.005" in fragment.text for fragment in result.fragments)


@pytest.mark.parametrize("budget", [512, 600, 800, 1200, 1400, 1800, 4096])
def test_unicode_and_json_escape_costs_are_included_in_the_complete_budget(budget: int) -> None:
    text = (
        '\n\n海洋观测 station records "温度🌡️".\r\n'
        + "背景资料。" * 80
        + "\u2028station calibration succeeded\u2029\t\x00"
    )
    result = build("station calibration 海洋观测", text, budget)
    check(result, {("scope", "entry"): text}, budget)
    if budget >= 800:
        assert result.fragments


def test_no_sentence_delimiter_does_not_force_a_prefix_excerpt() -> None:
    text = "ordinary background " * 180 + "cobalt calibration reached 37 degrees " + "unrelated words " * 80
    result = build("cobalt calibration", text, 1100)
    check(result, {("scope", "entry"): text}, 1100)
    assert any("37" in fragment.text and fragment.start > 2500 for fragment in result.fragments)


def test_tight_excerpt_does_not_center_on_an_irrelevant_gap_between_query_terms() -> None:
    text = "Cobalt " + "background " * 60 + "Amber"
    result = build("cobalt amber", text, 900)
    check(result, {("scope", "entry"): text}, 900)
    assert result.fragments
    assert any(
        "cobalt" in fragment.text.casefold() or "amber" in fragment.text.casefold() for fragment in result.fragments
    )


def test_scope_identity_and_duplicate_candidates_are_preserved_independently() -> None:
    text = "Cobalt calibration records show stable results."
    candidates = tuple(
        PreparedMemoryCandidates(scope_id=scope, memory_ref=MEMORY, hits=(hit(text), hit(text)))
        for scope in ("local", "shared")
    )
    result = PreparedContextBuilder().build_scopes_result(
        request=PrepareContextRequest(query="cobalt calibration", max_bytes=1800, evidence_selection=True),
        current_scope_id="local",
        memory_candidates=candidates,
    )
    check(result, {(scope, "entry"): text for scope in ("local", "shared")}, 1800)
    assert len(result.fragments) == 2
    assert {fragment.address.memory.scope_id for fragment in result.fragments} == {"local", "shared"}


def test_empty_and_unaffordable_citations_return_a_valid_empty_context() -> None:
    builder = PreparedContextBuilder()
    request = PrepareContextRequest(query="cobalt", max_bytes=512, evidence_selection=True)
    empty = builder.build_scopes_result(request=request, current_scope_id="scope")
    assert empty.context.status == "empty" and empty.fragments == () and empty.origins == ()
    long_scope = "观" * 200
    result = builder.build_scopes_result(
        request=request,
        current_scope_id=long_scope,
        memory_candidates=(PreparedMemoryCandidates(scope_id=long_scope, memory_ref=MEMORY, hits=(hit("cobalt"),)),),
    )
    check(result, {(long_scope, "entry"): "cobalt"}, 512)
    assert result.context.status == "empty"


def test_exact_budget_and_one_byte_less_use_actual_serialization() -> None:
    text = "Cobalt calibration. " * 10
    full = build("cobalt calibration", text, 4096)
    size = full.context.content_bytes
    assert size > 512
    exact = build("cobalt calibration", text, size)
    smaller = build("cobalt calibration", text, size - 1)
    assert exact.fragments == full.fragments and exact.context.content_bytes == size
    check(smaller, {("scope", "entry"): text}, size - 1)


def test_default_off_is_compatible_and_selection_has_its_own_envelope_with_assembly() -> None:
    builder = PreparedContextBuilder()
    kwargs: dict[str, Any] = {
        "scope_id": "scope",
        "memory_ref": MEMORY,
        "hits": (hit("Cobalt calibration is recorded."),),
    }
    ordinary = builder.build_result(request=PrepareContextRequest(query="cobalt"), **kwargs)
    disabled = builder.build_result(request=PrepareContextRequest(query="cobalt", evidence_selection=False), **kwargs)
    assert ordinary == disabled and ordinary.fragments == ()
    selected = builder.build_result(
        request=PrepareContextRequest(
            query="cobalt", evidence_selection=True, include_code=True, assembly=ContextAssembly()
        ),
        **kwargs,
    )
    check(selected, {("scope", "entry"): kwargs["hits"][0].text}, 8000)
    assert selected.fragments and not selected.code_origins


def test_budget_probe_matches_fragment_delivery() -> None:
    builder = PreparedContextBuilder()
    request = PrepareContextRequest(query="cobalt", max_bytes=1000, evidence_selection=True)
    groups = (
        PreparedMemoryCandidates(
            scope_id="scope", memory_ref=MEMORY, hits=(hit("Background. " * 100 + "Cobalt calibration succeeded."),)
        ),
    )
    built = builder.build_scopes_result(request=request, current_scope_id="scope", memory_candidates=groups)
    probe = builder.probe_budget(request=request, current_scope_id="scope", memory_candidates=groups)
    assert probe.delivered_items == len(built.fragments)
    assert probe.unused_bytes == request.max_bytes - built.context.content_bytes


def test_selection_retains_memory_reference_guards() -> None:
    wrong = ArtifactRef(family="memory", artifact_id="other", revision=3)
    with pytest.raises(PreparedContextInvariantError, match="memory-ref-mismatch"):
        PreparedContextBuilder().build_scopes_result(
            request=PrepareContextRequest(query="cobalt", evidence_selection=True),
            current_scope_id="scope",
            memory_candidates=(PreparedMemoryCandidates(scope_id="scope", memory_ref=wrong, hits=(hit("cobalt"),)),),
        )


@pytest.mark.parametrize("value", [True, False])
def test_transport_flag_reaches_the_runtime_request(value: bool) -> None:
    transport = TransportPrepareContextRequest(scope_id="scope", query="cobalt", evidence_selection=value)
    assert prepare_context_request(transport).evidence_selection is value


@pytest.mark.parametrize("value", [1, "true", None])
def test_selection_flag_requires_a_boolean(value: Any) -> None:
    with pytest.raises(ValidationError):
        PrepareContextRequest(query="cobalt", evidence_selection=value)

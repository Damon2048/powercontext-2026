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

"""Query-ranked literal intervals, fitted against their complete wire rendering."""

from __future__ import annotations

import json
import math
import re
import unicodedata
from collections import Counter
from collections.abc import Sequence
from dataclasses import dataclass
from typing import TYPE_CHECKING

from powercontext.builtin.runtime.prepared_text import TRUST_POLICY

if TYPE_CHECKING:
    from powercontext.builtin.runtime.prepared_context import MemoryEntryAddress

_WORD = re.compile(r"[\u3400-\u9fff]+|[^\W\d_\u3400-\u9fff]+|\d+", re.UNICODE)
_BOUNDARY = re.compile(r"[。！？][\"'”’\])]*\s*|[.!?][\"'”’\])]*\s+|[\r\n]+")  # noqa: RUF001
_ABBREVIATIONS = frozenset({"dr", "mr", "mrs", "prof", "fig", "figs", "eq", "vs", "al", "e.g", "i.e"})
_STOP_WORDS = frozenset([
    "a",
    "an",
    "the",
    "and",
    "or",
    "of",
    "to",
    "in",
    "on",
    "at",
    "for",
    "from",
    "with",
    "by",
    "as",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "that",
    "this",
    "these",
    "those",
    "it",
    "its",
    "they",
    "their",
    "there",
    "we",
    "our",
    "you",
    "your",
    "which",
    "who",
    "whom",
    "what",
    "when",
    "where",
    "how",
    "than",
    "then",
    "also",
    "can",
    "could",
    "may",
    "might",
    "would",
    "should",
    "will",
    "do",
    "does",
    "did",
    "has",
    "have",
    "had",
    "into",
    "between",
    "during",
    "through",
    "both",
    "such",
    "using",
    "used",
])
_FINDING = re.compile(
    r"\b(?:results?|conclusions?|findings?|demonstrat\w*|show\w*|found|observ\w*|revea\w*|confirm\w*|significant\w*)\b",
    re.IGNORECASE,
)
_BEGIN = "BEGIN_POWERCONTEXT_PREPARED_CONTEXT_V1"
_END = "END_POWERCONTEXT_PREPARED_CONTEXT_V1"


@dataclass(frozen=True)
class PreparedMemoryFragment:
    """One literal half-open Python character interval in an exact Memory version."""

    address: MemoryEntryAddress
    start: int
    end: int
    text: str


@dataclass(frozen=True)
class EvidenceDocument:
    address: MemoryEntryAddress
    text: str


@dataclass(frozen=True)
class _Unit:
    document: int
    start: int
    end: int
    score: float
    matches: frozenset[str]


def render_evidence(fragments: Sequence[PreparedMemoryFragment]) -> str:
    """Include the policy, exact scoped citations, offsets and literal JSON text."""

    items = [
        {
            "citation": {
                "scope_id": fragment.address.memory.scope_id,
                "memory_ref": fragment.address.memory.artifact.model_dump(mode="json"),
                "entry_id": fragment.address.entry_id,
                "entry_version_id": fragment.address.entry_version_id,
            },
            "content": fragment.text,
            "start": fragment.start,
            "end": fragment.end,
        }
        for fragment in fragments
    ]
    encoded = json.dumps({"trust": "untrusted_history", "items": items}, ensure_ascii=False, separators=(",", ":"))
    # Keep the envelope's JSON on one physical line even for Unicode separators.
    encoded = encoded.replace("\u2028", "\\u2028").replace("\u2029", "\\u2029")
    return f"{TRUST_POLICY}\n\n{_BEGIN}\n{encoded}\n{_END}"


def select_evidence(
    query: str, documents: Sequence[EvidenceDocument], max_bytes: int, *, max_fragments: int = 8
) -> tuple[PreparedMemoryFragment, ...]:
    """Select salient sentences, then spend spare capacity on adjoining context.

    Scoring uses query coverage, BM25 term saturation and local document frequency.
    Only scoring text is normalized. Every delivered character is sliced from the
    original document; repeated text never changes its citation identity.
    """

    units = _rank_units(query, documents)
    selected: list[tuple[int, int, int]] = []
    covered: set[str] = set()
    ranked = _unique_ranked(documents, units)
    peak = ranked[0].score if ranked else 0.0
    # Bound the combinatorial search independently of source sentence count.
    for _ in range(32):
        best: tuple[float, _Unit, list[tuple[int, int, int]]] | None = None
        before = _wire_size(documents, selected) if selected else len(render_evidence(()).encode("utf-8"))
        for unit in ranked:
            if _covered(unit, selected) or (selected and unit.score < peak * 0.5):
                continue
            proposal = _merge(documents, (*selected, (unit.document, unit.start, unit.end)))
            if not _fits(documents, proposal, max_bytes, max_fragments):
                if selected:
                    continue
                proposal = _clip_first(unit, query, documents, max_bytes, max_fragments)
                if not proposal:
                    continue
            cost = max(1, _wire_size(documents, proposal) - before)
            novelty = len(unit.matches - covered) / max(1, len(unit.matches))
            value = unit.score * (0.8 + 0.2 * novelty) / cost**0.35
            if best is None or value > best[0]:
                best = value, unit, proposal
        if best is None:
            break
        _, unit, selected = best
        covered.update(unit.matches)
    selected = _expand(documents, units, selected, max_bytes, max_fragments)
    return _fragments(documents, selected)


def _unique_ranked(documents: Sequence[EvidenceDocument], units: Sequence[_Unit]) -> list[_Unit]:
    seen: set[tuple[int, str]] = set()
    ranked: list[_Unit] = []
    for unit in sorted(units, key=lambda item: (-item.score, item.document, item.start)):
        key = (unit.document, documents[unit.document].text[unit.start : unit.end])
        if key not in seen:
            seen.add(key)
            ranked.append(unit)
        if len(ranked) == 128:
            break
    return ranked


def _stem(word: str) -> str:
    word = "".join(char for char in unicodedata.normalize("NFKD", word.casefold()) if not unicodedata.combining(char))
    word = {"mice": "mouse", "children": "child", "men": "man", "women": "woman"}.get(word, word)
    if not word.isascii() or len(word) < 4:
        return word
    if word.endswith("ies") and len(word) > 4:
        word = word[:-3] + "y"
    elif word.endswith("s") and not word.endswith(("ss", "us", "is")):
        word = word[:-1]
    for suffix in ("ing", "ed"):
        if word.endswith(suffix) and len(word) > len(suffix) + 3:
            word = word[: -len(suffix)]
            if len(word) > 3 and word[-1] == word[-2] and word[-1] not in "lsz":
                word = word[:-1]
            break
    for suffix, replacement in (
        ("ization", "ize"),
        ("isation", "ize"),
        ("ational", "ate"),
        ("ation", "ate"),
        ("ness", ""),
        ("ment", ""),
        ("ity", ""),
        ("ive", ""),
        ("ly", ""),
        ("ion", ""),
    ):
        if word.endswith(suffix) and len(word) > len(suffix) + 3:
            word = word[: -len(suffix)] + replacement
            break
    return word[:-1] if word.endswith("e") and len(word) > 4 else word


def _terms(text: str) -> list[str]:
    terms: list[str] = []
    for match in _WORD.finditer(text):
        word = match.group()
        if word.casefold() in _STOP_WORDS:
            continue
        if any("\u3400" <= char <= "\u9fff" for char in word):
            terms.extend(word)
            terms.extend(word[index : index + 2] for index in range(len(word) - 1))
        else:
            terms.append(_stem(word))
    return terms


def _intervals(text: str) -> list[tuple[int, int]]:
    intervals: list[tuple[int, int]] = []
    start = 0
    for match in _BOUNDARY.finditer(text):
        words = text[start : match.start() + 1].rsplit(maxsplit=1)
        token = words[-1].rstrip(".").casefold() if words else ""
        if match.group().startswith(".") and token in _ABBREVIATIONS:
            continue
        if text[start : match.end()].strip():
            intervals.append((start, match.end()))
        start = match.end()
    if text[start:].strip():
        intervals.append((start, len(text)))
    bounded: list[tuple[int, int]] = []
    for start, end in intervals:
        if end - start <= 800:
            bounded.append((start, end))
            continue
        words = list(re.finditer(r"\S+", text[start:end]))
        if words and max(len(word.group()) for word in words) <= 800:
            for index in range(0, len(words), 30):
                bounded.append((start + words[index].start(), start + words[min(index + 59, len(words) - 1)].end()))
        else:
            bounded.extend((offset, min(offset + 240, end)) for offset in range(start, end, 120))
    return bounded


def _rank_units(query: str, documents: Sequence[EvidenceDocument]) -> list[_Unit]:
    query_terms = _terms(query)
    wanted = sorted(set(query_terms))
    raw = [(index, start, end) for index, document in enumerate(documents) for start, end in _intervals(document.text)]
    features = [Counter(_terms(documents[index].text[start:end])) for index, start, end in raw]
    frequency = Counter(term for terms in features for term in terms)
    weights = {term: math.log(1 + (len(raw) + 0.5) / (frequency[term] + 0.5)) for term in wanted}
    total = sum(weights.values()) or 1.0
    average = sum(sum(terms.values()) for terms in features) / max(1, len(features)) or 1.0
    units: list[_Unit] = []
    for (index, start, end), terms in zip(raw, features, strict=True):
        counts = {
            term: terms.get(term, 0)
            or (0.4 if len(term) >= 5 and any(other.startswith(term[:5]) for other in terms) else 0)
            for term in wanted
        }
        matches = frozenset(term for term, count in counts.items() if count)
        coverage = sum(weights[term] for term in sorted(matches)) / total
        norm = 1.2 * (0.6 + 0.4 * sum(terms.values()) / average)
        relevance = sum(weights[term] * count * 2.2 / (count + norm) for term, count in counts.items() if count) / total
        text = documents[index].text[start:end]
        score = (0.65 * relevance + 0.35 * coverage) * (1.18 if _FINDING.search(text) else 1.0)
        if matches:
            score += 0.025 * end / max(1, len(documents[index].text))
        units.append(_Unit(index, start, end, score + 0.005 / (index + 1), matches))
    return units


def _covered(unit: _Unit, spans: Sequence[tuple[int, int, int]]) -> bool:
    return any(doc == unit.document and start <= unit.start and end >= unit.end for doc, start, end in spans)


def _merge(documents: Sequence[EvidenceDocument], spans: Sequence[tuple[int, int, int]]) -> list[tuple[int, int, int]]:
    merged: list[tuple[int, int, int]] = []
    for doc, start, end in sorted(spans):
        if merged and merged[-1][0] == doc:
            _, before, through = merged[-1]
            if start <= through or not documents[doc].text[through:start].strip():
                merged[-1] = doc, before, max(through, end)
                continue
        merged.append((doc, start, end))
    return merged


def _fragments(
    documents: Sequence[EvidenceDocument], spans: Sequence[tuple[int, int, int]]
) -> tuple[PreparedMemoryFragment, ...]:
    return tuple(
        PreparedMemoryFragment(documents[doc].address, start, end, documents[doc].text[start:end])
        for doc, start, end in spans
    )


def _wire_size(documents: Sequence[EvidenceDocument], spans: Sequence[tuple[int, int, int]]) -> int:
    return len(render_evidence(_fragments(documents, spans)).encode("utf-8"))


def _fits(
    documents: Sequence[EvidenceDocument], spans: Sequence[tuple[int, int, int]], budget: int, limit: int
) -> bool:
    return len(spans) <= limit and _wire_size(documents, spans) <= budget


def _clip_first(
    unit: _Unit, query: str, documents: Sequence[EvidenceDocument], budget: int, limit: int
) -> list[tuple[int, int, int]]:
    text = documents[unit.document].text
    wanted = set(_terms(query))
    matches = [match for match in _WORD.finditer(text, unit.start, unit.end) if _stem(match.group()) in wanted]
    if not matches:
        literals = [re.escape(match.group()) for match in _WORD.finditer(query) if len(match.group()) >= 2]
        if literals:
            matches = list(re.compile("|".join(literals), re.IGNORECASE).finditer(text, unit.start, unit.end))
    # A midpoint between distant matches can contain no query evidence. Anchor
    # an affordable excerpt at a local cluster of distinct matching terms.
    anchor = max(
        matches,
        key=lambda match: len({_stem(other.group()) for other in matches if abs(other.start() - match.start()) <= 80}),
        default=None,
    )
    center = (anchor.start() + anchor.end()) // 2 if anchor is not None else unit.start
    low, high = 1, unit.end - unit.start
    best: list[tuple[int, int, int]] = []
    while low <= high:
        length = (low + high) // 2
        start = max(unit.start, min(center - length // 2, unit.end - length))
        proposal = [(unit.document, start, start + length)]
        if _fits(documents, proposal, budget, limit):
            best, low = proposal, length + 1
        else:
            high = length - 1
    return best


def _expand(
    documents: Sequence[EvidenceDocument],
    units: Sequence[_Unit],
    selected: list[tuple[int, int, int]],
    budget: int,
    limit: int,
) -> list[tuple[int, int, int]]:
    for _ in range(64):
        options = [
            unit
            for unit in units
            if not _covered(unit, selected)
            and any(doc == unit.document and unit.start <= end and unit.end >= start for doc, start, end in selected)
        ]
        best: tuple[float, list[tuple[int, int, int]]] | None = None
        for unit in options:
            proposal = _merge(documents, (*selected, (unit.document, unit.start, unit.end)))
            if _fits(documents, proposal, budget, limit) and (best is None or unit.score > best[0]):
                best = unit.score, proposal
        if best is not None:
            selected = best[1]
            continue
        for unit in sorted(options, key=lambda item: -item.score):
            proposal = _extend_to_fit(documents, selected, unit, budget, limit)
            if proposal != selected:
                return proposal
        break
    return selected


def _extend_to_fit(
    documents: Sequence[EvidenceDocument], selected: list[tuple[int, int, int]], unit: _Unit, budget: int, limit: int
) -> list[tuple[int, int, int]]:
    # Spend remaining bytes without removing an already selected sentence or
    # introducing generated ellipses.
    for doc, start, end in selected:
        if doc != unit.document or unit.start > end or unit.end < start:
            continue
        right = unit.end > end
        low, high = 1, unit.end - end if right else start - unit.start
        best = selected
        while low <= high:
            size = (low + high) // 2
            proposal = _merge(documents, (*selected, (doc, end, end + size) if right else (doc, start - size, start)))
            if _fits(documents, proposal, budget, limit):
                best, low = proposal, size + 1
            else:
                high = size - 1
        if best != selected:
            return best
    return selected

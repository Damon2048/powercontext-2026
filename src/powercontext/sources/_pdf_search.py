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

"""Offline query expansion and lexical reranking over public scoped Memory search."""

from __future__ import annotations

import math
import re
import unicodedata
from collections import Counter
from typing import TYPE_CHECKING

from powercontext.builtin.artifacts.memory import MemoryCitation, MemoryHit
from powercontext.builtin.runtime.models import GetMemoryEntryRequest, SearchMemoryRequest

if TYPE_CHECKING:
    from powercontext.builtin.runtime.application import ScopedMemoryApplication

_WORD = re.compile(r"[^\W_]+", re.UNICODE)
_STOP = frozenset([
    "a",
    "an",
    "the",
    "and",
    "or",
    "of",
    "in",
    "on",
    "at",
    "to",
    "for",
    "from",
    "with",
    "as",
    "is",
    "are",
    "was",
    "were",
    "be",
    "been",
    "being",
    "what",
    "which",
    "who",
    "how",
    "why",
    "when",
    "where",
    "has",
    "have",
    "had",
    "does",
    "do",
    "did",
    "can",
    "could",
    "should",
    "would",
    "will",
    "shall",
    "it",
    "its",
    "their",
    "them",
    "they",
    "this",
    "that",
    "those",
    "these",
    "there",
    "any",
    "all",
    "only",
    "also",
    "than",
    "then",
    "if",
    "not",
    "no",
    "by",
    "about",
    "into",
    "through",
    "between",
    "during",
    "per",
    "each",
    "both",
    "most",
    "such",
    "using",
    "use",
    "used",
    "show",
    "shown",
    "give",
    "answer",
    "respond",
    "response",
    "question",
    "calculate",
    "calculated",
    "define",
    "assuming",
    "perspective",
    "investment",
    "analyst",
    "rely",
    "relying",
    "details",
    "directly",
    "explicitly",
    "outlined",
    "unadjusted",
    "quantity",
    "amount",
    "reported",
    "reporting",
    "state",
    "million",
    "millions",
    "billion",
    "billions",
    "usd",
    "dollar",
    "dollars",
    "fiscal",
    "fy",
    "year",
    "years",
    "primarily",
    "materially",
    "important",
    "please",
    "following",
    "total",
])
# Financial vocabulary, independent of any company, question, document or evidence label.
_CONCEPTS = (
    (
        {"geograph", "countr", "international", "region", "market"},
        ("geographic segments", "countries markets", "international operations", "divisions businesses"),
    ),
    (
        {"legal", "litigat", "lawsuit", "battle", "proceed"},
        ("legal proceedings", "litigation contingencies", "claims lawsuits"),
    ),
    ({"restructur", "reorganiz"}, ("restructuring charges", "income earnings")),
    (
        {"ebitda", "depreciat", "amortiz", "d&a"},
        ("depreciation amortization", "operating income", "cash flows", "net revenue"),
    ),
    ({"capex", "capital", "expenditur"}, ("capital expenditures", "property equipment", "cash flows")),
    ({"income", "profit", "earning", "margin", "p&l"}, ("consolidated income", "operating profit", "net revenues")),
    ({"cash", "liquid", "cashflow"}, ("cash flows", "operating activities", "financing activities")),
    ({"revenue", "sale", "turnover"}, ("net revenue", "net sales")),
    ({"debt", "borrow", "leverage"}, ("long term debt", "short term borrowings", "balance sheet")),
    ({"asset", "liabil", "equity", "balance", "ratio"}, ("balance sheet", "assets liabilities")),
    ({"dividend", "repurchase", "buyback"}, ("dividends repurchases", "shareholders equity")),
    ({"tax", "taxat"}, ("income taxes", "effective rate")),
    ({"pension", "retire", "benefit"}, ("pension retirement", "benefit obligations")),
    ({"inventor", "receivable", "payable", "working"}, ("working capital", "inventories receivables")),
    ({"goodwill", "impair"}, ("goodwill impairment", "intangible assets")),
    ({"research", "develop"}, ("research development",)),
    ({"acquisit", "merger"}, ("acquisitions combinations", "purchase consideration")),
    ({"lease", "rent"}, ("operating leases", "lease liabilities")),
    ({"segment", "division"}, ("reportable segments", "divisions businesses")),
)


_STATEMENTS = (
    (
        {"legal", "litigat", "lawsuit", "battle", "proceed"},
        re.compile(r"\b(?:legal proceedings|litigation and contingencies)\b"),
    ),
    (
        {"geograph", "countr", "international", "region", "market"},
        re.compile(
            r"\b(?:business overview|our (?:operations|divisions)|geographic(?:al)? (?:information|areas|segments)|international operations)\b"
        ),
    ),
    (
        {"income", "profit", "earning", "margin", "revenue", "sale", "ebitda", "restructur"},
        re.compile(r"\b(?:consolidated )?(?:statements? of (?:income|earnings|operations)|income statements?)\b"),
    ),
    (
        {"cash", "capex", "ebitda", "depreciat", "amortiz"},
        re.compile(r"\b(?:consolidated )?(?:statements? of cash flows|cash flow statements?)\b"),
    ),
    (
        {"asset", "liabil", "equity", "balance", "debt", "ratio", "working"},
        re.compile(r"\b(?:consolidated )?(?:balance sheets?|statements? of financial position)\b"),
    ),
)


def _terms(value: str) -> tuple[str, ...]:
    value = unicodedata.normalize("NFKC", value).casefold()
    value = re.sub(r"\bfy\s*(\d{4})\b", r"\1", value)
    return tuple(_WORD.findall(value))


def _stem(term: str) -> str:
    for suffix in ("ation", "ments", "ment", "ies", "ing", "es", "s"):
        if len(term) > len(suffix) + 3 and term.endswith(suffix):
            return term[: -len(suffix)] + ("y" if suffix == "ies" else "")
    return term


def _queries(question: str) -> tuple[tuple[str, ...], tuple[str, ...]]:
    tokens = tuple(dict.fromkeys(term for term in _terms(question) if term not in _STOP and len(term) > 1))
    phrases = tuple(
        dict.fromkeys(
            phrase
            for triggers, expansions in _CONCEPTS
            if any(any(term.startswith(trigger) for trigger in triggers) for term in tokens)
            for phrase in expansions
        )
    )
    queries = [" ".join(tokens[:16])]
    queries.extend(phrases)
    # Short queries bypass a long question's lexical coverage floor, which would
    # otherwise reject pages supporting just one part of a financial calculation.
    queries.extend(term for term in tokens if not term.isdigit())
    return tuple(dict.fromkeys(query for query in queries if query))[:24], phrases


def _company_matches(document_id: str, question: str) -> bool:
    label = re.sub(r"(?:19|20)\d{2}|10[kq]|20f|annual|report", "", document_id.casefold())
    label = "".join(character for character in label if character.isalnum())
    question = "".join(character for character in question.casefold() if character.isalnum())
    return len(label) > 2 and label in question


def _ranking(hits: tuple[MemoryHit, ...], question: str, phrases: tuple[str, ...]) -> tuple[MemoryHit, ...]:
    if not hits:
        return ()
    documents = [hit.text.partition("\n") for hit in hits]
    bodies = [body if separator else label for label, separator, body in documents]
    counts = [Counter(_stem(term) for term in _terms(body)) for body in bodies]
    lengths = [sum(count.values()) for count in counts]
    average = sum(lengths) / len(lengths) or 1
    wanted = {_stem(term): 1.0 for term in _terms(question) if term not in _STOP and len(term) > 1}
    for phrase in phrases:
        for term in _terms(phrase):
            wanted.setdefault(_stem(term), 0.45)
    frequencies = Counter(term for count in counts for term in count)
    years = re.findall(r"(?:19|20)\d{2}", question)
    company_found = any(_company_matches(label, question) for label, _, _ in documents)
    query_terms = _terms(question)
    headings = tuple(
        pattern
        for triggers, pattern in _STATEMENTS
        if any(any(term.startswith(trigger) for trigger in triggers) for term in query_terms)
    )

    def score(index: int) -> tuple[float, str, str, str]:
        count = counts[index]
        normalization = 1.2 * (0.4 + 0.6 * lengths[index] / average)
        value = sum(
            weight
            * math.log1p((len(hits) - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
            * (2.2 * count[term])
            / (count[term] + normalization)
            for term, weight in sorted(wanted.items())
            if count[term]
        )
        normalized_body = " ".join(_terms(bodies[index]))
        value += sum(1.5 for phrase in phrases if phrase in normalized_body)
        value += sum(4.0 for heading in headings if heading.search(normalized_body[:1200]))
        label = documents[index][0]
        if company_found and not _company_matches(label, question):
            value *= 0.05
        if years:
            value *= 1.25 if years[0] in normalized_body else 0.8
            label_years = re.findall(r"(?:19|20)\d{2}", label)
            if label_years and label_years[0] != years[0]:
                value *= 0.7
        # Native fusion rank contributes only a small, stable tie-breaking prior.
        value += 0.1 / (index + 1)
        hit = hits[index]
        return -value, hit.memory_ref.artifact_id, hit.entry_id, hit.entry_version_id

    return tuple(hits[index] for index in sorted(range(len(hits)), key=score))


async def search_pdf_pages(
    memory: ScopedMemoryApplication,
    question: str,
    limit: int = 10,
) -> tuple[MemoryCitation, ...]:
    """Retrieve distinct captured PDF pages using only scoped public Memory APIs.

    Candidate work is bounded by 24 lexical requests, each returning at most
    160 entries. Ranking reads returned text, and citations are verified through
    ``memory.get``; no private storage, model or process-global cache is used.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("PDF search limit must be a positive integer")  # noqa: TRY003
    if not isinstance(question, str) or not question.strip():
        raise ValueError("PDF search question must not be empty or blank")  # noqa: TRY003
    queries, phrases = _queries(question)
    candidates: dict[tuple[str, int, str, str], MemoryHit] = {}
    for query in queries:
        result = await memory.search(SearchMemoryRequest(query=query, mode="fts", limit=min(160, max(80, limit * 6))))
        for hit in result.hits:
            identity = (hit.memory_ref.artifact_id, hit.memory_ref.revision, hit.entry_id, hit.entry_version_id)
            candidates.setdefault(identity, hit)
    citations = []
    seen_pages: set[str] = set()
    for hit in _ranking(tuple(candidates.values()), question, phrases):
        citation = MemoryCitation(
            memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
        )
        entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
        if len(entry.sources) != 1 or entry.sources[0].source_type != "pdf-page":
            continue
        page_id = entry.sources[0].source_id
        if page_id in seen_pages:
            continue
        seen_pages.add(page_id)
        citations.append(citation)
        if len(citations) == limit:
            break
    return tuple(citations)

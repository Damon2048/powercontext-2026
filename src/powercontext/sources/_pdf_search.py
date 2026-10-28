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
from dataclasses import dataclass
from typing import TYPE_CHECKING

from powercontext.builtin.artifacts.memory import MemoryCitation, MemoryHit
from powercontext.builtin.runtime.models import GetMemoryEntryRequest, SearchMemoryRequest

if TYPE_CHECKING:
    from powercontext.builtin.runtime.application import ScopedMemoryApplication
    from powercontext.builtin.runtime.models import MemoryEntriesPage, MemoryEntryRecord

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
    "ongoing",
    "include",
    "including",
    "within",
    "based",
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
        re.compile(r"\b(?:legal proceedings|legal matters|litigation and contingencies)\b"),
    ),
    (
        {"geograph", "countr", "international", "region", "market"},
        re.compile(
            r"\b(?:business overview|our (?:operations|divisions)|company overview|geographic(?:al)? (?:information|areas|segments)|international operations)\b"
        ),
    ),
    (
        {"income", "profit", "earning", "margin", "revenue", "sale", "ebitda", "restructur"},
        re.compile(
            r"\b(?:consolidated )?(?:statements? of (?:consolidated )?(?:income|earnings|operations)|income statements?)\b"
        ),
    ),
    (
        {"cash", "capex", "ebitda", "depreciat", "amortiz"},
        re.compile(r"\b(?:consolidated )?(?:statements? of (?:consolidated )?cash flows|cash flow statements?)\b"),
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
    # Inflections are query/ranking normalization only; never rewrite page text.
    aliases = {
        "geographies": "geograph",
        "geography": "geograph",
        "geographical": "geograph",
        "geographic": "geograph",
        "countries": "country",
        "revenues": "revenue",
        "operations": "operat",
        "operating": "operat",
        "operates": "operat",
        "earnings": "earning",
        "expenses": "expense",
        "liabilities": "liability",
    }
    if term in aliases:
        return aliases[term]
    if term.endswith("s") and not term.endswith(("ss", "us")) and len(term) > 4:
        term = term[:-1]
    for suffix in ("ation", "ment", "ing", "ed"):
        if len(term) > len(suffix) + 3 and term.endswith(suffix):
            return term[: -len(suffix)]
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
    label = re.sub(r"(?:19|20)\d{2}|10[ _-]?[kq]|20[ _-]?f", " ", document_id.casefold())
    words = tuple(
        term
        for term in _terms(label)
        if term
        not in {
            "annual",
            "report",
            "inc",
            "incorporated",
            "corp",
            "corporation",
            "plc",
            "company",
            "ltd",
            "limited",
            "form",
        }
    )
    normalized = "".join(words)
    query = "".join(_terms(question))
    return bool(normalized) and (normalized in _terms(question) if len(normalized) < 4 else normalized in query)


@dataclass(frozen=True)
class _PageScore:
    hit: MemoryHit
    score: float
    facets: tuple[float, ...]


_REGION = re.compile(
    r"\b(?:north america|south america|latin america|europe|asia|africa|middle east|"
    r"australia|pacific|united states|canada|china|india)\b"
)


def _is_contents_page(body: str) -> bool:
    # Running "Table of Contents" links and several inline Item references are
    # common on real content pages. Navigation entries need a trailing page number.
    entries = re.findall(
        r"(?im)^\s*(?:item\s+\d|(?:consolidated\s+)?(?:statement|balance))"
        r"[^\n]{2,160}\s\d{1,4}\s*$",
        body,
    )
    return len(entries) >= 5


def _heading_scores(body: str, headings: tuple[re.Pattern[str], ...], toc: bool) -> tuple[float, ...]:
    if toc:
        return (0.0,) * len(headings)
    lines = [" ".join(_terms(line)) for line in body.splitlines() if 0 < len(line.strip()) <= 110]
    # Distinguish a section heading from a passing cross-reference. Preserve line
    # boundaries for this decision, rather than searching a flattened whole page.
    lines = [line for line in lines if not re.search(r"\b(?:see|refer|discussed|included)\b", line)]
    normalized = " ".join(_terms(body))
    return tuple(
        12.0 if any(pattern.search(line) for line in lines) else 0.5 if pattern.search(normalized) else 0.0
        for pattern in headings
    )


def _geographic_score(body: str) -> float:
    regions = len(set(_REGION.findall(body)))
    score = min(regions, 7) * 0.8
    if regions >= 2 and re.search(r"\b(?:our (?:operations|divisions)|reportable segments|company overview)\b", body):
        score += 5.0
    return score


def _rank_pages(hits: tuple[MemoryHit, ...], question: str, phrases: tuple[str, ...]) -> tuple[MemoryHit, ...]:
    if not hits:
        return ()
    documents = [hit.text.partition("\n") for hit in hits]
    bodies = [body if separator else label for label, separator, body in documents]
    tokens = [_terms(body) for body in bodies]
    counts = [Counter(_stem(term) for term in terms) for terms in tokens]
    lengths = [sum(count.values()) for count in counts]
    average = sum(lengths) / len(lengths) or 1
    query_terms = _terms(question)
    companies = {term for label, _, _ in documents if _company_matches(label, question) for term in _terms(label)}
    wanted = {
        _stem(term): 1.0
        for term in query_terms
        if term not in _STOP and term not in companies and not term.isdigit() and len(term) > 1
    }
    original = set(wanted)
    for phrase in phrases:
        for term in _terms(phrase):
            wanted.setdefault(_stem(term), 0.35)
    frequencies = Counter(term for count in counts for term in count)
    years = set(re.findall(r"(?:19|20)\d{2}", question))
    headings = tuple(
        pattern
        for triggers, pattern in _STATEMENTS
        if any(any(term.startswith(trigger) for trigger in triggers) for term in query_terms)
    )
    geography = any(term.startswith(("geograph", "countr", "region")) for term in query_terms)
    scores = []
    for index, hit in enumerate(hits):
        count = counts[index]
        normalization = 1.2 * (0.4 + 0.6 * lengths[index] / average)
        # Corpus statistics exclude the repeated document label and years: every
        # page of an annual report carries these, so they are not evidence terms.
        lexical = sum(
            weight
            * math.log1p((len(hits) - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
            * (2.2 * count[term])
            / (count[term] + normalization)
            for term, weight in sorted(wanted.items())
            if count[term]
        )
        normalized_body = " ".join(tokens[index])
        # Evaluate passage-local coverage so a short evidence paragraph is not
        # buried by a long page repeating disconnected keywords.
        words = tuple(_stem(term) for term in tokens[index])
        passage = max(
            (len(original.intersection(words[start : start + 100])) for start in range(0, len(words), 50)), default=0
        )
        value = lexical + 0.6 * passage
        value += sum(1.2 for phrase in phrases if phrase in normalized_body)
        # Headings can occur after another section on the same physical page.
        # A table of contents mentions many headings but provides no evidence.
        toc = _is_contents_page(bodies[index])
        facets = _heading_scores(bodies[index], headings, toc)
        value += max(facets, default=0.0)
        value += _geographic_score(normalized_body) if geography else 0.0
        if toc:
            value *= 0.25
        if years and years.intersection(tokens[index]):
            value *= 1.1
        # No lexical or expanded evidence means the page cannot answer this query.
        if not lexical and not any(facets):
            continue
        scores.append(_PageScore(hit, value, facets))
    scores.sort(
        key=lambda item: (-item.score, item.hit.memory_ref.artifact_id, item.hit.entry_id, item.hit.entry_version_id)
    )
    # Preserve supporting statements for multi-part calculations rather than
    # letting one repeated component monopolize every returned slot.
    anchors = []
    for facet in range(len(headings)):
        supported = sorted(
            (item for item in scores if item.facets[facet] >= 10),
            key=lambda item: (-item.facets[facet], -item.score, item.hit.entry_id),
        )
        anchors.extend(supported[:2])
    ordered = anchors + scores
    unique = {}
    for item in ordered:
        hit = item.hit
        unique.setdefault(
            (hit.memory_ref.artifact_id, hit.memory_ref.revision, hit.entry_id, hit.entry_version_id), hit
        )
    return tuple(unique.values())


def _citation_key(citation: MemoryCitation) -> tuple[str, int, str, str]:
    return (citation.memory_ref.artifact_id, citation.memory_ref.revision, citation.entry_id, citation.entry_version_id)


async def search_pdf_pages(
    memory: ScopedMemoryApplication,
    question: str,
    limit: int = 10,
) -> tuple[MemoryCitation, ...]:
    """Search the current scoped PDF pages and verify exact, distinct citations.

    Discover document labels and the complete candidate budget through public
    ``memory.list``. Each document is then retrieved through ``memory.search``.
    This costs a scope inventory read and one search per selected document, plus
    at most 24 fallback lexical queries and exact reads of returned citations.
    There is no fixed top-k cutoff before page ranking and no process cache.
    """
    if type(limit) is not int or limit < 1:
        raise ValueError("PDF search limit must be a positive integer")  # noqa: TRY003
    if not isinstance(question, str) or not question.strip():
        raise ValueError("PDF search question must not be empty or blank")  # noqa: TRY003
    inventory = await memory.list()
    pages = {
        _citation_key(record.citation): record
        for record in inventory.entries
        if len(record.entry.sources) == 1 and record.entry.sources[0].source_type == "pdf-page"
    }
    if not pages:
        return ()
    queries, phrases = _queries(question)
    candidates = await _document_candidates(memory, inventory, pages, question, queries)
    citations = []
    seen_pages: set[str] = set()
    for hit in _rank_pages(candidates, question, phrases):
        citation = MemoryCitation(
            memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
        )
        entry = (await memory.get(GetMemoryEntryRequest(citation=citation))).entry
        if len(entry.sources) != 1 or entry.sources[0].source_type != "pdf-page":
            continue
        page_id = entry.sources[0].source_id
        if page_id not in seen_pages:
            seen_pages.add(page_id)
            citations.append(citation)
        if len(citations) == limit:
            break
    return tuple(citations)


async def _document_candidates(
    memory: ScopedMemoryApplication,
    inventory: MemoryEntriesPage,
    pages: dict[tuple[str, int, str, str], MemoryEntryRecord],
    question: str,
    queries: tuple[str, ...],
) -> tuple[MemoryHit, ...]:
    labels = tuple(sorted({record.entry.text.partition("\n")[0] for record in pages.values()}))
    matching = tuple(label for label in labels if _company_matches(label, question))
    selected = set(matching or labels)
    # The Source text projection includes its document label on every page.
    # Searching that label with the full scope budget avoids missing pages just
    # because several reports share a keyword or hundreds of exhibits repeat it.
    candidates: dict[tuple[str, int, str, str], MemoryHit] = {}
    for query in (*sorted(selected), *queries):
        result = await memory.search(SearchMemoryRequest(query=query, mode="fts", limit=len(inventory.entries)))
        for hit in result.hits:
            citation = MemoryCitation(
                memory_ref=hit.memory_ref, entry_id=hit.entry_id, entry_version_id=hit.entry_version_id
            )
            record = pages.get(_citation_key(citation))
            if record is not None and record.entry.text.partition("\n")[0] in selected:
                candidates.setdefault(_citation_key(citation), hit)
        if len(candidates) == sum(record.entry.text.partition("\n")[0] in selected for record in pages.values()):
            break
    return tuple(candidates.values())

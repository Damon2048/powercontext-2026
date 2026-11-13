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
from weakref import WeakKeyDictionary

from powercontext.artifacts.models import MemoryCitation

if TYPE_CHECKING:
    from powercontext.artifacts import ArtifactRef
    from powercontext.builtin.artifacts.memory.models import MemoryHit
    from powercontext.builtin.runtime.application import ScopedMemoryApplication
    from powercontext.builtin.runtime.models import MemoryEntriesPage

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
    "analyst",
    "rely",
    "relying",
    "details",
    "directly",
    "explicitly",
    "outlined",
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


# Accounting identities describe evidence needs, not computed answers. Keep
# independent inputs separate so repeated pages for one input cannot crowd out
# the other statement required to establish a derived metric.
_METRIC_INPUTS = (
    (
        r"\b(?:current ratio|working capital)\b",
        (
            ("current assets",),
            ("current liabilities",),
        ),
    ),
    (
        r"\bquick ratio\b",
        (
            ("cash equivalents",),
            ("receivables", "accounts receivable"),
            ("current liabilities",),
        ),
    ),
    (
        r"\bfree cash flows?\b",
        (
            ("cash provided by operating activities", "net cash from operating activities"),
            ("capital expenditures", "purchases of property", "additions to property"),
        ),
    ),
    (
        r"\bebitda\b",
        (
            ("operating income", "operating profit"),
            ("depreciation", "amortization"),
        ),
    ),
    (
        r"\bcash conversion cycle\b",
        (
            ("inventory", "inventories"),
            ("receivables", "accounts receivable"),
            ("payables", "accounts payable"),
            ("cost of sales", "cost of goods sold", "cost of revenue"),
            ("revenue", "net sales"),
        ),
    ),
    (
        r"\b(?:return on assets|roa)\b",
        (
            ("net income", "net earnings"),
            ("total assets",),
        ),
    ),
    (
        r"\b(?:return on equity|roe)\b",
        (
            ("net income", "net earnings"),
            ("shareholders equity", "stockholders equity"),
        ),
    ),
    (
        r"\bgross margin\b",
        (
            ("revenue", "net sales"),
            ("cost of sales", "cost of goods sold", "cost of revenue"),
        ),
    ),
)


def _metric_inputs(question: str) -> tuple[tuple[str, ...], ...]:
    return tuple(
        dict.fromkeys(
            group
            for pattern, groups in _METRIC_INPUTS
            if re.search(pattern, question, re.IGNORECASE)
            for group in groups
        )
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
    # Expand before tokenization; punctuation otherwise destroys these concepts.
    value = re.sub(r"\bd\s*&\s*a\b", "depreciation and amortization", value)
    value = re.sub(r"\bp\s*&\s*l\b", "income statement", value)
    value = re.sub(r"\bcapex\b", "capital expenditures", value)
    return tuple(_WORD.findall(value))


def _question_terms(question: str) -> tuple[str, ...]:
    # The profession is prompt context; investment itself remains a finance topic.
    return _terms(re.sub(r"\binvestment\s+analysts?\b", " ", question, flags=re.IGNORECASE))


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


def _query_phrases(question: str) -> tuple[str, ...]:
    tokens = tuple(dict.fromkeys(term for term in _question_terms(question) if term not in _STOP and len(term) > 1))
    phrases = tuple(
        dict.fromkeys(
            phrase
            for triggers, expansions in _CONCEPTS
            if any(any(term.startswith(trigger) for trigger in triggers) for term in tokens)
            for phrase in expansions
        )
    )
    return tuple(dict.fromkeys((*phrases, *(phrase for group in _metric_inputs(question) for phrase in group))))


_ISSUER_SUFFIXES = frozenset({"inc", "incorporated", "corp", "corporation", "plc", "company", "ltd", "limited"})
_DOCUMENT_WORDS = frozenset({
    "annual",
    "report",
    "reports",
    "form",
    "filing",
    "document",
    "source",
    "opaque",
    "file",
    "id",
    "doc",
    "pdf",
    "record",
    "exhibit",
    "exhibits",
    "appendix",
    "appendices",
    "attachment",
    "attachments",
    "annex",
    "annexes",
    "addendum",
    "supplement",
    "supplemental",
})
_ISSUER_NOISE = frozenset({
    "annual",
    "report",
    "reports",
    "form",
    "business",
    "overview",
    "management",
    "financial",
    "statement",
    "statements",
    "information",
    "notes",
    "table",
    "contents",
    "consolidated",
    "quarterly",
    "fiscal",
    "year",
    *(_stem(term) for _triggers, expansions in _CONCEPTS for phrase in expansions for term in _terms(phrase)),
})
_FINANCIAL_INITIALS = frozenset({
    "usd",
    "eur",
    "gbp",
    "fy",
    "gaap",
    "ifrs",
    "ebit",
    "ebitda",
    "eps",
    "roa",
    "roe",
    "roic",
    "cogs",
    "fcf",
    "cfo",
    "ceo",
    "sec",
    "ipo",
    "esg",
})


def _issuer_words(value: str) -> tuple[str, ...]:
    label = re.sub(r"(?:19|20)\d{2}|10[ _-]?[kq]|20[ _-]?f", " ", value.casefold())
    return tuple(
        term for term in _terms(label) if term not in _ISSUER_SUFFIXES | _DOCUMENT_WORDS | _STOP and not term.isdigit()
    )


def _issuer_mentions(words: tuple[str, ...], question: str) -> tuple[tuple[int, int], ...]:
    if not words or not any(_stem(word) not in _ISSUER_NOISE and word not in _FINANCIAL_INITIALS for word in words):
        return ()
    query = _terms(question)
    name = "".join(words)
    # Joining whole tokens handles names such as PepsiCo / Pepsi Co without
    # matching an unrelated name which merely contains the same character run.
    spans = tuple(
        (start, end)
        for start in range(len(query))
        for end in range(start + 1, min(len(query), start + len(words) * 2) + 1)
        if query[start] != "and"
        and query[end - 1] != "and"
        and "".join(term for term in query[start:end] if term != "and") == name
    )
    initials = "".join(word[0] for word in words)
    if (
        len(words) > 1
        and initials not in _FINANCIAL_INITIALS
        and any(word.casefold() == initials for word in re.findall(r"\b[A-Z][A-Z0-9]{1,9}\b", question))
    ):
        spans += tuple((index, index + 1) for index, term in enumerate(query) if term == initials)
    return spans


def _company_matches(document_id: str, question: str) -> bool:
    return bool(_issuer_mentions(_issuer_words(document_id), question))


def _issuer_lines(body: str, known_issuers: set[str]) -> tuple[tuple[str, ...], ...]:
    """Read declared issuers or headings matching an already identified issuer."""
    names = []
    for line in body.splitlines()[:12]:
        line = line.strip()
        if not line or len(line) > 110:
            continue
        explicit = re.match(r"(?i)^(?:company|issuer|registrant)\s*:\s*(.+)$", line)
        if explicit:
            line = explicit[1]
        words = _issuer_words(line)
        if (
            not words
            or len(words) > 6
            or not any(term not in _STOP and _stem(term) not in _ISSUER_NOISE and not term.isdigit() for term in words)
        ):
            continue
        suffix = bool(set(_terms(line)) & _ISSUER_SUFFIXES)
        # An explicit issuer declaration can identify another company in a
        # comparison. Plain country or business headings cannot override an
        # already identified issuer, but can recover its opaque-ID filings.
        # Title case alone cannot establish an issuer: arbitrary section names
        # such as "Supply Agreements" would otherwise hide unrelated documents
        # before their actual evidence can be ranked.
        if explicit or suffix or "".join(words) in known_issuers:
            names.append(words)
    return tuple(names)


def _document_scope(documents: tuple[tuple[str, str, str], ...], question: str) -> tuple[set[str], set[str]]:
    """Resolve named issuers before spending the shared page budget."""
    names = {(label, _issuer_words(label)) for label, _separator, _body in documents}
    mentions = {(label, name): _issuer_mentions(name, question) for label, name in names}
    known = {"".join(name) for (_label, name), positions in mentions.items() if positions}
    for label, _separator, body in documents:
        for name in _issuer_lines(body, known):
            mentions[label, name] = _issuer_mentions(name, question)
    spans = {span for item in mentions.values() for span in item}
    # Aster Holdings is a whole name; its Aster prefix cannot simultaneously
    # identify a separate Aster filing. Independent mentions in a comparison
    # remain eligible. Apply this to both document IDs and body declarations.
    issuers = {
        (label, name)
        for (label, name), positions in mentions.items()
        if any(
            not any(other != span and other[0] <= span[0] and other[1] >= span[1] for other in spans)
            for span in positions
        )
    }
    matched = {label for label, _name in issuers}
    identity_terms = {term for _label, name in issuers for term in name}
    if matched:
        explicit = _report_years(question)
        years_by_label = {label: _report_years(re.sub(r"[_-]+", " ", label)) for label in matched}
        if explicit and any(explicit & years for years in years_by_label.values()):
            # A caller-owned ID can contain arbitrary digits. Only a year tied
            # to a report designation identifies a conflicting filing.
            matched = {label for label in matched if not years_by_label[label] or explicit & years_by_label[label]}
    return matched, identity_terms


@dataclass(frozen=True)
class _PageScore:
    hit: MemoryHit
    score: float
    facets: frozenset[int]
    terms: frozenset[str]


# Independently useful evidence requirements, not document- or question-specific rules.
_METRICS = (
    ("operating income", "operating profit"),
    ("net income", "net earnings", "net profit"),
    ("depreciation", "amortization"),
    ("capital expenditures", "capital expenditure", "purchases of property", "additions to property"),
    ("revenue", "revenues", "net sales", "turnover"),
    ("income tax", "income taxes", "effective tax rate"),
    ("working capital", "current assets", "current liabilities"),
    ("inventory", "inventories"),
    ("dividend", "dividends"),
    ("repurchase", "repurchases", "buyback"),
    ("pension", "retirement"),
    ("debt", "borrowings"),
    ("lease", "leases"),
    ("restructuring", "reorganization"),
)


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
    if toc or not headings:
        return (0.0,) * len(headings)
    references = re.compile(r"\b(?:see|refer|discussed|included)\b")
    lines = [" ".join(_terms(line)) if 0 < len(line.strip()) <= 110 else "" for line in body.splitlines()]
    single_lines = [line for line in lines if not references.search(line)]
    # PDF headings can wrap over several physical lines. Keep rejected lines as
    # boundaries and require a complete title, so prose fragments cannot combine
    # into a heading. A preceding cross-reference also disqualifies its continuation.
    wrapped = [
        " ".join(lines[start : start + width])
        for start in range(len(lines))
        for width in (2, 3)
        if start + width <= len(lines)
        and all(lines[start : start + width])
        and not any(references.search(line) for line in lines[max(0, start - 1) : start + width])
    ]
    normalized = " ".join(_terms(body))
    return tuple(
        12.0
        if any(pattern.search(line) for line in single_lines) or any(pattern.fullmatch(title) for title in wrapped)
        else 0.5
        if pattern.search(normalized)
        else 0.0
        for pattern in headings
    )


def _geographic_score(body: str) -> float:
    regions = len(set(_REGION.findall(body)))
    score = min(regions, 7) * 0.8
    if regions >= 2 and re.search(r"\b(?:our (?:operations|divisions)|reportable segments|company overview)\b", body):
        score += 5.0
    return score


def _bm25(
    counts: Counter[str], weights: dict[str, float], frequencies: Counter[str], size: int, average: float
) -> float:
    normalization = 1.2 * (0.4 + 0.6 * counts.total() / max(average, 1))
    return sum(
        weight
        * math.log1p((size - frequencies[term] + 0.5) / (frequencies[term] + 0.5))
        * 2.2
        * counts[term]
        / (counts[term] + normalization)
        for term, weight in weights.items()
        if counts[term]
    )


def _has_phrase(words: tuple[str, ...], phrase: str) -> bool:
    needle = " ".join(_stem(term) for term in _terms(phrase))
    return f" {needle} " in f" {' '.join(words)} "


@dataclass(frozen=True)
class _PageIndex:
    """Rebuildable lexical statistics for one exact scoped Memory head."""

    scope_id: str
    memory_ref: ArtifactRef | None
    hits: tuple[MemoryHit, ...]
    documents: tuple[tuple[str, str, str], ...]
    tokens: tuple[tuple[str, ...], ...]
    words: tuple[tuple[str, ...], ...]
    counts: tuple[Counter[str], ...]
    raw_counts: tuple[Counter[str], ...]
    passages: tuple[tuple[Counter[str], ...], ...]
    frequencies: Counter[str]
    raw_frequencies: Counter[str]
    term_count: int
    text_bytes: int

    @classmethod
    def build(cls, scope_id: str, inventory: MemoryEntriesPage) -> _PageIndex:
        from powercontext.builtin.artifacts.memory.models import MemoryHit

        # Public list records carry genuine revision and entry-version identities.
        # FTS admission must not remove a page before offline normalization can
        # match it (including documents whose identifiers contain no index terms).
        by_page: dict[str, MemoryHit] = {}
        for record in inventory.entries:
            entry = record.entry
            if len(entry.sources) != 1 or entry.sources[0].source_type != "pdf-page":
                continue
            hit = MemoryHit(
                memory_ref=record.memory_ref,
                entry_id=entry.entry_id,
                entry_version_id=entry.entry_version_id,
                text=entry.text,
                score=0.0,
                matched_by=(),
            )
            source_id = entry.sources[0].source_id
            previous = by_page.get(source_id)
            if previous is None or (len(hit.text), hit.text, hit.entry_id) < (
                len(previous.text),
                previous.text,
                previous.entry_id,
            ):
                by_page[source_id] = hit
        hits = tuple(by_page.values())
        documents = tuple(hit.text.partition("\n") for hit in hits)
        tokens = tuple(_terms(body) if separator else () for _label, separator, body in documents)
        words = tuple(tuple(_stem(term) for term in terms) for terms in tokens)
        counts = tuple(Counter(terms) for terms in words)
        raw_counts = tuple(Counter(terms) for terms in tokens)
        passages = tuple(
            tuple(Counter(set(terms[start : start + 100])) for start in range(0, len(terms), 50)) for terms in words
        )
        return cls(
            scope_id,
            inventory.memory_ref,
            hits,
            documents,
            tokens,
            words,
            counts,
            raw_counts,
            passages,
            Counter(term for count in counts for term in count),
            Counter(term for count in raw_counts for term in count),
            sum(count.total() for count in counts),
            sum(len(hit.text.encode("utf-8")) for hit in hits),
        )


# Weak keys do not keep a Runtime alive. Bound both scope count and retained
# token occurrences and stored text bytes; oversized corpora are not cached.
_PAGE_INDEXES: WeakKeyDictionary[ScopedMemoryApplication, _PageIndex] = WeakKeyDictionary()
_CACHED_TERM_LIMIT = 500_000
_CACHED_TEXT_BYTES = 16 * 1024 * 1024


def _cache_index(memory: ScopedMemoryApplication, index: _PageIndex) -> None:
    _PAGE_INDEXES.pop(memory, None)
    if index.term_count > _CACHED_TERM_LIMIT or index.text_bytes > _CACHED_TEXT_BYTES:
        return
    while _PAGE_INDEXES and (
        len(_PAGE_INDEXES) >= 4
        or sum(item.term_count for item in _PAGE_INDEXES.values()) + index.term_count > _CACHED_TERM_LIMIT
        or sum(item.text_bytes for item in _PAGE_INDEXES.values()) + index.text_bytes > _CACHED_TEXT_BYTES
    ):
        del _PAGE_INDEXES[next(iter(_PAGE_INDEXES))]
    _PAGE_INDEXES[memory] = index


def _rank_pages(corpus: _PageIndex, question: str, phrases: tuple[str, ...], limit: int) -> tuple[MemoryHit, ...]:
    hits, documents, tokens, words = corpus.hits, corpus.documents, corpus.tokens, corpus.words
    if not hits:
        return ()
    bodies = [body if separator else "" for _label, separator, body in documents]
    counts, raw_counts = corpus.counts, corpus.raw_counts
    query_terms = _question_terms(question)
    eligible, companies = _document_scope(documents, question)
    active = tuple(
        index for index, (label, _separator, _body) in enumerate(documents) if not eligible or label in eligible
    )
    size = len(active)
    # Identity is resolved before lexical statistics and channel normalization:
    # another issuer's repeated terms cannot dilute evidence in this filing.
    average = corpus.term_count / size if size == len(hits) else sum(counts[index].total() for index in active) / size
    original = {
        term: 1.0
        for term in query_terms
        if term not in _STOP and (term.isdigit() or (term not in companies and len(term) > 1))
    }
    wanted = {_stem(term): weight for term, weight in original.items()}
    for phrase in phrases:
        for term in _terms(phrase):
            if term not in _STOP:
                wanted.setdefault(_stem(term), 0.25)
    # Numbers can identify maturities, durations or amounts rather than filings.
    # They refine topic evidence; a shared year alone must not admit a page for
    # an otherwise unmatched subject. Purely numeric queries remain searchable.
    topic_terms = tuple(term for term in wanted if not term.isdigit())
    frequencies = (
        corpus.frequencies if size == len(hits) else Counter(term for index in active for term in counts[index])
    )
    raw_frequencies = (
        corpus.raw_frequencies if size == len(hits) else Counter(term for index in active for term in raw_counts[index])
    )
    years = set(re.findall(r"(?:19|20)\d{2}", question))
    document_weights = {
        label: _document_weight(label, question, years) for label in {document[0] for document in documents}
    }
    headings = tuple(
        pattern
        for triggers, pattern in _STATEMENTS
        if any(any(term.startswith(trigger) for trigger in triggers) for term in query_terms)
    )
    geography = any(term.startswith(("geograph", "countr", "region")) for term in query_terms)
    question_words = tuple(_stem(term) for term in query_terms)
    explicit_metrics = tuple(
        group for group in _METRICS if any(_has_phrase(question_words, phrase) for phrase in group)
    )
    inputs = _metric_inputs(question)
    metrics = (*explicit_metrics, *inputs)
    channels = []
    facets = []
    for index in active:
        body = bodies[index]
        lexical = _bm25(counts[index], wanted, frequencies, size, average)
        exact = _bm25(raw_counts[index], original, raw_frequencies, size, average)
        # Sliding passages preserve short evidence in a long physical page. Their
        # statistics use the same page corpus, so scores remain comparable.
        passage = max(
            (_bm25(passage, wanted, frequencies, size, 100) for passage in corpus.passages[index]),
            default=0.0,
        )
        toc = _is_contents_page(body)
        title = max(_heading_scores(body, headings, toc), default=0.0) / 12
        title += _geographic_score(" ".join(tokens[index])) / 12 if geography else 0
        phrase_score = sum(_has_phrase(words[index], phrase) for phrase in phrases)
        channels.append((lexical, exact, passage, phrase_score, min(title, 1.0)))
        facets.append(
            frozenset(
                i for i, group in enumerate(metrics) if any(_has_phrase(words[index], phrase) for phrase in group)
            )
        )
    # Ubiquitous boilerplate has near-zero IDF. Do not magnify that weak
    # evidence to a full-strength channel merely because it is the maximum.
    maxima = [max(1.0, max(channel[i] for channel in channels)) for i in range(5)]
    scores = []
    for position, index in enumerate(active):
        hit = hits[index]
        channel = channels[position]
        if not channel[0] and not channel[4]:
            continue
        if topic_terms and not channel[4] and not any(counts[index][term] for term in topic_terms):
            continue
        # Normalize independent signals instead of allowing a heading constant to
        # dominate lexical evidence. No heading receives unconditional admission.
        value = sum(
            weight * score / maximum
            for weight, score, maximum in zip((1.0, 0.7, 1.2, 0.3, 1.2), channel, maxima, strict=True)
        )
        value *= document_weights[documents[index][0]]
        if _is_contents_page(bodies[index]):
            value *= 0.25
        scores.append(_PageScore(hit, value, facets[position], frozenset(words[index])))
    return _cover_evidence(scores, limit, frozenset(range(len(explicit_metrics), len(metrics))))


def _report_years(question: str) -> set[str]:
    year = r"(?:19|20)\d{2}"
    sequence = rf"{year}(?:\s*(?:,|and|or|to|through|-)\s*{year})*"
    report = r"(?:(?:form\s+)?(?:10[ -]?[kq]|20[ -]?f)|annual reports?|quarterly reports?)"
    patterns = (
        rf"\b(?:fy\s*|fiscal\s+year\s+)?({sequence})\s+{report}\b",
        rf"\b{report}\s+(?:for\s+)?(?:the\s+)?(?:(?:fiscal\s+)?years?\s+|fy\s*)?({sequence})\b",
    )
    return {
        value
        for pattern in patterns
        for match in re.finditer(pattern, question, re.IGNORECASE)
        for value in re.findall(year, match[1])
    }


def _document_weight(label: str, question: str, years: set[str]) -> float:
    """Use document metadata as a prior, never an irreversible candidate filter."""
    weight = 1.6 if _company_matches(label, question) else 1.0
    report_years = _report_years(re.sub(r"[_-]+", " ", label))
    explicit = _report_years(question)
    fiscal = set(re.findall(r"\b(?:fy\s*|fiscal\s+year\s+)((?:19|20)\d{2})\b", question, re.IGNORECASE))
    # Maturity dates and comparison periods do not identify the filing. Prefer
    # an explicit report year; a metric period supplies only a weaker prior.
    preferred = explicit or fiscal or (years if len(years) == 1 else set())
    if preferred and report_years:
        if explicit:
            weight *= 1.2 if preferred & report_years else 0.75
        else:
            weight *= 1.1 if preferred & report_years else 0.95
    return weight


def _cover_evidence(scores: list[_PageScore], limit: int, required: frozenset[int]) -> tuple[MemoryHit, ...]:
    """Spend a bounded page budget on relevance and additional evidence needs."""
    scores.sort(key=lambda item: (-item.score, item.hit.text, item.hit.entry_id))
    selected: list[_PageScore] = []
    covered: set[int] = set()
    if scores:
        first = scores.pop(0)
        selected.append(first)
        covered.update(first.facets)
    # Keep the main intent first, then cover still-missing accounting inputs.
    # Only real matching pages qualify; missing evidence is never fabricated.
    for facet in sorted(required):
        if len(selected) >= limit:
            break
        if facet in covered:
            continue
        best = next((item for item in scores if facet in item.facets), None)
        if best is not None:
            scores.remove(best)
            selected.append(best)
            covered.update(best.facets)
    similarities = [0.0] * len(scores)
    compared = 0
    while scores and len(selected) < limit:
        # Only newly selected pages can increase a candidate's redundancy.
        # Reuse the maximum instead of repeating every earlier set comparison.
        for prior in selected[compared:]:
            for index, item in enumerate(scores):
                overlap = len(item.terms & prior.terms)
                similarity = overlap / max(1, len(item.terms) + len(prior.terms) - overlap)
                similarities[index] = max(similarities[index], similarity)
        compared = len(selected)

        def utility(index: int) -> float:
            item = scores[index]
            novelty = len(item.facets - covered) / max(1, len(item.facets))
            return item.score * (1 + 0.35 * novelty) * (1 - 0.3 * similarities[index])

        best_index = max(range(len(scores)), key=utility)
        best = scores.pop(best_index)
        similarities.pop(best_index)
        selected.append(best)
        covered.update(best.facets)
    return tuple(item.hit for item in selected)


async def search_pdf_pages(
    memory: ScopedMemoryApplication,
    question: str,
    limit: int = 10,
) -> tuple[MemoryCitation, ...]:
    """Search the current scoped PDF pages and verify exact, distinct citations.

    Public ``memory.search`` reads the current head; ``memory.list`` supplies all
    active page records without an FTS admission cutoff. A bounded weak cache
    reuses lexical statistics only for the same scoped Memory revision. Returned
    citations always retain their stored identities and undergo exact readback.
    """
    from powercontext.builtin.runtime.models import GetMemoryEntryRequest, SearchMemoryRequest

    if type(limit) is not int or limit < 1:
        raise ValueError("PDF search limit must be a positive integer")  # noqa: TRY003
    if not isinstance(question, str) or not question.strip():
        raise ValueError("PDF search question must not be empty or blank")  # noqa: TRY003
    current = await memory.search(SearchMemoryRequest(query=question, mode="fts", limit=1))
    index = _PAGE_INDEXES.get(memory)
    if index is None or index.scope_id != memory.scope_id or index.memory_ref != current.memory_ref:
        inventory = await memory.list()
        index = _PageIndex.build(memory.scope_id, inventory)
        _cache_index(memory, index)
    phrases = _query_phrases(question)
    citations = []
    seen_pages: set[str] = set()
    for hit in _rank_pages(index, question, phrases, limit):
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

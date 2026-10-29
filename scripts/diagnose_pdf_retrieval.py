# Copyright (c) 2026 OceanBase.
# Licensed under the Apache License, Version 2.0 (the "License");
# you may not use this file except in compliance with the License.
# You may obtain a copy of the License at http://www.apache.org/licenses/LICENSE-2.0
# Unless required by applicable law or agreed to in writing, software distributed
# under the License is distributed on an "AS IS" BASIS, WITHOUT WARRANTIES OR
# CONDITIONS OF ANY KIND, either express or implied. See the License for the
# specific language governing permissions and limitations under the License.

"""Audit original PDFs and persisted retrieval without reading answer labels.

Input: a JSON object with a ``cases`` array. Each case contains ``document_id``,
``file`` (relative to that JSON file), and ``questions`` (objects with ``question``).
Only those input fields are consumed. Output is diagnostic evidence, not a claim
about official parsing quality or Recall@20.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
from pathlib import Path
from tempfile import TemporaryDirectory
from time import perf_counter
from typing import Any

import pypdf

from powercontext.builtin.artifacts.memory import MemoryCandidateRequest, MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import (
    BuiltinConfig,
    GetMemoryEntryRequest,
    SubmitSourceObservation,
    open_builtin_runtime,
)
from powercontext.builtin.scope import ScopeDraft
from powercontext.sources import (
    SourceDefinitionRegistry,
    SourceObservation,
    manifest_for_definition,
    project_source_for_transport,
)
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION,
    PDFDocumentInput,
    PDFPageInput,
    parse_pdf_document,
    search_pdf_pages,
)
from powercontext.sources.projections import TEXT_EVIDENCE_PROJECTION_KEY, TextEvidence


class PageEvidence:
    async def extract(self, request: MemoryCandidateRequest, /) -> tuple[MemoryEntryInput, ...]:
        entries = []
        for source in request.sources:
            if not isinstance(source, SourceObservation):
                raise TypeError("Expected a captured page observation")  # noqa: TRY003
            evidence = TextEvidence.model_validate(source.projection(TEXT_EVIDENCE_PROJECTION_KEY))
            entries.append(MemoryEntryInput(kind="source-evidence", text=evidence.content, sources=(source,)))
        return tuple(entries)


def read_documents(cases_path: Path) -> tuple[list[dict[str, Any]], list[PDFPageInput], list[dict[str, Any]]]:
    cases = json.loads(cases_path.read_text(encoding="utf-8"))["cases"]
    all_pages, documents = [], []
    for case in cases:
        started = perf_counter()
        pages = parse_pdf_document(
            PDFDocumentInput(
                document_id=case["document_id"],
                content=(cases_path.parent / case["file"]).read_bytes(),
            )
        )
        all_pages.extend(pages)
        documents.append({
            "document_id": case["document_id"],
            "seconds": perf_counter() - started,
            "pages": [
                {
                    "page": page.page_number,
                    "terms": len(re.findall(r"[a-z]+|\d+", page.text.lower())),
                    "characters": len(page.text),
                }
                for page in pages
            ],
        })
    return cases, all_pages, documents


async def diagnose(cases_path: Path, database: Path, limit: int) -> dict[str, Any]:
    cases, pages, documents = await asyncio.to_thread(read_documents, cases_path)
    registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
    observations, locations = [], {}
    for page in pages:
        observation = project_source_for_transport(registry, await registry.resolve(page))
        observations.append(observation)
        location = {"document_id": page.document_id, "sha256": page.document_sha256, "page": page.page_number}
        locations[observation.name] = (location, f"{page.document_id}\n{page.text}".strip())
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{database}"))
    started = perf_counter()
    async with open_builtin_runtime(config, candidate_pipeline=PageEvidence()) as runtime:
        if runtime.scopes is None:
            raise RuntimeError("Scope service is unavailable")  # noqa: TRY003
        scope = await runtime.scopes.create(
            ScopeDraft(title="PDF audit", summary="Original pages", idempotency_key="pdf")
        )
        await runtime.ingestion.register(manifest_for_definition(PDF_PAGE_SOURCE_DEFINITION))
        for observation in observations:
            await runtime.ingestion.submit(SubmitSourceObservation(scope_id=scope.scope_id, observation=observation))
        memory = runtime.memory.for_scope(scope.scope_id)
        for _ in range(len(observations) + 1):
            if not (await memory.flush()).processed:
                break
        else:
            raise RuntimeError("Source processing did not drain")  # noqa: TRY003
    ingestion_seconds = perf_counter() - started
    queries = []
    async with open_builtin_runtime(config) as runtime:
        memory = runtime.memory.for_scope(scope.scope_id)
        inventory = await memory.list()
        for case in cases:
            for item in case["questions"]:
                question = item["question"]
                started = perf_counter()
                citations = await search_pdf_pages(memory, question, limit)
                search_seconds = perf_counter() - started
                results = []
                for citation in citations:
                    record = await memory.get(GetMemoryEntryRequest(citation=citation))
                    location, original = locations[record.entry.sources[0].source_id]
                    if record.entry.text != original:
                        raise ValueError("Persisted evidence differs from the original page projection")  # noqa: TRY003
                    results.append({
                        **location,
                        "citation": citation.model_dump(mode="json"),
                        "preview": original[:300],
                    })
                queries.append({"question": question, "seconds": search_seconds, "results": results})
    return {
        "pypdf_version": pypdf.__version__,
        "documents": documents,
        "ingestion_seconds": ingestion_seconds,
        "memory_entries": len(inventory.entries),
        "limit": limit,
        "queries": queries,
        "quality_metrics": "Not measured: no official reference text or evidence-page labels were read.",
    }


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("cases", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--limit", type=int, default=20)
    args = parser.parse_args()
    if args.limit < 1:
        parser.error("--limit must be positive")
    with TemporaryDirectory(prefix="pdf-audit-") as directory:
        report = asyncio.run(diagnose(args.cases.resolve(), Path(directory) / "memory.db", args.limit))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(f"Wrote {len(report['queries'])} query audits to {args.output}")


if __name__ == "__main__":
    main()

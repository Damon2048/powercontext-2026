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

"""Complete offline PDF documents captured as revision-specific physical pages."""

from __future__ import annotations

import hashlib
import io
import json
from typing import TYPE_CHECKING, Literal, Self

from pydantic import BaseModel, Field, field_validator, model_validator

from powercontext.sources._pdf_search import search_pdf_pages
from powercontext.sources._pdf_text import extract_page_text, validate_text_streams
from powercontext.sources.definitions import AdapterSourceDefinition, SourceDefinition
from powercontext.sources.models import Source, SourceMaterialization
from powercontext.sources.projections import TEXT_EVIDENCE_PROJECTION_KEY, TextEvidence

if TYPE_CHECKING:
    from pypdf import PdfReader


class PDFDocumentInput(BaseModel):
    """Original PDF bytes and their caller-owned document identity."""

    document_id: str
    content: bytes

    @field_validator("document_id")
    @classmethod
    def require_document_id(cls, value: str) -> str:
        if not value.strip():
            raise ValueError("PDF document_id must not be empty or blank")  # noqa: TRY003
        return value


class PDFPageInput(BaseModel):
    """The complete extractable text of one one-based physical page."""

    document_id: str
    document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_number: int = Field(strict=True, ge=1)
    text: str

    @field_validator("document_id")
    @classmethod
    def require_document_id(cls, value: str) -> str:
        return PDFDocumentInput.require_document_id(value)


def _page_identity(page: PDFPageInput) -> str:
    identity = json.dumps(
        (page.document_id, page.document_sha256, page.page_number), ensure_ascii=False, separators=(",", ":")
    ).encode("utf-8")
    return "pdf:" + hashlib.sha256(identity).hexdigest()


class PDFPageSource(Source):
    """Captured page text, retaining the original file digest and physical location."""

    materialization: Literal[SourceMaterialization.CAPTURED] = SourceMaterialization.CAPTURED
    document_id: str
    document_sha256: str = Field(pattern=r"^[0-9a-f]{64}$")
    page_number: int = Field(strict=True, ge=1)
    text: str

    @model_validator(mode="after")
    def require_page_identity(self) -> Self:
        page = PDFPageInput(**self.model_dump(include=set(PDFPageInput.model_fields)))
        if self.name != _page_identity(page):
            raise ValueError("PDF Source name must match the exact page identity")  # noqa: TRY003
        return self


def parse_pdf_document(value: PDFDocumentInput) -> tuple[PDFPageInput, ...]:
    """Extract every physical page atomically, including pages with no text.

    Extraction preserves the PDF text rather than reflowing or interpreting its
    numbers. No OCR, model, auxiliary text file or network service is involved.
    """

    digest = hashlib.sha256(value.content).hexdigest()
    try:
        texts = _extract_pages(value.content)
    except Exception as error:
        # pypdf can surface object/stream decoding and structural errors through
        # several exception classes. The document boundary has one failure type.
        raise ValueError("Cannot completely parse PDF document") from error  # noqa: TRY003
    return tuple(
        PDFPageInput(document_id=value.document_id, document_sha256=digest, page_number=number, text=text)
        for number, text in enumerate(texts, start=1)
    )


def _extract_pages(content: bytes) -> tuple[str, ...]:
    from pypdf import PdfReader
    from pypdf.generic import ArrayObject, NullObject, StreamObject

    reader = PdfReader(io.BytesIO(content), strict=True)
    if reader.is_encrypted and not reader.decrypt(""):
        raise ValueError("PDF requires a non-empty password")  # noqa: TRY003
    page_count = _validate_page_tree(reader)
    texts = []
    for page in reader.pages:
        validate_text_streams(page)
        contents = page.get("/Contents")
        if contents is not None:
            contents = contents.get_object()
            streams = contents if isinstance(contents, ArrayObject) else (contents,)
            if any(not isinstance(stream.get_object(), (StreamObject, NullObject)) for stream in streams):
                raise ValueError("Invalid PDF page content stream")  # noqa: TRY003
            parsed = page.get_contents()
            if parsed is not None:
                # Validate streams even on pages without fonts/resources, where
                # text extraction would otherwise silently skip corrupt content.
                _ = parsed.operations
        texts.append(extract_page_text(page))
    if not texts or len(texts) != page_count:
        raise ValueError("PDF must contain every declared physical page")  # noqa: TRY003
    return tuple(texts)


def _validate_page_tree(reader: PdfReader) -> int:
    """Count unique leaves without accepting pypdf's skipped or repeated children."""
    from pypdf.generic import ArrayObject, DictionaryObject, NumberObject, PdfObject

    root = reader.root_object["/Pages"]
    if not isinstance(root, DictionaryObject) or root["/Type"] != "/Pages":
        raise ValueError("Invalid PDF page tree root")  # noqa: TRY003
    # The exit marker records the leaf count before this subtree. Iteration
    # detects cycles before pypdf flattens the tree, without Python recursion.
    pending: list[tuple[PdfObject, int | None]] = [(root, None)]
    seen: set[int] = set()
    count = 0
    while pending:
        reference, before = pending.pop()
        node = reference.get_object()
        if not isinstance(node, DictionaryObject):
            raise TypeError("Invalid PDF page tree child")  # noqa: TRY003
        if before is not None:
            if node["/Count"] != count - before:
                raise ValueError("PDF page tree count does not match its descendants")  # noqa: TRY003
            continue
        if id(node) in seen:
            raise ValueError("Repeated or cyclic PDF page tree node")  # noqa: TRY003
        seen.add(id(node))
        if node["/Type"] == "/Page":
            count += 1
            continue
        if node["/Type"] != "/Pages":
            raise ValueError("Invalid PDF page tree node type")  # noqa: TRY003
        children, declared = node["/Kids"], node["/Count"]
        if not isinstance(children, ArrayObject) or not isinstance(declared, NumberObject) or declared < 0:
            raise ValueError("Invalid PDF page tree children or count")  # noqa: TRY003
        pending.append((node, count))
        pending.extend((child, None) for child in reversed(children))
    return count


class _PDFPageAdapter:
    input_class = PDFPageInput
    name = "pdf-page"
    source_class = PDFPageSource

    async def resolve(self, value: PDFPageInput, /) -> PDFPageSource:
        return PDFPageSource(name=_page_identity(value), **value.model_dump())

    async def read(self, source: PDFPageSource, /) -> PDFPageInput:
        return PDFPageInput(**source.model_dump(include=set(PDFPageInput.model_fields)))


class _PDFPageProjection:
    name = TEXT_EVIDENCE_PROJECTION_KEY.name
    version = TEXT_EVIDENCE_PROJECTION_KEY.version
    source_class = PDFPageSource
    output_class: type[BaseModel] = TextEvidence

    def project(self, source: PDFPageSource, /) -> TextEvidence:
        return TextEvidence(
            source_type="pdf-page",
            source_id=source.name,
            content=f"{source.document_id}\n{source.text}",
            metadata={
                "document_id": source.document_id,
                "document_sha256": source.document_sha256,
                "page_number": source.page_number,
            },
        )


PDF_PAGE_SOURCE_DEFINITION: SourceDefinition[PDFPageInput, PDFPageSource, PDFPageInput] = AdapterSourceDefinition(
    _PDFPageAdapter(), projections=(_PDFPageProjection(),)
)

__all__ = [
    "PDF_PAGE_SOURCE_DEFINITION",
    "PDFDocumentInput",
    "PDFPageInput",
    "PDFPageSource",
    "parse_pdf_document",
    "search_pdf_pages",
]

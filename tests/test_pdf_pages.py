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

import asyncio
import hashlib
import io
from typing import Any

import pytest
from pydantic import ValidationError

from powercontext.sources import SourceDefinitionRegistry, SourceMaterialization, project_source_for_transport
from powercontext.sources.pdf_pages import (
    PDF_PAGE_SOURCE_DEFINITION,
    PDFDocumentInput,
    PDFPageInput,
    parse_pdf_document,
)
from powercontext.sources.projections import TEXT_EVIDENCE_PROJECTION_KEY

pypdf = pytest.importorskip("pypdf")


def document(*texts: str, password: str | None = None, corrupt_last: bool = False) -> bytes:
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    for text in texts:
        page = writer.add_blank_page(width=600, height=800)
        if not text:
            continue
        page[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        })
        escaped = text.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        stream = DecodedStreamObject()
        stream.set_data(f"BT /F1 12 Tf 10 780 Td ({escaped}) Tj ET".encode("ascii"))
        page[NameObject("/Contents")] = stream
    if corrupt_last:
        writer.pages[-1][NameObject("/Contents")] = NumberObject(42)
    if password is not None:
        writer.encrypt(user_password=password, owner_password="owner-only")  # noqa: S106
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_full_physical_pages_preserve_table_numbers_and_blank_pages() -> None:
    raw = document("Annual report: printed page vii.", "", "Revenue 2025 2024 1,234 (56) 7.50 0.01%")
    pages = parse_pdf_document(PDFDocumentInput(document_id=" Report:原文/ ", content=raw))
    assert isinstance(pages, tuple)
    assert [page.page_number for page in pages] == [1, 2, 3]
    assert [page.text for page in pages] == [
        "Annual report: printed page vii.",
        "",
        "Revenue 2025 2024 1,234 (56) 7.50 0.01%",
    ]
    assert all(page.document_id == " Report:原文/ " for page in pages)
    assert all(page.document_sha256 == hashlib.sha256(raw).hexdigest() for page in pages)


def test_definition_read_projection_and_identity_are_exact_and_revision_specific() -> None:
    async def scenario() -> None:
        registry = SourceDefinitionRegistry((PDF_PAGE_SOURCE_DEFINITION,))
        raw = document("First statement 123.45.", "")
        original = parse_pdf_document(PDFDocumentInput(document_id="annual:report", content=raw))
        revised = parse_pdf_document(PDFDocumentInput(document_id="annual:report", content=document("Changed", "")))
        names = set()
        for page in (*original, *revised):
            source = await registry.resolve(page)
            names.add(source.name)
            assert len(source.name) <= 256
            assert source == await registry.resolve(page)
            assert source.materialization == SourceMaterialization.CAPTURED
            assert await registry.read(source) == page
            observation = project_source_for_transport(registry, source)
            projection = observation.projection(TEXT_EVIDENCE_PROJECTION_KEY)
            assert projection == {
                "source_type": "pdf-page",
                "source_id": source.name,
                "content": f"{page.document_id}\n{page.text}",
                "metadata": {
                    "document_id": page.document_id,
                    "document_sha256": page.document_sha256,
                    "page_number": page.page_number,
                },
            }
        assert len(names) == 4
        other = original[0].model_copy(update={"document_id": "annual/report"})
        assert (await registry.resolve(other)).name not in names
        long_id = original[0].model_copy(update={"document_id": "长文件名称" * 1000})
        assert len((await registry.resolve(long_id)).name) <= 256
        source = await registry.resolve(original[0])
        with pytest.raises(ValueError):
            type(source).model_validate({**source.model_dump(), "name": "wrong-page"})

    asyncio.run(scenario())


def test_empty_password_is_allowed_and_real_password_is_rejected() -> None:
    pages = parse_pdf_document(
        PDFDocumentInput(document_id="restricted", content=document("Visible 2030", password=""))
    )
    assert pages[0].text == "Visible 2030"
    with pytest.raises(ValueError):
        parse_pdf_document(
            PDFDocumentInput(
                document_id="restricted",
                content=document("Hidden", password="secret"),  # noqa: S106
            )
        )


@pytest.mark.parametrize("raw", [b"", b"text", b"%PDF-1.7\ntruncated"])
def test_invalid_documents_raise_value_error(raw: bytes) -> None:
    with pytest.raises(ValueError):
        parse_pdf_document(PDFDocumentInput(document_id="invalid", content=raw))


def test_failure_on_later_page_never_returns_earlier_pages() -> None:
    with pytest.raises(ValueError):
        parse_pdf_document(
            PDFDocumentInput(document_id="broken-tail", content=document("Valid first", "Bad", corrupt_last=True))
        )
    valid = document("First", "Second")
    with pytest.raises(ValueError):
        parse_pdf_document(PDFDocumentInput(document_id="truncated", content=valid[: len(valid) // 2]))


@pytest.mark.parametrize("document_id", ["", " ", "\n\t"])
def test_blank_document_ids_fail(document_id: str) -> None:
    with pytest.raises(ValueError):
        PDFDocumentInput(document_id=document_id, content=document("Valid"))


@pytest.mark.parametrize("page_number", [0, -1, True, 1.0, "1"])
def test_page_numbers_are_strict_positive_integers(page_number: Any) -> None:
    with pytest.raises(ValidationError):
        PDFPageInput(document_id="report", document_sha256="a" * 64, page_number=page_number, text="")


@pytest.mark.parametrize("digest", ["", "0" * 63, "A" * 64, "z" * 64])
def test_file_digests_are_exact_lowercase_sha256(digest: str) -> None:
    with pytest.raises(ValueError):
        PDFPageInput(document_id="report", document_sha256=digest, page_number=1, text="")

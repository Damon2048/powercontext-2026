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


def _stream_document(data: bytes, *, compressed: bool = False) -> bytes:
    from pypdf.generic import DecodedStreamObject, DictionaryObject, EncodedStreamObject, NameObject

    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({
            NameObject("/F1"): DictionaryObject({
                NameObject("/Type"): NameObject("/Font"),
                NameObject("/Subtype"): NameObject("/Type1"),
                NameObject("/BaseFont"): NameObject("/Helvetica"),
            })
        })
    })
    stream = EncodedStreamObject() if compressed else DecodedStreamObject()
    if compressed:
        stream[NameObject("/Filter")] = NameObject("/FlateDecode")
        stream._data = data
    else:
        stream.set_data(data)
    page[NameObject("/Contents")] = stream
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


def test_positioned_glyphs_recover_words_without_changing_numbers() -> None:
    # Separate text objects and their trailing spacing can split one word.
    operations = b""
    x = 10.0
    for character, width in zip("Revenue", (8.664, 6.672, 6, 6.672, 6.672, 6.672, 6.672), strict=True):
        operations += f"BT /F1 12 Tf 1 0 0 1 {x} 780 Tm [({character}) -500] TJ ET\n".encode()
        x += width
    operations += rb"BT /F1 12 Tf 10 750 Td (2025 1,234.50 \(56\) 0.01%) Tj ET"
    raw = _stream_document(operations)
    page = parse_pdf_document(PDFDocumentInput(document_id="positioned", content=raw))[0]
    assert "Revenue" in page.text
    assert "2025 1,234.50 (56) 0.01%" in page.text


def test_truncated_compressed_content_is_rejected_even_if_parser_recovers_text() -> None:
    import zlib

    data = zlib.compress(b"BT /F1 12 Tf 10 780 Td (Revenue 123) Tj ET")
    valid = _stream_document(data, compressed=True)
    assert "Revenue 123" in parse_pdf_document(PDFDocumentInput(document_id="valid", content=valid))[0].text
    raw = _stream_document(data[:-4], compressed=True)
    with pytest.raises(ValueError):
        parse_pdf_document(PDFDocumentInput(document_id="truncated-stream", content=raw))


@pytest.mark.parametrize("location", ["contents", "form", "font"])
def test_compressed_text_resources_require_complete_streams(location: str) -> None:
    import zlib

    from pypdf.generic import ArrayObject, DictionaryObject, EncodedStreamObject, NameObject

    for damaged in (False, True):
        writer = pypdf.PdfWriter()
        writer.append(pypdf.PdfReader(io.BytesIO(document("Revenue 123"))))
        page = writer.pages[0]
        stream = EncodedStreamObject()
        data = zlib.compress(b"BT /F1 12 Tf 10 700 Td (Nested evidence 456) Tj ET")
        stream._data = data[:-4] if damaged else data
        stream[NameObject("/Filter")] = NameObject("/FlateDecode")
        if location == "contents":
            page[NameObject("/Contents")] = ArrayObject([page["/Contents"], stream])
        elif location == "form":
            stream[NameObject("/Subtype")] = NameObject("/Form")
            page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Fm"): stream})
        else:
            page["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = stream
        output = io.BytesIO()
        writer.write(output)
        value = PDFDocumentInput(document_id="resource", content=output.getvalue())
        if damaged:
            with pytest.raises(ValueError):
                parse_pdf_document(value)
        else:
            assert "Revenue 123" in parse_pdf_document(value)[0].text


def test_valid_filter_chain_keeps_all_text_and_detects_truncated_deflate() -> None:
    import base64
    import zlib

    from pypdf.generic import ArrayObject, NameObject

    for damaged in (False, True):
        payload = zlib.compress(b"BT /F1 12 Tf 10 780 Td (Filter chain 123) Tj ET")
        encoded = base64.a85encode(payload[:-4] if damaged else payload, adobe=True)[2:]
        reader = pypdf.PdfReader(io.BytesIO(_stream_document(encoded, compressed=True)))
        writer = pypdf.PdfWriter()
        writer.append(reader)
        writer.pages[0]["/Contents"][NameObject("/Filter")] = ArrayObject([
            NameObject("/ASCII85Decode"),
            NameObject("/FlateDecode"),
        ])
        output = io.BytesIO()
        writer.write(output)
        value = PDFDocumentInput(document_id="chain", content=output.getvalue())
        if damaged:
            with pytest.raises(ValueError):
                parse_pdf_document(value)
        else:
            assert "Filter chain 123" in parse_pdf_document(value)[0].text


def actual_text_document(location: str = "inline") -> bytes:
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, TextStringObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(_stream_document(b""))))
    resources = writer.pages[0]["/Resources"]
    cmap = DecodedStreamObject()
    cmap.set_data(
        b"/CIDInit /ProcSet findresource begin 12 dict begin begincmap "
        b"/CIDSystemInfo << /Registry (Adobe) /Ordering (UCS) /Supplement 0 >> def "
        b"/CMapName /Test def /CMapType 2 def 1 begincodespacerange <00> <FF> endcodespacerange "
        b"1 beginbfchar <41> <0000> endbfchar endcmap "
        b"CMapName currentdict /CMap defineresource pop end end"
    )
    resources["/Font"]["/F1"][NameObject("/ToUnicode")] = cmap
    for index, (actual, suffix) in enumerate((("fi", "ne"), ("fl", "ow"))):
        page = writer.pages[0] if index == 0 else writer.add_blank_page(width=600, height=800)
        page[NameObject("/Resources")] = resources
        marker = f"<< /ActualText ({actual}) >>"
        if location == "named":
            # Property dictionaries belong to their page; the fonts remain shared.
            page_resources = DictionaryObject(resources)
            page_resources[NameObject("/Properties")] = DictionaryObject({
                NameObject("/Replacement"): DictionaryObject({NameObject("/ActualText"): TextStringObject(actual)})
            })
            page[NameObject("/Resources")] = page_resources
            marker = "/Replacement"
        data = (f"BT /F1 12 Tf 10 780 Td /Span {marker} BDC (A) Tj EMC ({suffix} 123) Tj ET").encode()
        stream = DecodedStreamObject()
        stream.set_data(data)
        if location == "form":
            from pypdf.generic import ArrayObject, NumberObject

            stream[NameObject("/Subtype")] = NameObject("/Form")
            stream[NameObject("/BBox")] = ArrayObject([NumberObject(n) for n in (0, 0, 600, 800)])
            stream[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): resources["/Font"]})
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/XObject"): DictionaryObject({NameObject("/Fm"): stream})
            })
            content = DecodedStreamObject()
            content.set_data(b"/Fm Do")
            stream = content
        page[NameObject("/Contents")] = stream
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize("location", ["inline", "named", "form"])
def test_actual_text_restores_ligatures_without_changing_shared_fonts(location: str) -> None:
    pages = parse_pdf_document(PDFDocumentInput(document_id="semantic-text", content=actual_text_document(location)))
    assert [page.text.strip() for page in pages] == ["fine 123", "flow 123"]


def test_conflicting_actual_text_does_not_guess_a_shared_glyph_mapping() -> None:
    from pypdf.generic import ArrayObject, NameObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(actual_text_document())))
    writer.pages[0][NameObject("/Contents")] = ArrayObject([
        writer.pages[0]["/Contents"],
        writer.pages[1]["/Contents"],
    ])
    output = io.BytesIO()
    writer.write(output)
    first = parse_pdf_document(PDFDocumentInput(document_id="ambiguous", content=output.getvalue()))[0]
    assert first.text.count("\x00") == 2

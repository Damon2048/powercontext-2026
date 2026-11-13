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
        page[NameObject("/Contents")] = writer._add_object(stream)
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


@pytest.mark.parametrize("damage", ["count-low", "count-high", "nested-count", "non-page", "duplicate", "cycle"])
def test_invalid_page_tree_never_returns_incomplete_or_duplicated_pages(damage: str) -> None:
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(document("First", "Second"))))
    root = writer.root_object["/Pages"]
    kids = root["/Kids"]
    if damage in {"count-low", "count-high"}:
        root[NameObject("/Count")] = NumberObject(1 if damage == "count-low" else 3)
    elif damage == "nested-count":
        child = kids.pop()
        branch = DictionaryObject({
            NameObject("/Type"): NameObject("/Pages"),
            NameObject("/Parent"): root.indirect_reference,
            NameObject("/Kids"): ArrayObject([child]),
            NameObject("/Count"): NumberObject(2),
        })
        reference = writer._add_object(branch)
        child.get_object()[NameObject("/Parent")] = reference
        kids.append(reference)
    elif damage == "non-page":
        kids.append(DictionaryObject({NameObject("/Type"): NameObject("/Font")}))
    elif damage == "duplicate":
        kids.append(kids[0])
        root[NameObject("/Count")] = NumberObject(3)
    else:
        kids.append(root.indirect_reference)
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(ValueError):
        parse_pdf_document(PDFDocumentInput(document_id="broken-tree", content=output.getvalue()))


@pytest.mark.parametrize("indirect_types", [False, True])
def test_nested_page_tree_preserves_inherited_resources_and_physical_order(indirect_types: bool) -> None:
    from pypdf.generic import ArrayObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(document("First", "Second", ""))))
    root = writer.root_object["/Pages"]
    kids = root["/Kids"]
    second = kids[1].get_object()
    branch_kids = ArrayObject(kids[1:])
    branch = DictionaryObject({
        NameObject("/Type"): NameObject("/Pages"),
        NameObject("/Parent"): root.indirect_reference,
        NameObject("/Kids"): branch_kids,
        NameObject("/Count"): NumberObject(2),
        NameObject("/Resources"): second.pop("/Resources"),
        NameObject("/MediaBox"): second.pop("/MediaBox"),
    })
    reference = writer._add_object(branch)
    for child in branch_kids:
        page = child.get_object()
        assert isinstance(page, DictionaryObject)
        page[NameObject("/Parent")] = reference
    root[NameObject("/Kids")] = ArrayObject([kids[0], reference])
    if indirect_types:
        root[NameObject("/Type")] = writer._add_object(NameObject("/Pages"))
        second[NameObject("/Type")] = writer._add_object(NameObject("/Page"))
    writer.encrypt(user_password="", owner_password="owner-only")  # noqa: S106
    output = io.BytesIO()
    writer.write(output)
    pages = parse_pdf_document(PDFDocumentInput(document_id="nested", content=output.getvalue()))
    assert [(page.page_number, page.text) for page in pages] == [(1, "First"), (2, "Second"), (3, "")]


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
    page[NameObject("/Contents")] = writer._add_object(stream)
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
    resources["/Font"]["/F1"][NameObject("/ToUnicode")] = writer._add_object(cmap)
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
                NameObject("/XObject"): DictionaryObject({NameObject("/Fm"): writer._add_object(stream)})
            })
            content = DecodedStreamObject()
            content.set_data(b"/Fm Do")
            stream = content
        page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    return output.getvalue()


@pytest.mark.parametrize("location", ["inline", "named", "form"])
def test_actual_text_restores_ligatures_without_changing_shared_fonts(location: str) -> None:
    pages = parse_pdf_document(PDFDocumentInput(document_id="semantic-text", content=actual_text_document(location)))
    assert [page.text.strip() for page in pages] == ["fine 123", "flow 123"]


def test_actual_text_is_replaced_per_span_when_the_same_glyph_has_different_meanings() -> None:
    import re

    from pypdf.generic import ArrayObject, NameObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(actual_text_document())))
    writer.pages[0][NameObject("/Contents")] = ArrayObject([
        writer.pages[0]["/Contents"],
        writer.pages[1]["/Contents"],
    ])
    output = io.BytesIO()
    writer.write(output)
    first = parse_pdf_document(PDFDocumentInput(document_id="marked-spans", content=output.getvalue()))[0]
    assert re.findall(r"[a-z]+|\d+", first.text) == ["fine", "123", "flow", "123"]


@pytest.mark.parametrize("mapping", [b"<FB01>", b"bfrange"])
def test_actual_text_ignores_the_original_cmap_encoding(mapping: bytes) -> None:
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(actual_text_document())))
    cmap = DecodedStreamObject()
    original = writer.pages[0]["/Resources"]["/Font"]["/F1"]["/ToUnicode"].get_data()
    data = (
        original.replace(b"1 beginbfchar <41> <0000> endbfchar", b"1 beginbfrange <41> <41> <0000> endbfrange")
        if mapping == b"bfrange"
        else original.replace(b"<0000>", mapping)
    )
    cmap.set_data(data)
    for page in writer.pages:
        page["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = cmap
    output = io.BytesIO()
    writer.write(output)
    pages = parse_pdf_document(PDFDocumentInput(document_id="encoding", content=output.getvalue()))
    assert [page.text.strip() for page in pages] == ["fine 123", "flow 123"]


def test_nested_actual_text_replaces_the_outer_span_once_and_preserves_unmarked_text() -> None:
    raw = _stream_document(
        b"BT /F1 12 Tf 10 780 Td (Before ) Tj "
        b"/Span << /ActualText (Net income) >> BDC (ignored) Tj "
        b"/Span << /ActualText (inner ignored) >> BDC [(also ignored) -500 (ignored)] TJ EMC "
        b"(ignored) Tj EMC ( 123.45 after) Tj ET"
    )
    page = parse_pdf_document(PDFDocumentInput(document_id="nested", content=raw))[0]
    assert page.text == "Before Net income 123.45 after"


def test_actual_text_does_not_change_unmarked_uses_of_the_same_font_glyph() -> None:
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(actual_text_document())))
    cmap = DecodedStreamObject()
    cmap.set_data(writer.pages[0]["/Resources"]["/Font"]["/F1"]["/ToUnicode"].get_data().replace(b"<0000>", b"<0058>"))
    writer.pages[0]["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = cmap
    contents = DecodedStreamObject()
    contents.set_data(b"BT /F1 12 Tf 10 780 Td /Span << /ActualText (fi) >> BDC (A) Tj EMC (ne A 123) Tj ET")
    writer.pages[0][NameObject("/Contents")] = contents
    output = io.BytesIO()
    writer.write(output)
    page = parse_pdf_document(PDFDocumentInput(document_id="font-reuse", content=output.getvalue()))[0]
    assert page.text == "fine X 123"


def test_shared_form_uses_each_callers_actual_text_without_mutating_other_calls() -> None:
    import re

    from pypdf.generic import DecodedStreamObject, NameObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(actual_text_document("form"))))
    contents = DecodedStreamObject()
    contents.set_data(
        b"/Span << /ActualText (first evidence 123) >> BDC /Fm Do EMC "
        b"/Span << /ActualText (second evidence 456) >> BDC /Fm Do EMC"
    )
    writer.pages[0][NameObject("/Contents")] = contents
    output = io.BytesIO()
    writer.write(output)
    pages = parse_pdf_document(PDFDocumentInput(document_id="form-reuse", content=output.getvalue()))
    assert re.findall(r"[a-z]+|\d+", pages[0].text) == ["first", "evidence", "123", "second", "evidence", "456"]
    assert pages[1].text.strip() == "flow 123"


def test_unicode_ligatures_are_normalized_without_changing_financial_symbols() -> None:
    from pypdf.generic import DecodedStreamObject, NameObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(actual_text_document())))
    cmap = DecodedStreamObject()
    cmap.set_data(writer.pages[0]["/Resources"]["/Font"]["/F1"]["/ToUnicode"].get_data().replace(b"<0000>", b"<FB01>"))
    writer.pages[0]["/Resources"]["/Font"]["/F1"][NameObject("/ToUnicode")] = cmap
    contents = DecodedStreamObject()
    contents.set_data(b"BT /F1 12 Tf 10 780 Td (Ane 123.45 \\(56\\) 0.01%) Tj ET")
    writer.pages[0][NameObject("/Contents")] = contents
    output = io.BytesIO()
    writer.write(output)
    page = parse_pdf_document(PDFDocumentInput(document_id="ligature", content=output.getvalue()))[0]
    assert page.text == "fine 123.45 (56) 0.01%"


@pytest.mark.parametrize(
    ("actual", "following", "expected"),
    [
        (b"123.45", b"678.90", "123.45 678.90"),
        (b"Operating income", b"revenue", "Operating income revenue"),
    ],
)
def test_actual_text_keeps_the_original_glyph_width_when_detecting_column_gaps(
    actual: bytes, following: bytes, expected: str
) -> None:
    raw = _stream_document(
        b"BT /F1 12 Tf 10 780 Td /Span << /ActualText ("
        + actual
        + b") >> BDC (A) Tj EMC 20 0 Td ("
        + following
        + b") Tj ET"
    )
    page = parse_pdf_document(PDFDocumentInput(document_id="column-gap", content=raw))[0]
    assert page.text == expected


def test_actual_text_does_not_insert_a_word_break_before_an_adjacent_glyph() -> None:
    raw = _stream_document(b"BT /F1 12 Tf 10 780 Td /Span << /ActualText (fi) >> BDC (A) Tj EMC 8 0 Td (ne 123) Tj ET")
    page = parse_pdf_document(PDFDocumentInput(document_id="adjacent", content=raw))[0]
    assert page.text == "fine 123"


def test_actual_text_preserves_two_byte_cid_glyphs_and_unmarked_numbers() -> None:
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    cmap = DecodedStreamObject()
    cmap.set_data(
        b"begincmap 1 begincodespacerange <0000> <FFFF> endcodespacerange "
        b"4 beginbfchar <0041> <0000> <0042> <006E0065> <0020> <0020> <0043> <003100320033> endbfchar endcmap"
    )
    descendant = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/BaseFont"): NameObject("/Test"),
        NameObject("/DW"): NumberObject(600),
    })
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/Test"),
        NameObject("/Encoding"): NameObject("/Identity-H"),
        NameObject("/DescendantFonts"): ArrayObject([descendant]),
        NameObject("/ToUnicode"): writer._add_object(cmap),
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
    })
    contents = DecodedStreamObject()
    contents.set_data(b"BT /F1 12 Tf 10 780 Td /Span << /ActualText (fi) >> BDC <0041> Tj EMC <004200200043> Tj ET")
    page[NameObject("/Contents")] = writer._add_object(contents)
    output = io.BytesIO()
    writer.write(output)
    parsed = parse_pdf_document(PDFDocumentInput(document_id="cid", content=output.getvalue()))[0]
    assert parsed.text == "fine 123"


@pytest.mark.parametrize("mutual", [False, True])
def test_invoked_form_cycles_fail_instead_of_returning_partial_text(mutual: bool) -> None:
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(document("Complete first page", "Partial later page"))))
    page = writer.pages[1]
    resources = page["/Resources"]
    forms = []
    for _ in range(2 if mutual else 1):
        form = DecodedStreamObject()
        form.set_data(b"BT /F1 12 Tf 10 700 Td (Incomplete evidence 123) Tj ET /Next Do")
        form[NameObject("/Subtype")] = NameObject("/Form")
        form[NameObject("/BBox")] = ArrayObject([NumberObject(n) for n in (0, 0, 600, 800)])
        forms.append(writer._add_object(form))
    for index, reference in enumerate(forms):
        reference.get_object()[NameObject("/Resources")] = DictionaryObject({
            NameObject("/Font"): resources["/Font"],
            NameObject("/XObject"): DictionaryObject({NameObject("/Next"): forms[(index + 1) % len(forms)]}),
        })
    resources[NameObject("/XObject")] = DictionaryObject({NameObject("/Fm"): forms[0]})
    invocation = DecodedStreamObject()
    invocation.set_data(b"/Fm Do")
    page[NameObject("/Contents")] = ArrayObject([page["/Contents"], writer._add_object(invocation)])
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(ValueError):
        parse_pdf_document(PDFDocumentInput(document_id="cyclic-form", content=output.getvalue()))


@pytest.mark.parametrize("missing", [False, True])
def test_missing_or_invalid_invoked_xobjects_do_not_silently_discard_content(missing: bool) -> None:
    from pypdf.generic import DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(document("Good text 123"))))
    page = writer.pages[0]
    objects = DictionaryObject()
    if not missing:
        objects[NameObject("/Fm")] = NumberObject(42)
    page["/Resources"][NameObject("/XObject")] = objects
    stream = DecodedStreamObject()
    stream.set_data(page["/Contents"].get_data() + b" /Fm Do")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    with pytest.raises(ValueError):
        parse_pdf_document(PDFDocumentInput(document_id="invalid-xobject", content=output.getvalue()))


@pytest.mark.parametrize("damaged", [False, True])
def test_indirect_form_subtypes_still_require_complete_compressed_content(damaged: bool) -> None:
    import zlib

    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        EncodedStreamObject,
        NameObject,
        NumberObject,
    )

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(document("Good text 123"))))
    page = writer.pages[0]
    form = EncodedStreamObject()
    data = zlib.compress(b"BT /F1 12 Tf 10 700 Td (Nested evidence 456) Tj ET")
    form._data = data[:-4] if damaged else data
    form[NameObject("/Filter")] = NameObject("/FlateDecode")
    form[NameObject("/Subtype")] = writer._add_object(NameObject("/Form"))
    form[NameObject("/BBox")] = ArrayObject([NumberObject(n) for n in (0, 0, 600, 800)])
    form[NameObject("/Resources")] = DictionaryObject({NameObject("/Font"): page["/Resources"]["/Font"]})
    page["/Resources"][NameObject("/XObject")] = DictionaryObject({NameObject("/Fm"): writer._add_object(form)})
    stream = DecodedStreamObject()
    stream.set_data(page["/Contents"].get_data() + b" /Fm Do")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    value = PDFDocumentInput(document_id="indirect-form", content=output.getvalue())
    if damaged:
        with pytest.raises(ValueError):
            parse_pdf_document(value)
    else:
        assert "Nested evidence 456" in parse_pdf_document(value)[0].text


def test_shared_forms_and_unused_self_references_preserve_each_invocation() -> None:
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    writer.append(pypdf.PdfReader(io.BytesIO(document("Original page"))))
    page = writer.pages[0]
    form = DecodedStreamObject()
    form.set_data(b"BT /F1 12 Tf 10 700 Td (Shared evidence 456) Tj ET")
    form[NameObject("/Subtype")] = NameObject("/Form")
    form[NameObject("/BBox")] = ArrayObject([NumberObject(n) for n in (0, 0, 600, 800)])
    reference = writer._add_object(form)
    resources = DictionaryObject({
        NameObject("/Font"): page["/Resources"]["/Font"],
        NameObject("/XObject"): DictionaryObject({NameObject("/Fm"): reference}),
    })
    form[NameObject("/Resources")] = resources
    page[NameObject("/Resources")] = resources
    stream = DecodedStreamObject()
    stream.set_data(b"/Fm Do /Fm Do")
    page[NameObject("/Contents")] = writer._add_object(stream)
    output = io.BytesIO()
    writer.write(output)
    parsed = parse_pdf_document(PDFDocumentInput(document_id="shared-form", content=output.getvalue()))[0]
    assert parsed.text.count("Shared evidence 456") == 2

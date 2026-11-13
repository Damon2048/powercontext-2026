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

import io

import pytest

from powercontext.sources.pdf_pages import PDFDocumentInput, parse_pdf_document

pypdf = pytest.importorskip("pypdf")


@pytest.mark.parametrize("marked_inside_form", [False, True])
@pytest.mark.parametrize("indirect_subtype", [False, True])
def test_actual_text_form_inherits_the_callers_selected_font(marked_inside_form: bool, indirect_subtype: bool) -> None:
    from pypdf.generic import ArrayObject, DecodedStreamObject, DictionaryObject, NameObject, NumberObject

    writer = pypdf.PdfWriter()
    page = writer.add_blank_page(width=600, height=800)
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type1"),
        NameObject("/BaseFont"): NameObject("/Helvetica"),
    })
    local_font = DictionaryObject(font)
    local_font[NameObject("/Encoding")] = DictionaryObject({
        NameObject("/Differences"): ArrayObject([NumberObject(110), NameObject("/X")])
    })
    form = DecodedStreamObject()
    form.set_data(
        b"BT 10 780 Td /Span << /ActualText (fi) >> BDC (A) Tj EMC (ne 123) Tj ET"
        if marked_inside_form
        else b"BT 10 780 Td (Ane 123) Tj ET"
    )
    form[NameObject("/Subtype")] = writer._add_object(NameObject("/Form")) if indirect_subtype else NameObject("/Form")
    form[NameObject("/BBox")] = ArrayObject([NumberObject(number) for number in (0, 0, 600, 800)])
    # A local resource with the same name does not override an already selected
    # font; the Form would have to execute its own Tf to select that resource.
    form[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): local_font})
    })
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font}),
        NameObject("/XObject"): DictionaryObject({NameObject("/Fm"): writer._add_object(form)}),
    })
    contents = DecodedStreamObject()
    contents.set_data(
        b"BT /F1 12 Tf ET /Fm Do"
        if marked_inside_form
        else b"BT /F1 12 Tf ET /Span << /ActualText (Revenue 123) >> BDC /Fm Do EMC"
    )
    page[NameObject("/Contents")] = contents
    output = io.BytesIO()
    writer.write(output)
    parsed = parse_pdf_document(PDFDocumentInput(document_id="inherited-font", content=output.getvalue()))[0]
    assert parsed.text == ("fine 123" if marked_inside_form else "Revenue 123")


@pytest.mark.parametrize(
    ("encoding", "codec", "ordering", "supplement", "glyph", "cmap"),
    [
        ("/UniJIS-UTF16-H", "utf-16-be", "Japan1", 5, "中", None),
        ("/GBK-EUC-H", "gbk", "GB1", 2, "中", None),
        ("/GBK2K-H", "gb18030", "GB1", 4, "𠀀", None),
        ("/90ms-RKSJ-H", "cp932", "Japan1", 2, "中", None),
        (
            "/83pv-RKSJ-H",
            "cp932",
            "Japan1",
            1,
            "A",
            b"begincmap\n1 begincodespacerange\n<00> <80>\nendcodespacerange\n"
            b"1 beginbfchar\n<41> <0041>\nendbfchar\nendcmap",
        ),
    ],
)
def test_actual_text_accepts_predefined_composite_encodings(
    encoding: str, codec: str, ordering: str, supplement: int, glyph: str, cmap: bytes | None
) -> None:
    from pypdf.generic import (
        ArrayObject,
        DecodedStreamObject,
        DictionaryObject,
        NameObject,
        NumberObject,
        TextStringObject,
    )

    writer = pypdf.PdfWriter()
    writer.pdf_header = "%PDF-1.7"
    page = writer.add_blank_page(width=600, height=800)
    descriptor = DictionaryObject({
        NameObject("/Type"): NameObject("/FontDescriptor"),
        NameObject("/FontName"): NameObject("/Test"),
        NameObject("/Flags"): NumberObject(4),
        NameObject("/FontBBox"): ArrayObject([NumberObject(value) for value in (0, -200, 1000, 900)]),
        NameObject("/ItalicAngle"): NumberObject(0),
        NameObject("/Ascent"): NumberObject(900),
        NameObject("/Descent"): NumberObject(-200),
        NameObject("/CapHeight"): NumberObject(700),
        NameObject("/StemV"): NumberObject(80),
    })
    descendant = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/CIDFontType2"),
        NameObject("/BaseFont"): NameObject("/Test"),
        NameObject("/DW"): NumberObject(600),
        NameObject("/FontDescriptor"): descriptor,
        NameObject("/CIDSystemInfo"): DictionaryObject({
            NameObject("/Registry"): TextStringObject("Adobe"),
            NameObject("/Ordering"): TextStringObject(ordering),
            NameObject("/Supplement"): NumberObject(supplement),
        }),
    })
    font = DictionaryObject({
        NameObject("/Type"): NameObject("/Font"),
        NameObject("/Subtype"): NameObject("/Type0"),
        NameObject("/BaseFont"): NameObject("/Test"),
        NameObject("/Encoding"): NameObject(encoding),
        NameObject("/DescendantFonts"): ArrayObject([descendant]),
    })
    if cmap is not None:
        mapping = DecodedStreamObject()
        mapping.set_data(cmap)
        font[NameObject("/ToUnicode")] = writer._add_object(mapping)
    page[NameObject("/Resources")] = DictionaryObject({
        NameObject("/Font"): DictionaryObject({NameObject("/F1"): font})
    })
    marked = glyph.encode(codec).hex().encode("ascii")
    following = "ne 123.45".encode(codec).hex().encode("ascii")
    contents = DecodedStreamObject()
    contents.set_data(
        b"BT /F1 12 Tf 10 780 Td /Span << /ActualText (fi) >> BDC <" + marked + b"> Tj EMC <" + following + b"> Tj ET"
    )
    page[NameObject("/Contents")] = writer._add_object(contents)
    output = io.BytesIO()
    writer.write(output)
    parsed = parse_pdf_document(PDFDocumentInput(document_id="predefined-cmap", content=output.getvalue()))[0]
    assert parsed.text == "fine 123.45"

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

"""Lossless text recovery and validation of PDF text-bearing streams.

The guarded plain/layout comparison follows the approach documented by
Point-yang/powercontext-competition (Apache-2.0), revision
eea10e3568db51de8d0640742cf32c5618526b32, sources/pdf_pages.py.
"""

from __future__ import annotations

import re
import unicodedata
import zlib
from collections import Counter
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from pypdf import PageObject
    from pypdf.generic import ContentStream, NameObject, PdfObject, StreamObject

_FRAGMENTED = re.compile(r"(?<!\w)(?:[^\W\d_][ \t]+){3,}[^\W\d_](?!\w)")
_LIGATURES = str.maketrans({"ﬀ": "ff", "ﬁ": "fi", "ﬂ": "fl", "ﬃ": "ffi", "ﬄ": "ffl", "ﬅ": "st", "ﬆ": "st"})


def extract_page_text(page: PageObject) -> str:
    """Repair false word spaces only when characters and complete numbers survive."""
    from powercontext.sources._pdf_actual_text import recover_actual_text

    plain = page.extract_text() or ""
    recovered = recover_actual_text(page, plain)
    plain = unicodedata.normalize("NFC", plain if recovered is None else recovered).translate(_LIGATURES)
    plain.encode("utf-8")
    # Layout extraction would need to repeat the marked-content interpretation.
    if recovered is not None or not _FRAGMENTED.search(plain):
        return plain
    try:
        layout = unicodedata.normalize(
            "NFC",
            page.extract_text(
                extraction_mode="layout",
                layout_mode_strip_rotated=False,
                layout_mode_space_vertically=False,
            )
            or "",
        ).translate(_LIGATURES)
    except Exception:
        # Layout is optional; successful plain extraction remains usable.
        return plain
    glyphs = lambda value: Counter(c for c in value if not c.isspace())
    numbers = lambda value: Counter(re.findall(r"\d{2,}", value))
    if (
        glyphs(plain) != glyphs(layout)
        or numbers(plain) - numbers(layout)
        or len(_FRAGMENTED.findall(layout)) >= len(_FRAGMENTED.findall(plain))
    ):
        return plain
    return "\n".join(" ".join(line.split()) for line in layout.splitlines())


def validate_text_streams(page: PageObject) -> None:
    """Reject damaged streams even when pypdf's decoder can recover partial text."""
    validator = _TextStreams()
    validator.stream(page.get("/Contents"))
    validator.resources(page.get("/Resources"))
    validator.calls(page.get_contents(), page.get("/Resources"), set())


class _TextStreams:
    def __init__(self) -> None:
        self.seen: set[int] = set()
        self.checked_calls: set[tuple[int, int]] = set()

    def stream(self, value: PdfObject | None) -> None:
        from pypdf.generic import ArrayObject, NullObject, StreamObject

        if value is None:
            return
        value = value.get_object()
        if isinstance(value, NullObject) or id(value) in self.seen:
            return
        self.seen.add(id(value))
        if isinstance(value, ArrayObject):
            for member in value:
                self.stream(member)
        elif isinstance(value, StreamObject):
            _validate_compression(value)
        else:
            raise TypeError("Invalid PDF text stream")  # noqa: TRY003

    def resources(self, value: PdfObject | None) -> None:
        from pypdf.generic import DictionaryObject, NullObject, StreamObject

        if value is None:
            return
        value = value.get_object()
        if isinstance(value, NullObject) or id(value) in self.seen:
            return
        self.seen.add(id(value))
        if not isinstance(value, DictionaryObject):
            raise TypeError("Invalid PDF text resources")  # noqa: TRY003
        self.fonts(value.get("/Font"))
        objects = value.get("/XObject", DictionaryObject()).get_object()
        if isinstance(objects, DictionaryObject):
            for reference in objects.values():
                form = reference.get_object()
                if (
                    isinstance(form, StreamObject)
                    and form.get("/Subtype", NullObject()).get_object() == "/Form"
                    and id(form) not in self.seen
                ):
                    self.stream(form)
                    self.resources(form.get("/Resources", value))

    def calls(self, contents: ContentStream | None, resources: PdfObject | None, active: set[int]) -> None:
        """Validate invoked XObjects without mistaking shared resources for recursion."""
        from pypdf.generic import ContentStream, DictionaryObject, NameObject

        if contents is None:
            return
        resources = DictionaryObject() if resources is None else resources.get_object()
        for operands, operator in contents.operations:
            if operator != b"Do":
                continue
            if len(operands) != 1 or not isinstance(operands[0], NameObject):
                raise ValueError("Invalid PDF XObject invocation")  # noqa: TRY003
            target = _invoked_xobject(resources, operands[0])
            subtype = target["/Subtype"]
            if subtype == "/Image":
                continue  # Image pixels are outside this text-only parser's contract.
            if subtype != "/Form":
                raise ValueError("Unsupported PDF XObject subtype")  # noqa: TRY003
            if id(target) in active:
                raise ValueError("Cyclic PDF Form XObject invocation")  # noqa: TRY003
            inherited = target.get("/Resources", resources).get_object()
            key = (id(target), id(inherited))
            if key not in self.checked_calls:
                self.calls(ContentStream(target, contents.pdf), inherited, active | {id(target)})
                self.checked_calls.add(key)

    def fonts(self, value: PdfObject | None) -> None:
        from pypdf.generic import DictionaryObject, StreamObject

        if value is None:
            return
        fonts = value.get_object()
        if isinstance(fonts, DictionaryObject):
            for font in fonts.values():
                font = font.get_object()
                if isinstance(font, DictionaryObject):
                    mapping = font.get("/ToUnicode")
                    if mapping is not None and isinstance(mapping.get_object(), StreamObject):
                        self.stream(mapping)


def _invoked_xobject(resources: PdfObject | None, name: NameObject) -> StreamObject:
    """Resolve a Do operand without accepting pypdf's missing-object fallback."""
    from pypdf.generic import DictionaryObject, StreamObject

    if not isinstance(resources, DictionaryObject):
        raise TypeError("PDF XObject invocation has no resource dictionary")  # noqa: TRY003
    objects = resources["/XObject"]
    if not isinstance(objects, DictionaryObject):
        raise TypeError("Invalid PDF XObject resources")  # noqa: TRY003
    target = objects[name]
    if not isinstance(target, StreamObject):
        raise TypeError("PDF XObject must be a stream")  # noqa: TRY003
    return target


def _validate_compression(stream: StreamObject) -> None:
    from pypdf.filters import decode_stream_data
    from pypdf.generic import ArrayObject, NameObject, StreamObject

    filters = stream.get("/Filter")
    if filters is None:
        return
    filters = filters.get_object()
    filters = tuple(filters) if isinstance(filters, ArrayObject) else (filters,)
    for index, name in enumerate(filters):
        if name.get_object() not in {"/FlateDecode", "/Fl"}:
            continue
        raw = StreamObject.get_data(stream)
        if index:
            prefix = StreamObject()
            prefix.update(stream)
            prefix.set_data(raw)
            prefix[NameObject("/Filter")] = ArrayObject(filters[:index])
            parameters = stream.get("/DecodeParms")
            if parameters is not None and isinstance(parameters.get_object(), ArrayObject):
                prefix[NameObject("/DecodeParms")] = ArrayObject(parameters.get_object()[:index])
            raw = decode_stream_data(prefix)
        _validate_deflate(raw)


def _validate_deflate(raw: bytes) -> None:
    from pypdf import get_configuration

    decoder = zlib.decompressobj()
    total = 0
    bound = get_configuration().zlib_maximum_output_length
    while True:
        block = decoder.decompress(raw, max_length=65536)
        total += len(block)
        if bound and total > bound:
            raise ValueError("PDF text stream exceeds decompression limit")  # noqa: TRY003
        if decoder.eof:
            return
        raw = decoder.unconsumed_tail
        if not raw and not block:
            raise ValueError("Incomplete compressed PDF text stream")  # noqa: TRY003

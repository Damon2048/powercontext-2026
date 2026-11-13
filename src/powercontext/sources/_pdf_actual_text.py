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

"""Recover marked replacement text without changing original glyph widths.

An extraction-only copy gives each marked span a private character mapping.
The original glyph bytes, widths and positioning operators remain intact;
only after extraction are span markers replaced by their ActualText strings.
"""

from __future__ import annotations

import re
from codecs import lookup
from copy import copy
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pypdf import PageObject
    from pypdf.generic import ContentStream, DecodedStreamObject, DictionaryObject, NameObject, PdfObject, StreamObject


@dataclass
class _Replacement:
    marker: str


@dataclass
class _FontVariant:
    name: NameObject
    original: DictionaryObject
    cmap: DecodedStreamObject
    marker: str
    codes: set[bytes] = field(default_factory=set)


def recover_actual_text(page: PageObject, plain: str) -> str | None:
    """Extract marked spans through private mappings, leaving shared resources intact."""
    contents = page.get_contents()
    resources = page.get("/Resources")
    if contents is None or resources is None:
        return None
    raw = contents.get_data()
    if b"BDC" not in raw and b"Do" not in raw:
        return None
    from pypdf.generic import NameObject

    replacements: dict[str, str] = {}
    rewritten, resource_copy, changed = _rewrite(
        contents, resources.get_object(), page.pdf, set(), replacements, set(plain)
    )
    if not changed:
        return None
    result = copy(page)
    result[NameObject("/Contents")] = rewritten
    result[NameObject("/Resources")] = resource_copy
    text = result.extract_text() or ""
    # Geometry can insert whitespace between the glyphs of one replacement.
    # Consume only its internal whitespace; spacing to unmarked text survives.
    pattern = "|".join(re.escape(marker) + r"(?:\s*" + re.escape(marker) + ")*" for marker in replacements)
    return re.sub(pattern, lambda match: replacements[match[0][0]], text)


def _actual_text(value: PdfObject | None, properties: DictionaryObject) -> str | None:
    from pypdf.generic import ByteStringObject, DictionaryObject, NameObject, TextStringObject, create_string_object

    if value is None:
        return None
    value = value.get_object()
    if isinstance(value, NameObject):
        value = properties.get(value, DictionaryObject()).get_object()
    if not isinstance(value, DictionaryObject):
        return None
    actual = value.get("/ActualText")
    if actual is not None:
        actual = actual.get_object()
    if isinstance(actual, ByteStringObject):
        actual = create_string_object(bytes(actual))
    return str(actual) if isinstance(actual, TextStringObject) else None


def _replacement(actual: str, replacements: dict[str, str], forbidden: set[str]) -> _Replacement:
    point = 0xF0000 + len(replacements)
    while chr(point) in forbidden or chr(point) in replacements:
        point += 1
    marker = chr(point)
    replacements[marker] = actual
    return _Replacement(marker)


def _glyph_codes(font: DictionaryObject, raw: bytes) -> set[bytes]:
    """Address pypdf's decoded glyph keys without changing the content bytes."""
    from pypdf._cmap import get_encoding
    from pypdf.generic import NameObject, NullObject

    encoding = font.get("/Encoding", NullObject()).get_object()
    if font.get("/Subtype") == "/Type0" and isinstance(encoding, NameObject):
        codec, _ = get_encoding(font)
        if isinstance(codec, str):
            try:
                lookup(codec)
            except LookupError:
                # An unsupported CMap name is returned verbatim by pypdf;
                # its embedded ToUnicode ranges remain usable below.
                pass
            else:
                # Named CMaps need not embed code-space ranges. pypdf decodes
                # these bytes before the ToUnicode lookup, so GBK and Shift-JIS
                # mappings must address decoded keys rather than raw codes.
                return {
                    character.encode("utf-16-be", "surrogatepass") for character in raw.decode(codec, "surrogatepass")
                }

    ranges = _code_space_ranges(font)
    if not ranges:
        if font.get("/Subtype") == "/Type0" and font.get("/Encoding") not in ("/Identity-H", "/Identity-V"):
            raise ValueError("ActualText composite font must declare its code space")  # noqa: TRY003
        width = 2 if font.get("/Subtype") == "/Type0" else 1
        ranges = [(b"\x00" * width, b"\xff" * width)]
    codes = set()
    offset = 0
    while offset < len(raw):
        for low, high in ranges:
            code = raw[offset : offset + len(low)]
            if len(code) == len(low) == len(high) and low <= code <= high:
                codes.add(code)
                offset += len(code)
                break
        else:
            raise ValueError("ActualText glyph is outside the font code space")  # noqa: TRY003
    return codes


def _code_space_ranges(font: DictionaryObject) -> list[tuple[bytes, bytes]]:
    """Read embedded source-code boundaries independently of Unicode destinations."""
    from pypdf.generic import StreamObject

    ranges: list[tuple[bytes, bytes]] = []
    for name in ("/ToUnicode", "/Encoding"):
        mapping = font.get(name)
        if mapping is None or not isinstance(mapping.get_object(), StreamObject):
            continue
        data = re.sub(rb"%[^\r\n]*", b"", mapping.get_object().get_data())
        for block in re.findall(rb"begincodespacerange\b(.*?)endcodespacerange", data, re.DOTALL):
            ranges.extend(
                (bytes.fromhex(low.decode()), bytes.fromhex(high.decode()))
                for low, high in re.findall(rb"<([a-fA-F0-9]+)>\s*<([a-fA-F0-9]+)>", block)
            )
        if ranges:
            break
    return ranges


def _finish_cmap(variant: _FontVariant) -> None:
    from pypdf.generic import StreamObject

    original = variant.original.get("/ToUnicode")
    base = (
        original.get_object().get_data()
        if original is not None and isinstance(original.get_object(), StreamObject)
        else b""
    )
    end = re.search(rb"\bendcmap\b", base)
    if end is None:
        widths = sorted({len(code) for code in variant.codes})
        spaces = b"\n".join(b"<" + b"00" * width + b"> <" + b"ff" * width + b">" for width in widths)
        base = (
            b"begincmap\n"
            + str(len(widths)).encode()
            + b" begincodespacerange\n"
            + spaces
            + b"\nendcodespacerange\nendcmap"
        )
        end = re.search(rb"\bendcmap\b", base)
    assert end is not None  # noqa: S101 - the fallback above always creates endcmap
    target = variant.marker.encode("utf-16-be").hex().encode()
    codes = sorted(variant.codes)
    overrides = []
    for start in range(0, len(codes), 100):
        block = codes[start : start + 100]
        pairs = b"\n".join(b"<" + code.hex().encode() + b"> <" + target + b">" for code in block)
        overrides.append(str(len(block)).encode() + b" beginbfchar\n" + pairs + b"\nendbfchar\n")
    variant.cmap.set_data(base[: end.start()] + b"\n" + b"".join(overrides) + base[end.start() :])


def _rewrite(  # noqa: C901 - interpret marked content, text state and Form invocations together
    contents: StreamObject,
    resources: DictionaryObject,
    reader: Any,
    ancestors: set[int],
    replacements: dict[str, str],
    forbidden: set[str],
    inherited: _Replacement | None = None,
    inherited_font: tuple[DictionaryObject, PdfObject] | None = None,
) -> tuple[ContentStream, DictionaryObject, bool]:
    from pypdf.generic import ContentStream, DecodedStreamObject, DictionaryObject, NameObject, NullObject, StreamObject

    result = ContentStream(contents, reader, forced_encoding="bytes")
    result.update({key: value for key, value in contents.items() if key not in {"/Filter", "/DecodeParms", "/Length"}})
    resource_copy = DictionaryObject(resources)
    properties = resources.get("/Properties", DictionaryObject()).get_object()
    forms = DictionaryObject(resources.get("/XObject", DictionaryObject()).get_object())
    fonts = DictionaryObject(resources.get("/Font", DictionaryObject()).get_object())
    variants: dict[tuple[str, str], _FontVariant] = {}
    frames: list[_Replacement | None] = []
    font_name, font_size = "", None
    saved = []
    operations = []
    if inherited_font is not None:
        # Forms inherit the selected font object, even when their own resource
        # dictionary binds the caller's font name to a different font. pypdf
        # extracts Forms independently, so make that inherited state explicit.
        font_name = f"/PowerContextInheritedFont{len(fonts)}"
        while font_name in fonts:
            font_name += "_"
        font, font_size = inherited_font
        fonts[NameObject(font_name)] = font
        operations.append(([NameObject(font_name), font_size], b"Tf"))
    changed = False
    for operands, operator in result.operations:
        if operator == b"Tf":
            font_name, font_size = str(operands[0]), operands[1]
        elif operator == b"q":
            saved.append((font_name, font_size))
        elif operator == b"Q" and saved:
            font_name, font_size = saved.pop()
        elif operator in (b"BDC", b"BMC"):
            actual = _actual_text(operands[-1], properties) if operator == b"BDC" else None
            frames.append(None if actual is None else _replacement(actual, replacements, forbidden))
        elif operator == b"EMC" and frames:
            frames.pop()
        active = inherited or next((frame for frame in frames if frame is not None), None)
        if operator in (b"Tj", b"TJ", b"'", b'"') and active is not None and font_name in fonts:
            key = (active.marker, font_name)
            variant = variants.get(key)
            if variant is None:
                font = fonts[font_name].get_object()
                if not isinstance(font, DictionaryObject):
                    raise ValueError("ActualText text references an invalid font")  # noqa: TRY003
                name = NameObject(f"/PowerContextActualText{len(fonts)}")
                while name in fonts:
                    name = NameObject(str(name) + "_")
                cmap = DecodedStreamObject()
                clone = DictionaryObject(font)
                clone[NameObject("/ToUnicode")] = cmap
                fonts[name] = clone
                variant = variants[key] = _FontVariant(name, font, cmap, active.marker)
            strings = operands[0] if operator == b"TJ" else (operands[-1],)
            for value in strings:
                if isinstance(value, bytes):
                    variant.codes.update(_glyph_codes(variant.original, value))
            operations.append(([variant.name, font_size], b"Tf"))
            operations.append((operands, operator))
            operations.append(([NameObject(font_name), font_size], b"Tf"))
            changed = True
            continue
        if operator == b"Do" and operands:
            form = forms.get(operands[0])
            if form is not None:
                form = form.get_object()
            if (
                isinstance(form, StreamObject)
                and form.get("/Subtype", NullObject()).get_object() == "/Form"
                and id(form) not in ancestors
            ):
                caller_font = fonts.get(font_name)
                if caller_font is not None:
                    caller_font = caller_font.get_object()
                rewritten, nested_resources, nested_changed = _rewrite(
                    form,
                    form.get("/Resources", resources).get_object(),
                    reader,
                    ancestors | {id(form)},
                    replacements,
                    forbidden,
                    active,
                    (caller_font, font_size)
                    if isinstance(caller_font, DictionaryObject) and font_size is not None
                    else None,
                )
                if nested_changed:
                    rewritten[NameObject("/Resources")] = nested_resources
                    name = NameObject(f"/PowerContextActualText{len(forms)}")
                    while name in forms:
                        name = NameObject(str(name) + "_")
                    forms[name] = rewritten
                    operands = [name]
                    changed = True
        operations.append((operands, operator))
    for variant in variants.values():
        _finish_cmap(variant)
    result.operations = operations
    if changed:
        resource_copy[NameObject("/XObject")] = forms
        resource_copy[NameObject("/Font")] = fonts
    return result, resource_copy, changed

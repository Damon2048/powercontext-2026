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

"""Recover explicit PDF replacement text for otherwise unmapped glyphs.

The NUL-mapping recovery strategy is informed by the Apache-2.0 implementation
in miruikediyikeai/oceanbase-powercontext, revision
9d0da07ac95ae1276582880f7ea3ac995215b21a, src/powercontext/sources/pdf_pages.py.
"""

from __future__ import annotations

import re
from copy import copy
from typing import TYPE_CHECKING, Any

if TYPE_CHECKING:
    from pypdf import PageObject
    from pypdf.generic import ContentStream, DictionaryObject


def recover_actual_text(page: PageObject) -> PageObject:
    """Use only unambiguous marked text, without mutating shared PDF resources."""
    contents = page.get_contents()
    resources = page.get("/Resources")
    if contents is None or resources is None:
        return page
    from pypdf.generic import NameObject

    recovered = copy(page)
    recovered[NameObject("/Resources")] = _resources(resources.get_object(), contents, page.pdf, set())
    return recovered


def _resources(
    resources: DictionaryObject, contents: ContentStream, reader: Any, ancestors: set[int]
) -> DictionaryObject:
    from pypdf.generic import ContentStream, DecodedStreamObject, DictionaryObject, NameObject, StreamObject

    result = DictionaryObject(resources)
    fonts = DictionaryObject(resources.get("/Font", DictionaryObject()).get_object())
    mappings = _marked_glyphs(contents, resources.get("/Properties", DictionaryObject()).get_object())
    for (font_name, glyph), values in mappings.items():
        if len(values) != 1 or font_name not in fonts:
            continue
        font = fonts[font_name].get_object()
        if not isinstance(font, DictionaryObject):
            continue
        cmap = font.get("/ToUnicode")
        if cmap is None or not isinstance(cmap.get_object(), StreamObject):
            continue
        original = cmap.get_object().get_data()
        updated = _replace_null_mapping(original, glyph, next(iter(values)))
        if updated != original:
            font_copy = DictionaryObject(font)
            stream = DecodedStreamObject()
            stream.set_data(updated)
            font_copy[NameObject("/ToUnicode")] = stream
            fonts[NameObject(font_name)] = font_copy
    result[NameObject("/Font")] = fonts
    forms = DictionaryObject(resources.get("/XObject", DictionaryObject()).get_object())
    for name, reference in tuple(forms.items()):
        form = reference.get_object()
        if not isinstance(form, StreamObject) or form.get("/Subtype") != "/Form" or id(form) in ancestors:
            continue
        form_copy = copy(form)
        form_copy[NameObject("/Resources")] = _resources(
            form.get("/Resources", resources).get_object(), ContentStream(form, reader), reader, ancestors | {id(form)}
        )
        forms[name] = form_copy
    result[NameObject("/XObject")] = forms
    return result


def _replace_null_mapping(cmap: bytes, glyph: bytes, actual: str) -> bytes:
    # A bfchar pair is distinct from a bfrange triple: matching arbitrary hex
    # pairs can accidentally rewrite a range's end code and corrupt other glyphs.
    pair = re.compile(rb"<" + glyph.hex().encode() + rb">\s*<0000>", re.IGNORECASE)
    replacement = b"<" + glyph.hex().encode() + b"> <" + actual.encode("utf-16-be").hex().encode() + b">"

    def block(match: re.Match[bytes]) -> bytes:
        return match[1] + pair.sub(replacement, match[2]) + match[3]

    return re.sub(rb"(\d+\s+beginbfchar\b)(.*?)(endbfchar)", block, cmap, flags=re.DOTALL)


def _marked_glyphs(contents: ContentStream, properties: DictionaryObject) -> dict[tuple[str, bytes], set[str]]:  # noqa: C901 - interpret the marked-content and graphics-state stacks together
    from pypdf.generic import DictionaryObject, NameObject, TextStringObject

    mappings: dict[tuple[str, bytes], set[str]] = {}
    spans: list[tuple[str | None, list[tuple[str, bytes]]]] = []
    font = ""
    saved: list[str] = []
    for args, operator in contents.operations:
        if operator == b"Tf":
            font = str(args[0])
        elif operator == b"q":
            saved.append(font)
        elif operator == b"Q" and saved:
            font = saved.pop()
        elif operator in (b"BDC", b"BMC"):
            prop = args[-1].get_object()
            if isinstance(prop, NameObject):
                prop = properties.get(prop, DictionaryObject()).get_object()
            actual = prop.get("/ActualText") if isinstance(prop, DictionaryObject) else None
            spans.append((str(actual) if isinstance(actual, TextStringObject) else None, []))
        elif operator in (b"Tj", b"TJ", b"'", b'"') and spans:
            strings = args[0] if operator == b"TJ" else (args[-1],)
            for value in strings:
                raw = value.original_bytes if isinstance(value, TextStringObject) else value
                if isinstance(raw, bytes) and raw:
                    for _, glyphs in spans:
                        glyphs.append((font, raw))
        elif operator == b"EMC" and spans:
            actual, glyphs = spans.pop()
            if actual and len(glyphs) == 1 and len(glyphs[0][1]) <= 2:
                mappings.setdefault(glyphs[0], set()).add(actual)
    return mappings

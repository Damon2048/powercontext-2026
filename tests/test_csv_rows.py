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
import csv
import io
import json

import pytest

from powercontext.sources import (
    TEXT_EVIDENCE_PROJECTION_KEY,
    SourceDefinitionManifest,
    SourceDefinitionRegistry,
    SourceMaterialization,
    SourceObservation,
    TextEvidence,
    manifest_for_definition,
    project_source_for_transport,
)
from powercontext.sources.csv_rows import (
    CSV_ROW_SOURCE_DEFINITION,
    CSVDocumentInput,
    CSVRowInput,
    CSVRowSource,
    csv_row_source_id,
    parse_csv_document,
)


@pytest.mark.parametrize("newline", ["\n", "\r", "\r\n"])
def test_csv_preserves_header_order_and_every_string_through_transport(newline: str) -> None:
    columns = ("z", " id ", "a", "empty", "bool", "date")
    values = ('中文, first\r\nsecond\rthird\n"quoted"', " 001 ", "0001.00", "", "false", "2026-01-02")
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator=newline, quoting=csv.QUOTE_ALL)
    writer.writerow(columns)
    writer.writerow(values)
    document = CSVDocumentInput(
        document_id="表格:airports/%",
        primary_key=" id ",
        content=b"\xef\xbb\xbf" + output.getvalue().encode("utf-8"),
    )
    rows = parse_csv_document(document)
    assert isinstance(rows, tuple)
    assert len(rows) == 1
    assert rows[0].columns == columns
    assert rows[0].values == values

    registry = SourceDefinitionRegistry((CSV_ROW_SOURCE_DEFINITION,))

    async def round_trip() -> None:
        source = await registry.resolve(rows[0])
        assert isinstance(source, CSVRowSource)
        assert source.materialization is SourceMaterialization.CAPTURED
        restored = CSVRowSource.model_validate_json(source.model_dump_json())
        assert await registry.read(restored) == rows[0]
        manifest = manifest_for_definition(CSV_ROW_SOURCE_DEFINITION)
        assert SourceDefinitionManifest.model_validate_json(manifest.model_dump_json(by_alias=True)) == manifest
        assert (manifest.name, manifest.version) == ("csv-row", "1")
        observation = project_source_for_transport(registry, restored)
        observation = SourceObservation.model_validate_json(observation.model_dump_json())
        evidence = TextEvidence.model_validate(observation.projection(TEXT_EVIDENCE_PROJECTION_KEY))
        expected_row = dict(zip(columns, values, strict=True))
        assert evidence.source_type == "csv-row"
        assert evidence.source_id == source.name == source.source_id
        assert evidence.content == json.dumps(expected_row, ensure_ascii=False, separators=(",", ":"))
        assert evidence.metadata == {
            "document_id": document.document_id,
            "primary_key": " id ",
            "primary_key_value": " 001 ",
            "columns": list(columns),
            "row": expected_row,
        }
        assert list(json.loads(evidence.content)) == list(columns)
        projected_row = evidence.metadata["row"]
        assert isinstance(projected_row, dict)
        assert list(projected_row) == list(columns)

    asyncio.run(round_trip())


@pytest.mark.parametrize(
    "content",
    [
        b"",
        b"\xef\xbb\xbf",
        b"\nid,name\n1,one\n",
        b'"",name\n1,one\n',
        b"id, \t\n1,one\n",
        b"id,name,id\n1,one,1\n",
        b"id,name\n1,one\n2\n",
        b"id,name\n1,one\n2,two,extra\n",
        b"id,name\n1,one\n1,duplicate\n",
        b"id,name\n1,one\n,empty\n",
        b"id,name\n1,one\n \t,blank\n",
        b'id,name\n1,one\n2,"unclosed\n',
        b'id,name\n1,one\n2,"closed"junk\n',
        b'id,name\n1,one\n2,"escaped""\n',
        b"id,name\n1,one\n2,invalid-\xff\n",
        b"id,name\n1,one\n2,overlong-\xc0\xaf\n",
        b"id,name\n1,one\n2,surrogate-\xed\xa0\x80\n",
    ],
)
def test_document_errors_fail_atomically_instead_of_exposing_a_partial_iterator(content: bytes) -> None:
    with pytest.raises(ValueError):
        parse_csv_document(CSVDocumentInput(document_id="airports", primary_key="id", content=content))


@pytest.mark.parametrize("document_id", ["", " ", " leading", "trailing\n", "\tdoc"])
def test_invalid_document_identity_fails_even_without_data_records(document_id: str) -> None:
    with pytest.raises(ValueError):
        parse_csv_document(CSVDocumentInput(document_id=document_id, primary_key="id", content=b"id,name\n"))
    with pytest.raises(ValueError):
        csv_row_source_id(document_id, "key")


@pytest.mark.parametrize("primary_key", ["", "id", " id", "id ", " ID "])
def test_primary_key_must_match_the_untrimmed_header(primary_key: str) -> None:
    with pytest.raises(ValueError):
        parse_csv_document(CSVDocumentInput(document_id="doc", primary_key=primary_key, content=b" id ,name\n1,x\n"))


def test_distinct_header_spellings_and_keys_are_not_normalized() -> None:
    rows = parse_csv_document(
        CSVDocumentInput(
            document_id="doc",
            primary_key=" id ",
            content="id, id ,ID\n001, key ,false\n002,key ,False\n003,KEY,0\n004,é,1\n005,é,2\n".encode(),
        )
    )
    assert [row.primary_key_value for row in rows] == [" key ", "key ", "KEY", "é", "é"]
    assert all(row.columns == ("id", " id ", "ID") for row in rows)
    assert len({csv_row_source_id(row.document_id, row.primary_key_value) for row in rows}) == 5


def test_only_completely_empty_records_are_skipped() -> None:
    rows = parse_csv_document(
        CSVDocumentInput(document_id="doc", primary_key="id", content=b'id,note\r\n\r\n1,"a\r\n\r\nb"\r\n\r\n')
    )
    assert rows[0].values == ("1", "a\r\n\r\nb")
    assert parse_csv_document(CSVDocumentInput(document_id="doc", primary_key="id", content=b"id\n\n\n")) == ()
    for content in (b'id\n""\n', b"id\n \n", b"id,note\n,\n", b"id,note\n \n"):
        with pytest.raises(ValueError):
            parse_csv_document(CSVDocumentInput(document_id="doc", primary_key="id", content=content))


def test_unquoted_quotes_follow_standard_csv_reader_semantics() -> None:
    rows = parse_csv_document(
        CSVDocumentInput(document_id="doc", primary_key="id", content=b'id,note\n1,un"quoted\n2, after space\n')
    )
    assert [row.values for row in rows] == [("1", 'un"quoted'), ("2", " after space")]


def test_identity_is_delimiter_safe_and_enforces_the_encoded_length() -> None:
    assert csv_row_source_id("doc:part", "key/%") == "csv:doc%3Apart:key%2F%25"
    assert csv_row_source_id("doc:part", "key") != csv_row_source_id("doc", "part:key")
    assert csv_row_source_id("doc", "key%2F") != csv_row_source_id("doc", "key/")
    assert len(csv_row_source_id("d", "x" * 250)) == 256
    assert len(csv_row_source_id("d", "界" * 27 + "x" * 7)) == 256
    for key in ("", " \t", "x" * 251, "界" * 28):
        with pytest.raises(ValueError):
            csv_row_source_id("d", key)
    with pytest.raises(ValueError):
        parse_csv_document(
            CSVDocumentInput(document_id="d", primary_key="id", content=b"id\nvalid\n" + b"x" * 251 + b"\n")
        )


@pytest.mark.parametrize(
    "changes",
    [
        {"values": ("1",)},
        {"columns": ("id", "id")},
        {"primary_key_value": "different"},
    ],
)
def test_independently_supplied_rows_cannot_describe_inconsistent_records(changes: dict[str, object]) -> None:
    record = {
        "document_id": "doc",
        "primary_key": "id",
        "primary_key_value": "1",
        "columns": ("id", "name"),
        "values": ("1", "one"),
    }
    with pytest.raises(ValueError):
        CSVRowInput.model_validate(record | changes)

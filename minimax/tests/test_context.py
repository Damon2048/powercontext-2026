"""Observable persistence, updated specifications and state reuse, without model mocks."""

import json
import os
import subprocess
import sys

import pytest

from sdd_context.cli import context, initialize
from sdd_context.index import EngineeringIndex, write_json
from sdd_context.verification import verify


def test_seekdb_reimport_uses_changed_spec_and_removes_deleted_sources(tmp_path):
    root = initialize(tmp_path)
    spec = root / "specs" / "status.md"
    spec.write_bytes(spec.read_bytes().replace(b"\n", b"\r\n"))
    index = EngineeringIndex(tmp_path)
    index.ingest(root)
    original = index.search(root, "status filtering")
    assert {"ORD-STATUS", "CODE-ORDERS", "TEST-STATUS"} <= {s["doc_id"] for s in original}
    spec.write_text(spec.read_text(encoding="utf-8") + "\nSPEC-UPDATE-真实内容\n", encoding="utf-8")
    with pytest.raises(ValueError, match="run ingest first"):
        index.search(root, "status filtering")
    manifest = json.loads((root / "sources.json").read_text(encoding="utf-8"))
    write_json(root / "sources.json", [s for s in manifest if s["id"] != "SHIP-ETA"])
    index.ingest(root)
    changed = next(s for s in index.search(root, "status filtering") if s["doc_id"] == "ORD-STATUS")
    assert "SPEC-UPDATE-真实内容" in changed["body"]
    assert changed["sha256"] != next(s for s in original if s["doc_id"] == "ORD-STATUS")["sha256"]
    assert index.search(root, "shipping delivery carrier eta") == []


def test_powercontext_fresh_process_reads_and_uses_task_progress(tmp_path):
    root = initialize(tmp_path)
    EngineeringIndex(tmp_path).ingest(root)
    initial = context(tmp_path)
    assert initial["progress"] is None
    payload = {
        "status": "verified",
        "done": ["Known verification"],
        "todo": [],
        "verification": {"exit_code": 0},
        "source_versions": {s["doc_id"]: s["sha256"] for s in initial["sources"]},
    }
    write_json(tmp_path / "progress.json", payload)

    def invoke(*args):
        result = subprocess.run(
            [sys.executable, "-m", "sdd_context", "--work", str(tmp_path), *args],
            check=True,
            capture_output=True,
            text=True,
            timeout=90,
            env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"},
        )
        return json.loads(result.stdout)

    written = invoke("state", "--file", str(tmp_path / "progress.json"))
    recovered = invoke("context")
    assert recovered["powercontext"]["memory_ref"] == written["memory_ref"]
    assert recovered["progress"]["done"] == ["Known verification"]
    assert "already complete" in recovered["next_action"]
    spec = root / "specs" / "status.md"
    spec.write_text(spec.read_text(encoding="utf-8") + "\nUpdated requirement.\n", encoding="utf-8")
    invoke("ingest")
    updated = invoke("context")
    assert updated["progress"]["done"] == ["Known verification"]
    assert not updated["progress_matches_current_sources"]
    assert "revalidate" in updated["next_action"]


def test_baseline_fails_only_target_behavior_and_regression_passes(tmp_path):
    root = initialize(tmp_path)
    record = verify(root, tmp_path / "evidence", "before")
    assert record["suites"]["target"]["exit_code"] == 1
    assert record["suites"]["target"]["failures"] == 9
    assert record["suites"]["target"]["errors"] == 0
    assert record["suites"]["regression"]["exit_code"] == 0

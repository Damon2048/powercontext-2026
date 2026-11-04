"""Run the submitted workflow in separate processes and collect reviewable evidence."""

from __future__ import annotations

import argparse
import difflib
import importlib.metadata
import json
import os
import shutil
import subprocess
import sys
from pathlib import Path

from dotenv import load_dotenv

from sdd_context.index import digest, write_json
from sdd_context.verification import require_transition

BASE = Path(__file__).resolve().parents[1]


def run(work: Path, mode: str) -> dict:
    if work.exists():
        raise ValueError("Use a new work directory so initialization starts from empty state")
    evidence = work / "evidence"
    commands = []

    def invoke(*args: str) -> dict:
        command = [sys.executable, "-m", "sdd_context", "--work", str(work), *args]
        result = subprocess.run(
            command, capture_output=True, text=True, timeout=240, env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}
        )
        evidence.mkdir(parents=True, exist_ok=True)
        commands.append({"command": command, "exit_code": result.returncode})
        write_json(evidence / "commands.json", commands)
        if result.returncode:
            raise ValueError(f"Command {args[0]} failed: {result.stderr[-2000:]}")
        return json.loads(result.stdout)

    invoke("init")
    root = work / "project"
    invoke("ingest")
    before = invoke("verify", "--label", "before")
    initial = invoke("context")
    if initial["progress"] is not None:
        raise ValueError("PowerContext was not initially empty")
    missing = set(initial["task"]["required_sources"]) - {s["doc_id"] for s in initial["sources"]}
    if missing:
        raise ValueError(f"Missing required retrieved sources: {sorted(missing)}")
    write_json(evidence / "initial-context.json", initial)
    pending = {
        "status": "in_progress",
        "done": ["Imported specs, code, tests and initial data", "Reproduced target bug"],
        "todo": ["Implement status filtering with MiniMax", "Run target and regression tests"],
        "verification": before,
        "source_versions": {s["doc_id"]: s["sha256"] for s in initial["sources"]},
    }
    pending_path = work / "pending.json"
    write_json(pending_path, pending)
    invoke("state", "--file", str(pending_path))
    resumed = invoke("context")
    if resumed["progress"]["status"] != "in_progress":
        raise ValueError("Task state was not recovered by the new CLI process")
    write_json(evidence / "resumed-context.json", resumed)
    if mode == "live":
        invoke("generate")
    else:
        original_evidence = BASE / "evidence" / "live"
        original_edit = json.loads((original_evidence / "minimax-edit.json").read_text(encoding="utf-8"))
        source = (BASE / "example" / "after" / "orders.py").read_bytes()
        if digest((root / "orders.py").read_bytes()) != original_edit["before_sha256"]:
            raise ValueError("Before snapshot does not match recorded MiniMax input")
        if digest(source) != original_edit["after_sha256"]:
            raise ValueError("After snapshot does not match recorded MiniMax output")
        (root / "orders.py").write_bytes(source)
        write_json(
            evidence / "replayed-edit.json",
            {**original_edit, "mode": "replay", "note": "Applied the recorded MiniMax edit; no new model request made"},
        )
    after = invoke("verify", "--label", "after")
    require_transition(before, after)
    invoke("ingest")
    updated = invoke("context")
    completed = {
        "status": "verified",
        "done": ["Applied MiniMax code edit", "Target and regression tests passed"],
        "todo": [],
        "verification": after,
        "source_versions": {s["doc_id"]: s["sha256"] for s in updated["sources"]},
    }
    completed_path = work / "completed.json"
    write_json(completed_path, completed)
    invoke("state", "--file", str(completed_path))
    final = invoke("context")
    if final["progress"]["status"] != "verified" or not final["progress_matches_current_sources"]:
        raise ValueError("Verified task state was not reused after restarting")
    if "already complete" not in final["next_action"]:
        raise ValueError("Recovered task state did not influence next action")
    write_json(evidence / "final-context.json", final)
    # Demonstrate changed specifications are actually re-imported and invalidate prior certification.
    marker = "SDD-REIMPORT: 返回记录仅包含输入中已有字段；不得注入筛选辅助字段。"
    spec = root / "specs" / "status.md"
    spec.write_text(spec.read_text(encoding="utf-8") + "\n" + marker + "\n", encoding="utf-8")
    invoke("ingest")
    changed = invoke("context")
    selected = next(s for s in changed["sources"] if s["doc_id"] == "ORD-STATUS")
    if marker not in selected["body"] or changed["progress_matches_current_sources"]:
        raise ValueError("Changed specification was not used or old validation was treated as current")
    write_json(evidence / "changed-spec-context.json", changed)
    patch = "".join(
        difflib.unified_diff(
            (BASE / "example" / "before" / "orders.py").read_text(encoding="utf-8").splitlines(keepends=True),
            (root / "orders.py").read_text(encoding="utf-8").splitlines(keepends=True),
            fromfile="before/orders.py",
            tofile="after/orders.py",
        )
    )
    (evidence / "code.diff").write_text(patch, encoding="utf-8")
    for filename in ("database.jsonl", "powercontext.jsonl"):
        shutil.copy2(work / filename, evidence / filename)
    summary = {
        "mode": mode,
        "required_sources": sorted(initial["task"]["required_sources"]),
        "target_before": before["suites"]["target"],
        "target_after": after["suites"]["target"],
        "regression_before": before["suites"]["regression"],
        "regression_after": after["suites"]["regression"],
        "state_recovered_and_used": True,
        "updated_spec_used": True,
        "versions": {
            name: importlib.metadata.version(name)
            for name in ("powercontext", "pylibseekdb", "pymysql", "httpx", "pytest")
        },
    }
    write_json(evidence / "summary.json", summary)
    return summary


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mode", choices=("live", "replay"), default="replay")
    parser.add_argument(
        "--env-file", type=Path, help="Local credentials file; existing environment variables take priority"
    )
    parser.add_argument("--work", type=Path, required=True)
    parser.add_argument(
        "--export", type=Path, help="Copy this successful run's evidence to a fresh deliverable directory"
    )
    args = parser.parse_args()
    if args.env_file:
        if not args.env_file.is_file():
            parser.error("Environment file does not exist")
        load_dotenv(args.env_file, override=False)
    try:
        summary = run(args.work.resolve(), args.mode)
        if args.export:
            shutil.copytree(args.work.resolve() / "evidence", args.export.resolve())
        print(json.dumps(summary, ensure_ascii=False, indent=2))
    except (ValueError, FileNotFoundError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

"""CLI inputs and outputs for the standalone submission."""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sys
from pathlib import Path

from dotenv import load_dotenv

from sdd_context.agent import modify
from sdd_context.index import EngineeringIndex, write_json
from sdd_context.state import task_state
from sdd_context.verification import verify

PACKAGE = Path(__file__).resolve().parents[1]


def initialize(work: Path) -> Path:
    root = work / "project"
    if root.exists():
        raise ValueError("Project already exists; choose a fresh --work directory")
    root.mkdir(parents=True)
    for name in ("specs", "tests", "data"):
        shutil.copytree(PACKAGE / "example" / name, root / name, ignore=shutil.ignore_patterns("__pycache__"))
    for name in ("sources.json", "task.json"):
        shutil.copy2(PACKAGE / "example" / name, root / name)
    shutil.copy2(PACKAGE / "example" / "before" / "orders.py", root / "orders.py")
    (root / "pytest.ini").write_text("[pytest]\ntestpaths = tests\n", encoding="utf-8")
    return root


def context(work: Path, query: str | None = None) -> dict:
    root = work / "project"
    task = json.loads((root / "task.json").read_text(encoding="utf-8"))
    effective_query = query or task["query"]
    sources = EngineeringIndex(work).search(root, effective_query)
    saved = asyncio.run(task_state(work, task["id"]))
    state = saved["state"]
    # Old outcomes are useful progress, but never override current imported specifications.
    unchanged = state is not None and state.get("source_versions") == {s["doc_id"]: s["sha256"] for s in sources}
    output = {
        "task": task,
        "query": effective_query,
        "sources": sources,
        "progress": state,
        "progress_matches_current_sources": unchanged,
        "next_action": (
            "Review recorded verification; code modification is already complete for these exact sources."
            if unchanged and state.get("status") == "verified"
            else "Use current sources to implement or revalidate the task; prior results do not certify changed sources."
        ),
        "powercontext": {"scope_id": saved["scope_id"], "memory_ref": saved["memory_ref"]},
    }
    write_json(work / "context.json", output)
    return output


def main() -> None:
    parser = argparse.ArgumentParser(description="SDD context backed by seekdb + PowerContext; MiniMax code editing")
    parser.add_argument("--work", type=Path, default=PACKAGE / ".work")
    parser.add_argument(
        "--env-file", type=Path, help="Explicitly load local environment settings without printing them"
    )
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("init")
    commands.add_parser("ingest")
    read = commands.add_parser("context")
    read.add_argument("--query")
    save = commands.add_parser("state")
    save.add_argument("--file", type=Path, help="JSON status payload to append; omitted means read")
    commands.add_parser("generate")
    check = commands.add_parser("verify")
    check.add_argument("--label", choices=("before", "after"), required=True)
    args = parser.parse_args()
    if args.env_file:
        if not args.env_file.is_file():
            parser.error("Environment file does not exist")
        load_dotenv(args.env_file, override=False)
    work = args.work.resolve()
    root = work / "project"
    try:
        if args.command == "init":
            result = {"project": str(initialize(work))}
        elif args.command == "ingest":
            result = EngineeringIndex(work).ingest(root)
        elif args.command == "context":
            result = context(work, args.query)
        elif args.command == "state":
            task = json.loads((root / "task.json").read_text(encoding="utf-8"))
            new = None if args.file is None else json.loads(args.file.read_text(encoding="utf-8"))
            result = asyncio.run(task_state(work, task["id"], new))
        elif args.command == "generate":
            current = context(work)
            missing = set(current["task"]["required_sources"]) - {s["doc_id"] for s in current["sources"]}
            if missing:
                raise ValueError(f"Cannot generate without required sources: {sorted(missing)}")
            result = modify(current, root, work / "evidence")
        else:
            result = verify(root, work / "evidence", args.label)
        print(json.dumps(result, ensure_ascii=False, indent=2))
    except (ValueError, FileNotFoundError) as error:
        print(str(error), file=sys.stderr)
        raise SystemExit(1) from None


if __name__ == "__main__":
    main()

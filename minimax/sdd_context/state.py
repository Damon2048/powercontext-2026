"""Task progress lives in PowerContext Memory, read afresh by each CLI process."""

from __future__ import annotations

import json
from datetime import UTC, datetime
from pathlib import Path

from pydantic import BaseModel, ConfigDict

from powercontext.builtin.artifacts.memory import MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import BuiltinConfig, RememberMemoryRequest, open_builtin_runtime
from powercontext.builtin.scope import ScopeDraft

from sdd_context.index import write_json


class TaskProgress(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: str
    done: list[str]
    todo: list[str]
    verification: dict
    source_versions: dict[str, str]


async def task_state(work: Path, task_id: str, new: dict | None = None) -> dict:
    if new is not None:
        new = TaskProgress.model_validate(new).model_dump(mode="json")
    config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{work.resolve() / 'powercontext.db'}"))
    async with open_builtin_runtime(config) as runtime:
        if runtime.scopes is None:
            raise RuntimeError("The configured PowerContext runtime must support Scopes")
        scope = await runtime.scopes.create(
            ScopeDraft(
                title=f"SDD {task_id}",
                summary="Development progress and verification evidence",
                idempotency_key=task_id,
            )
        )
        memory = runtime.memory.for_scope(scope.scope_id)
        if new is not None:
            previous = await memory.list()
            payload = {"task_id": task_id, "saved_at": datetime.now(UTC).isoformat(), **new}
            result = await memory.remember(
                RememberMemoryRequest(
                    entries=(MemoryEntryInput(kind="task-state", text=json.dumps(payload, ensure_ascii=False)),),
                    expected_revision=None if previous.memory_ref is None else previous.memory_ref.revision,
                )
            )
            record = {
                "operation": "write",
                "scope_id": scope.scope_id,
                "memory_ref": result.memory_ref.model_dump(mode="json"),
                "state": payload,
            }
        else:
            page = await memory.list()
            entries = [entry for entry in page.entries if entry.entry.kind == "task-state"]
            states = [json.loads(entry.entry.text) for entry in entries]
            latest = max(states, key=lambda state: state["saved_at"]) if states else None
            record = {
                "operation": "read",
                "scope_id": scope.scope_id,
                "memory_ref": None if page.memory_ref is None else page.memory_ref.model_dump(mode="json"),
                "state": latest,
            }
    with (work / "powercontext.jsonl").open("a", encoding="utf-8") as output:
        output.write(json.dumps(record, ensure_ascii=False) + "\n")
    if new is not None:
        write_json(work / "last-state-write.json", record)
    return record

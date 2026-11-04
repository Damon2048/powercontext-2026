"""HTTP boundary used by Dify, with actual PowerContext-backed game state."""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import os
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, Form, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field
from powercontext.builtin.artifacts.memory import MemoryEntryInput
from powercontext.builtin.persistence.sqlite import SQLiteConfig
from powercontext.builtin.runtime import BuiltinConfig, RememberMemoryRequest, open_builtin_runtime
from powercontext.builtin.scope import ScopeDraft

from pawnshop.game import initial_state, play


class Player(BaseModel):
    passport: str = Field(min_length=8, max_length=64, pattern=r"^[a-zA-Z0-9_-]+$")


def create_app(data_dir: Path | None = None, api_key: str | None = None) -> FastAPI:
    directory = (data_dir or Path(os.environ.get("PAWNSHOP_DATA_DIR", ".work/powercontext"))).resolve()
    key = api_key or os.environ.get("PAWNSHOP_API_KEY", "")
    if len(key) < 24:
        raise ValueError("Set PAWNSHOP_API_KEY to at least 24 characters before starting the backend")
    directory.mkdir(parents=True, exist_ok=True)
    locks: dict[str, asyncio.Lock] = {}

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        config = BuiltinConfig(database=SQLiteConfig(url=f"sqlite+aiosqlite:///{directory / 'game.db'}"))
        async with open_builtin_runtime(config) as runtime:
            app.state.runtime = runtime
            yield

    app = FastAPI(title="离谱典当行 · PowerContext Bridge", version="0.1.0", lifespan=lifespan)

    def authorize(authorization: Annotated[str | None, Header()] = None):
        if authorization is None or not hmac.compare_digest(authorization, f"Bearer {key}"):
            raise HTTPException(401, "Invalid backend credential")

    def audit(value: dict):
        with (directory / "memory.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps({"time": datetime.now(UTC).isoformat(), **value}, ensure_ascii=False) + "\n")

    async def load(request: Request, passport: str):
        player = Player(passport=passport)
        identity = hashlib.sha256(player.passport.encode()).hexdigest()
        runtime = request.app.state.runtime
        scope = await runtime.scopes.create(
            ScopeDraft(
                title="离谱典当行玩家",
                summary="Player inventory, offers, curses and transaction receipts",
                idempotency_key="pawnshop-" + identity,
            )
        )
        memory = runtime.memory.for_scope(scope.scope_id)
        page = await memory.list()
        receipts = [json.loads(entry.entry.text) for entry in page.entries if entry.entry.kind == "pawnshop-turn"]
        latest = max(receipts, key=lambda entry: entry["state"]["turn"]) if receipts else None
        snapshot = {
            "scope_id": scope.scope_id,
            "memory_ref": None if page.memory_ref is None else page.memory_ref.model_dump(mode="json"),
            "state": initial_state() if latest is None else latest["state"],
        }
        return identity, memory, snapshot, receipts

    @app.get("/health")
    def health():
        return {"status": "ready", "storage": "PowerContext 1.2.0 / SQLite", "mode": "rules-with-durable-memory"}

    @app.post("/v1/context", dependencies=[Depends(authorize)])
    async def read_context(request: Request, passport: Annotated[str, Form(min_length=8, max_length=64)]):
        try:
            _, _, snapshot, _ = await load(request, passport)
        except ValueError as error:
            raise HTTPException(422, "通行证仅允许 8–64 位英文字母、数字、下划线和连字符") from error
        audit({"operation": "read", **snapshot})
        return snapshot

    @app.post("/v1/turn", response_class=Response, dependencies=[Depends(authorize)])
    async def turn(
        request: Request,
        passport: Annotated[str, Form(min_length=8, max_length=64)],
        action: Annotated[str, Form(max_length=8)],
        memory_context: Annotated[str, Form(min_length=2, max_length=24000)],
        request_id: Annotated[str, Form(min_length=1, max_length=128)],
        item: Annotated[str, Form(max_length=120)] = "",
    ):
        try:
            identity = hashlib.sha256(Player(passport=passport).passport.encode()).hexdigest()
        except ValueError as error:
            raise HTTPException(422, "通行证格式无效") from error
        # One server process is supported. expected_revision also rejects stale writes in other processes.
        async with locks.setdefault(identity, asyncio.Lock()):
            _, memory, current, receipts = await load(request, passport)
            fingerprint = hashlib.sha256(json.dumps([action, item], ensure_ascii=False).encode()).hexdigest()
            for receipt in receipts:
                if receipt["request_id"] == request_id:
                    if receipt["fingerprint"] != fingerprint:
                        raise HTTPException(409, "同一请求标识不能用于不同操作")
                    audit({"operation": "replay", "request_id": request_id, "memory_ref": current["memory_ref"]})
                    return Response(receipt["reply"], media_type="text/markdown; charset=utf-8")
            try:
                supplied = json.loads(memory_context)
            except (ValueError, TypeError) as error:
                raise HTTPException(422, "缺少可读的上下文，请从工作流起点重新运行") from error
            if supplied != current:
                raise HTTPException(409, "账本已有变化，请重新读取后再行动")
            try:
                state, reply, changed = play(supplied["state"], action, item)
            except ValueError as error:
                raise HTTPException(422, str(error)) from error
            if changed:
                receipt = {"request_id": request_id, "fingerprint": fingerprint, "state": state, "reply": reply}
                ref = current["memory_ref"]
                try:
                    result = await memory.remember(
                        RememberMemoryRequest(
                            entries=(
                                MemoryEntryInput(kind="pawnshop-turn", text=json.dumps(receipt, ensure_ascii=False)),
                            ),
                            expected_revision=None if ref is None else ref["revision"],
                        )
                    )
                except Exception as error:
                    # Do not report a successful transaction if storage could not acknowledge it.
                    audit({"operation": "write-error", "request_id": request_id, "error_type": type(error).__name__})
                    raise HTTPException(503, "本次写入未获确认，请用相同请求重试或先查账核实") from error
                audit(
                    {
                        "operation": "write",
                        "scope_id": current["scope_id"],
                        "request_id": request_id,
                        "memory_ref": result.memory_ref.model_dump(mode="json"),
                        "state": state,
                    }
                )
            else:
                audit(
                    {
                        "operation": "read-only-turn",
                        "scope_id": current["scope_id"],
                        "request_id": request_id,
                        "memory_ref": current["memory_ref"],
                        "action": action,
                    }
                )
            return Response(reply, media_type="text/markdown; charset=utf-8")

    return app

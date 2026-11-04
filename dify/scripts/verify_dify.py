"""Play a complete sample through a published Dify Workflow API, not the bridge directly."""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import uuid
from datetime import UTC, datetime
from pathlib import Path

import httpx


def run(base_url: str, key: str, output: Path, passport: str | None = None) -> dict:
    player = passport or "review-" + uuid.uuid4().hex[:20]
    records = []
    steps = [
        ("账本", "", "离谱币：0"),
        ("估价", "一场忘记下完的雨", "待确认报价"),
        ("成交", "", "成交！"),
        ("账本", "", "一场忘记下完的雨"),
        ("估价", "一只想辞职的影子", "给老客加了 2 币"),
        ("成交", "", "一只想辞职的影子"),
        ("赎回", "一场忘记下完的雨", "赎回成功"),
        ("重开", "", "离谱币：0"),
    ]
    output.mkdir(parents=True, exist_ok=True)
    with httpx.Client(timeout=120, follow_redirects=False) as client:
        for index, (action, item, expected) in enumerate(steps):
            # Each call uses a different Dify end-user identity and no conversation_id.
            # Durable game state is selected solely by the same explicit passport.
            request = {
                "inputs": {"passport": player, "action": action, "item": item},
                "response_mode": "blocking",
                "user": f"review-session-{index}-{player}",
            }
            response = client.post(
                base_url.rstrip("/") + "/workflows/run", headers={"Authorization": f"Bearer {key}"}, json=request
            )
            response.raise_for_status()
            body = response.json()
            data = body["data"]
            if data["status"] != "succeeded":
                raise RuntimeError(f"Dify workflow failed: {data.get('error')}")
            reply = data["outputs"]["reply"]
            if expected not in reply:
                raise AssertionError(f"Step {index}: expected {expected!r}; got {reply!r}")
            records.append(
                {
                    "step": index,
                    "request": request,
                    "http_status": response.status_code,
                    "workflow_run_id": data["id"],
                    "workflow_id": data["workflow_id"],
                    "status": data["status"],
                    "total_steps": data["total_steps"],
                    "reply": reply,
                    "expected_fragment": expected,
                    "assertion_passed": True,
                }
            )
            (output / "dify-runs.json").write_text(
                json.dumps(records, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
            )
    summary = {
        "time": datetime.now(UTC).isoformat(),
        "entry": "real Dify Workflow HTTP API",
        "passport": player,
        "steps_passed": len(records),
        "fresh_dify_user_each_step": True,
        "dsl_sha256": hashlib.sha256((Path(__file__).parents[1] / "pawnshop.yml").read_bytes()).hexdigest(),
    }
    (output / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return summary


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, default=Path(".work/verification"))
    parser.add_argument("--passport", help="Omit to use a new isolated player; provided player must start empty")
    args = parser.parse_args()
    key = os.environ.get("DIFY_APP_API_KEY")
    if not key:
        parser.error("Set DIFY_APP_API_KEY to the key of your published workflow")
    summary = run(os.environ.get("DIFY_API_URL", "http://localhost/v1"), key, args.output, args.passport)
    print(json.dumps(summary, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

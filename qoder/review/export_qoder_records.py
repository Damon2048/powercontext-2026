"""Export visible Qoder CLI events; never export private thinking blocks.

Raw stream-json logs stay in ignored .work/. Writes are identified by path,
actual content hash and size; the submitted application contains the source.
"""
import hashlib
import json
import re
from pathlib import Path

root = Path(__file__).resolve().parents[1]
destination = root / "evidence"
destination.mkdir(exist_ok=True)
summary = []

def redact_emails(value):
    if isinstance(value, str):
        return re.sub(r"[A-Za-z0-9_.+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}", "[redacted-email]", value)
    if isinstance(value, list):
        return [redact_emails(item) for item in value]
    if isinstance(value, dict):
        return {key: redact_emails(item) for key, item in value.items()}
    return value

for phase in ("development", "revision"):
    source = root / ".work" / f"{phase}.stream.jsonl"
    records = []
    for index, line in enumerate(source.read_text().splitlines(), 1):
        event = json.loads(line)
        base = {"event_index": index, "session_id": event.get("session_id"), "uuid": event.get("uuid")}
        if event.get("type") == "system" and event.get("subtype") == "init":
            records.append({**base, "type": "init", **{k: event.get(k) for k in ("qodercli_version", "cwd", "model", "permissionMode")}})
        message = event.get("message") or {}
        for block in message.get("content", []) if isinstance(message, dict) else []:
            if not isinstance(block, dict):
                continue
            kind = block.get("type")
            if kind == "text":
                records.append({**base, "type": "visible_text", "role": event.get("type"), "text": block.get("text", "")})
            elif kind == "tool_use":
                inputs = dict(block.get("input") or {})
                if block.get("name") == "Write" and "content" in inputs:
                    content = inputs.pop("content")
                    inputs.update(content_sha256=hashlib.sha256(content.encode()).hexdigest(), utf8_bytes=len(content.encode()), lines=len(content.splitlines()))
                records.append({**base, "type": "tool_use", "tool_use_id": block.get("id"), "name": block.get("name"), "input": inputs})
            elif kind == "tool_result":
                records.append({**base, "type": "tool_result", "tool_use_id": block.get("tool_use_id"), "is_error": block.get("is_error", False), "content": block.get("content", "")})
        if event.get("type") == "result":
            records.append({**base, "type": "result", **{k: event.get(k) for k in ("is_error", "duration_ms", "result")}})
    records = redact_emails(records)
    target = destination / f"qoder-{phase}.jsonl"
    target.write_text("".join(json.dumps(item, ensure_ascii=False) + "\n" for item in records), encoding="utf-8")
    writes = [item for item in records if item["type"] == "tool_use" and item["name"] in ("Write", "Edit")]
    summary.append({"phase": phase, "session_id": records[0]["session_id"], "visible_events": len(records), "source_edits": len(writes), "record_sha256": hashlib.sha256(target.read_bytes()).hexdigest()})
(destination / "qoder-record-index.json").write_text(json.dumps({"qoder_uid": "1606898987615340", "uid_source": "User supplied Qoder CN profile UID", "thinking_exported": False, "phases": summary}, ensure_ascii=False, indent=2) + "\n")
print(json.dumps(summary, ensure_ascii=False, indent=2))

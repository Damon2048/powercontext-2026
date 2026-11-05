"""Focused independent checks: real seekdb plus an explicitly injected refresh outage."""
import json
import os
from pathlib import Path
import tempfile

output = Path(__file__).resolve().parents[1] / "evidence"
with tempfile.TemporaryDirectory(prefix="readledger-recovery-") as directory:
    os.environ["READLEDGER_DB_DIR"] = str(Path(directory) / "database")
    os.environ["READLEDGER_AUDIT_FILE"] = str(Path(directory) / "sql.jsonl")
    from readledger import app as web

    client = web.app.test_client()
    checks = []
    try:
        for value in ("null", "[]", '"text"'):
            response = client.post("/api/projects", data=value, content_type="application/json")
            assert response.status_code == 400, response.data
        checks.append("Non-object JSON receives 400")
        project = client.post("/api/projects", json={"name": "索引恢复验收"}).json["id"]
        payload = {"title": "恢复原文", "content": "Refresh recovery preserves original evidence and source references."}
        refresh = web.db.refresh_index
        web.db.refresh_index = lambda: {"status": "error", "error": "explicitly injected test outage"}
        route = f"/api/projects/{project}/documents"
        response = client.post(route, json=payload)
        assert response.status_code == 503, response.json
        assert len(client.get(route).json["documents"]) == 1
        assert client.post(route, json=payload).status_code == 503
        checks.append("Injected refresh outage returns 503 after durable write; failed retry does not duplicate")
        web.db.refresh_index = refresh
        response = client.post(route, json=payload)
        assert response.status_code == 200 and response.json["status"] == "duplicate", response.json
        assert response.json["refresh"]["status"] == "ok"
        result = client.get(f"/api/projects/{project}/search", query_string={"q": "recovery"}).json
        assert len(result["results"]) == 1 and result["results"][0]["content"] == payload["content"]
        checks.append("Restored real refresh and retry recover searchable original without duplicate")
        output.mkdir(exist_ok=True)
        (output / "recovery-checks.json").write_text(json.dumps({
            "database": web.db.get_version(), "refreshOutage": "injected method result; not an actual provider outage",
            "checks": checks, "returnedParagraphIds": [r["id"] for r in result["results"]],
        }, ensure_ascii=False, indent=2) + "\n")
        print("PASS: JSON validation and durable-write/index-refresh recovery using real seekdb.")
    finally:
        web.db.close()

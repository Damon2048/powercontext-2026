"""Import and publish on a Dify 1.9.2 instance where the operator has already set up an account."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path

import httpx
import yaml


def run(console: str, output: Path, app_id: str | None = None) -> dict:
    required = ("DIFY_CONSOLE_EMAIL", "DIFY_CONSOLE_PASSWORD", "PAWNSHOP_API_KEY", "PAWNSHOP_BACKEND_URL")
    if any(not os.environ.get(name) for name in required):
        raise ValueError("Set " + ", ".join(required) + "; credentials are never printed")
    dsl_path = Path(__file__).parents[1] / "pawnshop.yml"
    dsl = yaml.safe_load(dsl_path.read_text(encoding="utf-8"))
    for variable in dsl["workflow"]["environment_variables"]:
        if variable["name"] == "BACKEND_URL":
            variable["value"] = os.environ["PAWNSHOP_BACKEND_URL"].rstrip("/")
        elif variable["name"] == "BACKEND_KEY":
            variable["value"] = os.environ["PAWNSHOP_API_KEY"]
    with httpx.Client(base_url=console.rstrip("/") + "/console/api", timeout=90) as client:
        login = client.post(
            "/login",
            json={
                "email": os.environ["DIFY_CONSOLE_EMAIL"],
                "password": os.environ["DIFY_CONSOLE_PASSWORD"],
                "remember_me": False,
            },
        )
        login.raise_for_status()
        for cookie in client.cookies.jar:
            if "csrf" in cookie.name and cookie.value:
                client.headers["X-CSRF-Token"] = cookie.value
        payload = {"mode": "yaml-content", "yaml_content": yaml.safe_dump(dsl, allow_unicode=True)}
        if app_id:
            payload["app_id"] = app_id
        imported = client.post("/apps/imports", json=payload)
        imported.raise_for_status()
        result = imported.json()
        if result["status"] != "completed":
            raise ValueError(f"Dify import did not complete: {result['status']}")
        app_id = result["app_id"]
        published = client.post(f"/apps/{app_id}/workflows/publish", json={"marked_name": "Q9 pawnshop"})
        published.raise_for_status()
        created = client.post(f"/apps/{app_id}/api-keys", json={})
        created.raise_for_status()
        output.mkdir(parents=True, exist_ok=True)
        credentials = output / "api.env"
        credentials.write_text(
            "DIFY_API_URL=" + console.rstrip("/") + "/v1\nDIFY_APP_API_KEY=" + created.json()["token"] + "\n",
            encoding="utf-8",
        )
        credentials.chmod(0o600)
    record = {
        "dify_version": "1.9.2",
        "method": "official Console HTTP import and publish endpoints",
        "import": result,
        "publish_status": published.status_code,
        "app_id": app_id,
        "environment_overrides": ["BACKEND_URL: operator-supplied bridge URL", "BACKEND_KEY: runtime secret, omitted"],
    }
    (output / "import.json").write_text(json.dumps(record, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    return record


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--console", default="http://localhost:8089")
    parser.add_argument("--output", type=Path, default=Path(".work/import"))
    parser.add_argument("--app-id", help="Explicitly update this owned app rather than create a new one")
    args = parser.parse_args()
    print(json.dumps(run(args.console, args.output, args.app_id), ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()

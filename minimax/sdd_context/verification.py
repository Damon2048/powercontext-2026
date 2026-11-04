"""Record exact commands, content versions, exit codes and pytest assertions."""

from __future__ import annotations

import os
import subprocess
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

from sdd_context.index import digest, write_json


def file_versions(root: Path) -> dict[str, str]:
    paths = [root / "orders.py", *sorted((root / "tests").glob("*.py")), *sorted((root / "data").glob("*.json"))]
    return {str(path.relative_to(root)): digest(path.read_bytes()) for path in paths}


def verify(root: Path, evidence: Path, label: str) -> dict:
    evidence.mkdir(parents=True, exist_ok=True)
    versions = file_versions(root)
    results = {}
    for suite, test_file in (("target", "tests/test_status.py"), ("regression", "tests/test_regression.py")):
        junit = (evidence / f"{label}-{suite}.xml").resolve()
        command = [
            sys.executable,
            "-m",
            "pytest",
            "-q",
            "-p",
            "no:cacheprovider",
            "-c",
            "pytest.ini",
            f"--junitxml={junit}",
            test_file,
        ]
        env = {
            **os.environ,
            "PYTHONPATH": str(root.resolve()),
            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        completed = subprocess.run(command, cwd=root, env=env, capture_output=True, text=True, timeout=60)
        output = completed.stdout + completed.stderr
        (evidence / f"{label}-{suite}.log").write_text(output, encoding="utf-8")
        suites = list(ET.parse(junit).getroot().iter("testsuite"))
        counts = {
            name: sum(int(suite.attrib.get(name, 0)) for suite in suites)
            for name in ("tests", "failures", "errors", "skipped")
        }
        results[suite] = {
            "command": command,
            "cwd": str(root.resolve()),
            "exit_code": completed.returncode,
            **counts,
            "code_sha256": versions["orders.py"],
        }
    record = {"label": label, "versions": versions, "suites": results}
    write_json(evidence / f"{label}-verification.json", record)
    return record


def require_transition(before: dict, after: dict) -> None:
    before_tests = {k: v for k, v in before["versions"].items() if k != "orders.py"}
    after_tests = {k: v for k, v in after["versions"].items() if k != "orders.py"}
    if before_tests != after_tests:
        raise ValueError("Target tests, regression tests or initial data changed between versions")
    first, final = before["suites"]["target"], after["suites"]["target"]
    if first["exit_code"] != 1 or first["failures"] < 1 or first["errors"] or first["skipped"]:
        raise ValueError("Before must fail on the target behavior, without collection/environment errors or skips")
    if first["tests"] != final["tests"]:
        raise ValueError("Target test count changed")
    for result in (final, before["suites"]["regression"], after["suites"]["regression"]):
        if result["exit_code"] or result["failures"] or result["errors"] or result["skipped"] or not result["tests"]:
            raise ValueError("After target and both regression suites must pass completely")
    if before["versions"]["orders.py"] == after["versions"]["orders.py"]:
        raise ValueError("Business code did not change")

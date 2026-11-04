"""Persistent lexical postings in a real seekdb runtime; no model needed to search."""

from __future__ import annotations

import hashlib
import json
import re
from contextlib import contextmanager
from datetime import UTC, datetime
from pathlib import Path

import pylibseekdb
import pymysql
from pymysql.cursors import DictCursor


def digest(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def tokens(text: str) -> list[str]:
    return sorted(set(re.findall(r"[a-z][a-z0-9_]*|[\u4e00-\u9fff]+", text.lower())))


def write_json(path: Path, value: object) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def source_path(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise ValueError(f"Source must be an existing file inside the project: {relative}")
    return path


class EngineeringIndex:
    def __init__(self, work: Path):
        self.work = work.resolve()
        self.work.mkdir(parents=True, exist_ok=True)

    @contextmanager
    def connect(self):
        # The native module exposes open dynamically; its shipped stubs omit it.
        instance = getattr(pylibseekdb, "open")(str(self.work / "seekdb"))
        try:
            connection = pymysql.connect(
                **instance.connection_options(),
                database="test",
                charset="utf8mb4",
                autocommit=False,
                cursorclass=DictCursor,
            )
            try:
                with connection.cursor() as cursor:
                    cursor.execute("""CREATE TABLE IF NOT EXISTS sdd_documents (
                        doc_id VARCHAR(128) PRIMARY KEY, kind VARCHAR(20) NOT NULL,
                        path VARCHAR(512) NOT NULL, symbol VARCHAR(256) NOT NULL,
                        sha256 CHAR(64) NOT NULL, body LONGTEXT NOT NULL
                    )""")
                    cursor.execute("""CREATE TABLE IF NOT EXISTS sdd_terms (
                        term VARCHAR(191) NOT NULL, doc_id VARCHAR(128) NOT NULL,
                        PRIMARY KEY (term, doc_id)
                    )""")
                connection.commit()
                with connection.cursor() as cursor:
                    cursor.execute("SELECT VERSION() AS version")
                    version = cursor.fetchone()["version"]
                self.audit({"operation": "backend", "sql": "SELECT VERSION() AS version", "result": version})
                yield connection
            finally:
                connection.close()
        finally:
            instance.close()

    def audit(self, record: dict) -> None:
        with (self.work / "database.jsonl").open("a", encoding="utf-8") as output:
            output.write(json.dumps({"time": datetime.now(UTC).isoformat(), **record}, ensure_ascii=False) + "\n")

    def ingest(self, root: Path) -> dict:
        manifest = json.loads((root / "sources.json").read_text(encoding="utf-8"))
        documents = []
        seen = set()
        for item in manifest:
            if item["id"] in seen:
                raise ValueError(f"Duplicate document identity: {item['id']}")
            seen.add(item["id"])
            raw = source_path(root, item["path"]).read_bytes()
            body = raw.decode("utf-8")
            if item["symbol"] and item["symbol"] not in body:
                raise ValueError(f"Source symbol not found: {item['id']}")
            terms = tokens(item["terms"] + " " + body)
            if any(len(term) > 191 for term in terms):
                raise ValueError("Index terms must be at most 191 characters")
            documents.append({**item, "body": body, "sha256": digest(raw), "tokens": terms})
        # Validate every file before replacing the active project snapshot.
        with self.connect() as connection:
            try:
                with connection.cursor() as cursor:
                    cursor.execute("DELETE FROM sdd_terms")
                    cursor.execute("DELETE FROM sdd_documents")
                    for doc in documents:
                        cursor.execute(
                            "INSERT INTO sdd_documents (doc_id,kind,path,symbol,sha256,body) VALUES (%s,%s,%s,%s,%s,%s)",
                            (doc["id"], doc["kind"], doc["path"], doc["symbol"], doc["sha256"], doc["body"]),
                        )
                        cursor.executemany(
                            "INSERT INTO sdd_terms (term,doc_id) VALUES (%s,%s)",
                            [(term, doc["id"]) for term in doc["tokens"]],
                        )
                connection.commit()
            except BaseException:
                connection.rollback()
                raise
        record = {
            "operation": "ingest",
            "root": str(root.resolve()),
            "documents": [{k: doc[k] for k in ("id", "kind", "path", "sha256")} for doc in documents],
        }
        self.audit(record)
        return record

    def search(self, root: Path, query: str, limit: int = 12) -> list[dict]:
        terms = tokens(query)
        if not terms or not 1 <= limit <= 50:
            raise ValueError("Provide a non-empty search query and a limit between 1 and 50")
        placeholders = ",".join(["%s"] * len(terms))
        sql = f"""SELECT d.*, hits.score FROM sdd_documents d JOIN (
            SELECT doc_id, COUNT(*) AS score FROM sdd_terms
            WHERE term IN ({placeholders}) GROUP BY doc_id
        ) hits ON hits.doc_id=d.doc_id ORDER BY hits.score DESC, d.doc_id LIMIT %s"""
        with self.connect() as connection:
            with connection.cursor() as cursor:
                cursor.execute(sql, (*terms, limit))
                rows = list(cursor.fetchall())
        for row in rows:
            if digest(source_path(root, row["path"]).read_bytes()) != row["sha256"]:
                raise ValueError(f"Source changed since import; run ingest first: {row['path']}")
            row["lines"] = [1, len(row["body"].splitlines())]
        self.audit(
            {
                "operation": "search",
                "query": query,
                "sql": sql,
                "parameters": [*terms, limit],
                "results": [{k: row[k] for k in ("doc_id", "path", "sha256", "score")} for row in rows],
            }
        )
        return rows

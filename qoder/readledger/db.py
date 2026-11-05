"""Database layer for ReadLedger using seekdb with FULLTEXT + IK parser.

Uses PyMySQL parameterized queries for SQL injection prevention.
"""
import os
import re
import json
import time
import hashlib
import threading
from datetime import datetime
from contextlib import contextmanager
from typing import Optional

import pylibseekdb
import pymysql


# Configuration from environment
DB_DIR = os.environ.get('READLEDGER_DB_DIR', os.path.join('.work', 'data', 'readledger.db'))
AUDIT_FILE = os.environ.get('READLEDGER_AUDIT_FILE', os.path.join('.work', 'sql.jsonl'))


class SQLAuditor:
    """Logs SQL queries with parameters, timing, and result counts."""

    def __init__(self, audit_file: str):
        self.audit_file = audit_file
        self.enabled = bool(audit_file)
        if self.enabled:
            os.makedirs(os.path.dirname(audit_file) or '.', exist_ok=True)
        self._lock = threading.Lock()

    def log(self, sql: str, params: tuple, duration_ms: float, row_count: int, extra: dict = None):
        if not self.enabled:
            return
        entry = {
            'timestamp': datetime.now().isoformat(),
            'sql': sql[:500],  # Truncate long queries
            'params': list(params) if params else [],
            'duration_ms': round(duration_ms, 2),
            'row_count': row_count,
        }
        if extra:
            entry.update(extra)
        with self._lock:
            try:
                with open(self.audit_file, 'a', encoding='utf-8') as f:
                    f.write(json.dumps(entry, ensure_ascii=False) + '\n')
            except Exception:
                pass  # Audit logging should not break the app


class ReadLedgerDB:
    """Database manager for ReadLedger application with parameterized queries."""

    def __init__(self, db_dir: Optional[str] = None, audit_file: Optional[str] = None):
        self.db_dir = db_dir or DB_DIR
        self.audit_file = audit_file if audit_file is not None else AUDIT_FILE
        self.auditor = SQLAuditor(self.audit_file)
        self._instance = None
        self._write_lock = threading.RLock()  # RLock to allow recursive calls

    def _get_instance(self):
        if self._instance is None or self._instance.closed:
            os.makedirs(os.path.dirname(self.db_dir) or '.', exist_ok=True)
            self._instance = pylibseekdb.open(self.db_dir)
        return self._instance

    def _get_connection(self):
        """Get a PyMySQL connection with parameterized query support."""
        instance = self._get_instance()
        opts = instance.connection_options()
        return pymysql.connect(
            **opts,
            database='test',
            charset='utf8mb4',
            autocommit=False
        )

    @contextmanager
    def connection(self):
        conn = self._get_connection()
        try:
            yield conn
            conn.commit()
        except Exception:
            conn.rollback()
            raise
        finally:
            conn.close()

    @contextmanager
    def cursor(self):
        with self.connection() as conn:
            cur = conn.cursor()
            try:
                yield cur, conn
            finally:
                cur.close()

    def _execute(self, cur, sql: str, params: tuple = (), audit_extra: dict = None) -> int:
        """Execute SQL with auditing."""
        start = time.time()
        try:
            if params:
                result = cur.execute(sql, params)
            else:
                result = cur.execute(sql)
            duration = (time.time() - start) * 1000
            try:
                row_count = cur.rowcount if hasattr(cur, 'rowcount') else 0
            except Exception:
                row_count = 0
            self.auditor.log(sql, params, duration, row_count, audit_extra)
            return result
        except Exception as e:
            duration = (time.time() - start) * 1000
            self.auditor.log(sql, params, duration, -1, {'error': str(e), **(audit_extra or {})})
            raise

    def initialize(self):
        """Create all tables and indexes."""
        with self._write_lock:
            with self.cursor() as (cur, conn):
                cur.execute('''
                    CREATE TABLE IF NOT EXISTS projects (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        name VARCHAR(200) NOT NULL,
                        description TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        updated_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP
                    )
                ''')

                cur.execute('''
                    CREATE TABLE IF NOT EXISTS documents (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        project_id INT NOT NULL,
                        title VARCHAR(500) NOT NULL,
                        source_type VARCHAR(50) DEFAULT 'paste',
                        source_name VARCHAR(500),
                        content_hash CHAR(64),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE KEY uq_doc_hash_project (project_id, content_hash),
                        FOREIGN KEY (project_id) REFERENCES projects(id)
                    )
                ''')

                cur.execute('''
                    CREATE TABLE IF NOT EXISTS paragraphs (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        document_id INT NOT NULL,
                        project_id INT NOT NULL,
                        content TEXT NOT NULL,
                        paragraph_index INT NOT NULL DEFAULT 0,
                        source_location VARCHAR(200),
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        FULLTEXT INDEX ft_paragraph_content (content) WITH PARSER ik,
                        FOREIGN KEY (document_id) REFERENCES documents(id),
                        FOREIGN KEY (project_id) REFERENCES projects(id)
                    )
                ''')

                cur.execute('''
                    CREATE TABLE IF NOT EXISTS topics (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        project_id INT NOT NULL,
                        name VARCHAR(200) NOT NULL,
                        UNIQUE KEY uq_topic_project (project_id, name),
                        FOREIGN KEY (project_id) REFERENCES projects(id)
                    )
                ''')

                cur.execute('''
                    CREATE TABLE IF NOT EXISTS paragraph_topics (
                        paragraph_id INT NOT NULL,
                        topic_id INT NOT NULL,
                        PRIMARY KEY (paragraph_id, topic_id),
                        FOREIGN KEY (paragraph_id) REFERENCES paragraphs(id),
                        FOREIGN KEY (topic_id) REFERENCES topics(id)
                    )
                ''')

                cur.execute('''
                    CREATE TABLE IF NOT EXISTS bookmarks (
                        id INT AUTO_INCREMENT PRIMARY KEY,
                        paragraph_id INT NOT NULL,
                        project_id INT NOT NULL,
                        annotation TEXT,
                        created_at TIMESTAMP DEFAULT CURRENT_TIMESTAMP,
                        UNIQUE KEY uq_bookmark_paragraph_project (paragraph_id, project_id),
                        FOREIGN KEY (paragraph_id) REFERENCES paragraphs(id),
                        FOREIGN KEY (project_id) REFERENCES projects(id)
                    )
                ''')

                conn.commit()

    def refresh_index(self) -> dict:
        """Refresh full-text indexes after data changes. Returns status dict."""
        with self.cursor() as (cur, conn):
            try:
                self._execute(cur, 'CALL dbms_index_manager.refresh()', (),
                             audit_extra={'type': 'index_refresh'})
                conn.commit()
                return {'status': 'ok'}
            except Exception as e:
                conn.rollback()
                return {'status': 'error', 'error': str(e)}

    # ---- Project operations ----

    def create_project(self, name: str, description: str = '') -> int:
        with self._write_lock:
            with self.cursor() as (cur, conn):
                self._execute(cur,
                    'INSERT INTO projects (name, description) VALUES (%s, %s)',
                    (name, description))
                cur.execute('SELECT LAST_INSERT_ID()')
                pid = cur.fetchone()[0]
                conn.commit()
                return pid

    def list_projects(self) -> list:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT id, name, description, created_at, updated_at FROM projects ORDER BY updated_at DESC')
            rows = cur.fetchall()
            return [
                {'id': r[0], 'name': r[1], 'description': r[2],
                 'created_at': str(r[3]) if r[3] else None,
                 'updated_at': str(r[4]) if r[4] else None}
                for r in rows
            ]

    def get_project(self, project_id: int) -> Optional[dict]:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT id, name, description, created_at, updated_at FROM projects WHERE id = %s',
                (project_id,))
            r = cur.fetchone()
            if not r:
                return None
            return {'id': r[0], 'name': r[1], 'description': r[2],
                    'created_at': str(r[3]) if r[3] else None,
                    'updated_at': str(r[4]) if r[4] else None}

    def delete_project(self, project_id: int) -> bool:
        with self._write_lock:
            with self.cursor() as (cur, conn):
                # Delete related data in correct order
                self._execute(cur, 'SELECT id FROM documents WHERE project_id = %s', (project_id,))
                doc_ids = [r[0] for r in cur.fetchall()]

                if doc_ids:
                    placeholders = ','.join(['%s'] * len(doc_ids))
                    self._execute(cur, f'SELECT id FROM paragraphs WHERE document_id IN ({placeholders})', tuple(doc_ids))
                    para_ids = [r[0] for r in cur.fetchall()]

                    if para_ids:
                        p_placeholders = ','.join(['%s'] * len(para_ids))
                        self._execute(cur, f'DELETE FROM paragraph_topics WHERE paragraph_id IN ({p_placeholders})', tuple(para_ids))
                        self._execute(cur, f'DELETE FROM bookmarks WHERE paragraph_id IN ({p_placeholders})', tuple(para_ids))
                        self._execute(cur, f'DELETE FROM paragraphs WHERE document_id IN ({placeholders})', tuple(doc_ids))

                    self._execute(cur, f'DELETE FROM documents WHERE project_id = %s', (project_id,))

                self._execute(cur, 'DELETE FROM topics WHERE project_id = %s', (project_id,))
                self._execute(cur, 'DELETE FROM projects WHERE id = %s', (project_id,))
                conn.commit()
                return True

    # ---- Document operations ----

    def _compute_hash(self, content: str) -> str:
        return hashlib.sha256(content.encode('utf-8')).hexdigest()

    def import_document(self, project_id: int, title: str, content: str,
                        source_type: str = 'paste', source_name: str = '') -> dict:
        """Import a document in a single transaction with dedup by content hash."""
        # Validate project exists
        project = self.get_project(project_id)
        if not project:
            return {'status': 'error', 'error': '项目不存在', 'code': 404}

        content_hash = self._compute_hash(content)

        with self._write_lock:
            with self.cursor() as (cur, conn):
                try:
                    # Check for duplicate
                    self._execute(cur,
                        'SELECT id, title FROM documents WHERE project_id = %s AND content_hash = %s',
                        (project_id, content_hash))
                    existing = cur.fetchone()
                    if existing:
                        conn.commit()
                        # Even for duplicates, retry index refresh to ensure consistency
                        refresh_result = self.refresh_index()
                        if refresh_result.get('status') == 'error':
                            return {'status': 'error', 'code': 503,
                                    'error': '文档已保存，但索引刷新失败；请重试导入',
                                    'document_id': existing[0], 'refresh': refresh_result}
                        return {
                            'status': 'duplicate',
                            'document_id': existing[0],
                            'title': existing[1],
                            'paragraph_count': 0,
                            'refresh': refresh_result
                        }

                    # Insert document
                    self._execute(cur,
                        'INSERT INTO documents (project_id, title, source_type, source_name, content_hash) '
                        'VALUES (%s, %s, %s, %s, %s)',
                        (project_id, title, source_type, source_name, content_hash))
                    cur.execute('SELECT LAST_INSERT_ID()')
                    doc_id = cur.fetchone()[0]

                    # Split and insert paragraphs
                    paragraphs = self._split_paragraphs(content)
                    inserted = 0
                    for i, para_text in enumerate(paragraphs):
                        para_text = para_text.strip()
                        if not para_text:
                            continue
                        self._execute(cur,
                            'INSERT INTO paragraphs (document_id, project_id, content, paragraph_index, source_location) '
                            'VALUES (%s, %s, %s, %s, %s)',
                            (doc_id, project_id, para_text, i, f'{source_name or title}#{i+1}'))
                        inserted += 1

                    conn.commit()

                    # Refresh full-text index
                    refresh_result = self.refresh_index()
                    if refresh_result.get('status') == 'error':
                        return {
                            'status': 'error', 'code': 503,
                            'error': '文档已保存，但索引刷新失败；请重试导入',
                            'document_id': doc_id,
                            'title': title,
                            'paragraph_count': inserted,
                            'refresh': refresh_result
                        }

                    return {'status': 'imported', 'document_id': doc_id, 'title': title, 'paragraph_count': inserted}

                except Exception as e:
                    conn.rollback()
                    return {'status': 'error', 'error': str(e)}

    def _split_paragraphs(self, content: str) -> list:
        """Split content into paragraphs by double newlines."""
        parts = re.split(r'\n\s*\n', content)
        result = []
        for part in parts:
            part = part.strip()
            if part:
                result.append(part)
        return result if result else [content.strip()] if content.strip() else []

    def list_documents(self, project_id: int) -> list:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT d.id, d.title, d.source_type, d.source_name, d.created_at, '
                '(SELECT COUNT(*) FROM paragraphs p WHERE p.document_id = d.id) as para_count '
                'FROM documents d WHERE d.project_id = %s ORDER BY d.created_at DESC',
                (project_id,))
            rows = cur.fetchall()
            return [
                {'id': r[0], 'title': r[1], 'source_type': r[2], 'source_name': r[3],
                 'created_at': str(r[4]) if r[4] else None, 'paragraph_count': r[5]}
                for r in rows
            ]

    def get_document(self, doc_id: int) -> Optional[dict]:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT id, project_id, title, source_type, source_name, created_at '
                'FROM documents WHERE id = %s',
                (doc_id,))
            r = cur.fetchone()
            if not r:
                return None
            return {'id': r[0], 'project_id': r[1], 'title': r[2], 'source_type': r[3],
                    'source_name': r[4], 'created_at': str(r[5]) if r[5] else None}

    def delete_document(self, doc_id: int) -> bool:
        with self._write_lock:
            with self.cursor() as (cur, conn):
                self._execute(cur, 'SELECT project_id FROM documents WHERE id = %s', (doc_id,))
                r = cur.fetchone()
                if not r:
                    return False

                self._execute(cur, 'SELECT id FROM paragraphs WHERE document_id = %s', (doc_id,))
                para_ids = [row[0] for row in cur.fetchall()]

                if para_ids:
                    placeholders = ','.join(['%s'] * len(para_ids))
                    self._execute(cur, f'DELETE FROM paragraph_topics WHERE paragraph_id IN ({placeholders})', tuple(para_ids))
                    self._execute(cur, f'DELETE FROM bookmarks WHERE paragraph_id IN ({placeholders})', tuple(para_ids))

                self._execute(cur, 'DELETE FROM paragraphs WHERE document_id = %s', (doc_id,))
                self._execute(cur, 'DELETE FROM documents WHERE id = %s', (doc_id,))
                conn.commit()
                return True

    def get_document_paragraphs(self, doc_id: int) -> list:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT id, content, paragraph_index, source_location FROM paragraphs '
                'WHERE document_id = %s ORDER BY paragraph_index',
                (doc_id,))
            rows = cur.fetchall()
            return [
                {'id': r[0], 'content': r[1], 'paragraph_index': r[2], 'source_location': r[3]}
                for r in rows
            ]

    # ---- Search operations ----

    def search_paragraphs(self, project_id: int, query: str, topic_id: Optional[int] = None,
                          limit: int = 50) -> list:
        """Full-text search using MATCH AGAINST with IK parser, filtered by project."""
        if not query.strip():
            return []

        with self.cursor() as (cur, conn):
            if topic_id:
                sql = (
                    'SELECT DISTINCT p.id, p.document_id, p.content, p.paragraph_index, '
                    'p.source_location, d.title as doc_title '
                    'FROM paragraphs p '
                    'INNER JOIN documents d ON d.id = p.document_id '
                    'INNER JOIN paragraph_topics pt ON pt.paragraph_id = p.id '
                    'WHERE p.project_id = %s '
                    'AND MATCH(p.content) AGAINST(%s) '
                    'AND pt.topic_id = %s '
                    'ORDER BY p.document_id, p.paragraph_index '
                    'LIMIT %s'
                )
                full_params = (project_id, query, topic_id, limit)
            else:
                sql = (
                    'SELECT DISTINCT p.id, p.document_id, p.content, p.paragraph_index, '
                    'p.source_location, d.title as doc_title '
                    'FROM paragraphs p '
                    'INNER JOIN documents d ON d.id = p.document_id '
                    'WHERE p.project_id = %s '
                    'AND MATCH(p.content) AGAINST(%s) '
                    'ORDER BY p.document_id, p.paragraph_index '
                    'LIMIT %s'
                )
                full_params = (project_id, query, limit)

            # Execute with full audit (params, timing, row count)
            start_time = time.time()
            self._execute(cur, sql, full_params)
            duration_ms = (time.time() - start_time) * 1000

            rows = cur.fetchall()

            # Collect paragraph IDs for audit
            para_ids = [r[0] for r in rows]

            # Log complete search audit with full params, timing, and paragraph IDs
            self.auditor.log(sql, full_params, duration_ms, len(rows),
                           {'paragraph_ids': para_ids, 'type': 'search'})

            results = []
            for r in rows:
                bm = self._get_bookmark_for_paragraph(cur, r[0], project_id)
                results.append({
                    'id': r[0], 'document_id': r[1], 'content': r[2],
                    'paragraph_index': r[3], 'source_location': r[4],
                    'doc_title': r[5], 'bookmarked': bm is not None,
                    'bookmark_id': bm['id'] if bm else None,
                    'annotation': bm['annotation'] if bm else None,
                })
            return results

    def _get_bookmark_for_paragraph(self, cur, paragraph_id: int, project_id: int):
        self._execute(cur,
            'SELECT id, annotation FROM bookmarks '
            'WHERE paragraph_id = %s AND project_id = %s',
            (paragraph_id, project_id))
        r = cur.fetchone()
        if r:
            return {'id': r[0], 'annotation': r[1]}
        return None

    # ---- Topic operations ----

    def create_topic(self, project_id: int, name: str) -> int:
        with self._write_lock:
            with self.cursor() as (cur, conn):
                self._execute(cur,
                    'SELECT id FROM topics WHERE project_id = %s AND name = %s',
                    (project_id, name))
                existing = cur.fetchone()
                if existing:
                    return existing[0]
                self._execute(cur,
                    'INSERT INTO topics (project_id, name) VALUES (%s, %s)',
                    (project_id, name))
                cur.execute('SELECT LAST_INSERT_ID()')
                tid = cur.fetchone()[0]
                conn.commit()
                return tid

    def list_topics(self, project_id: int) -> list:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT t.id, t.name, '
                '(SELECT COUNT(*) FROM paragraph_topics pt WHERE pt.topic_id = t.id) as para_count '
                'FROM topics t WHERE t.project_id = %s ORDER BY t.name',
                (project_id,))
            rows = cur.fetchall()
            return [{'id': r[0], 'name': r[1], 'paragraph_count': r[2]} for r in rows]

    def assign_topic(self, paragraph_id: int, topic_id: int, project_id: int = None) -> dict:
        """Assign topic to paragraph with cross-project validation."""
        with self._write_lock:
            with self.cursor() as (cur, conn):
                # Get paragraph's project
                self._execute(cur,
                    'SELECT project_id FROM paragraphs WHERE id = %s',
                    (paragraph_id,))
                para_row = cur.fetchone()
                if not para_row:
                    return {'error': '段落不存在', 'code': 404}
                para_project_id = para_row[0]

                # Get topic's project
                self._execute(cur,
                    'SELECT project_id FROM topics WHERE id = %s',
                    (topic_id,))
                topic_row = cur.fetchone()
                if not topic_row:
                    return {'error': '主题不存在', 'code': 404}
                topic_project_id = topic_row[0]

                # Cross-project validation
                if para_project_id != topic_project_id:
                    return {'error': '主题和段落不属于同一项目', 'code': 400}

                if project_id is not None and para_project_id != project_id:
                    return {'error': '段落不属于指定项目', 'code': 400}

                # Check if already assigned
                self._execute(cur,
                    'SELECT COUNT(*) FROM paragraph_topics WHERE paragraph_id = %s AND topic_id = %s',
                    (paragraph_id, topic_id))
                if cur.fetchone()[0] == 0:
                    self._execute(cur,
                        'INSERT INTO paragraph_topics (paragraph_id, topic_id) VALUES (%s, %s)',
                        (paragraph_id, topic_id))
                    conn.commit()

                return {'status': 'ok'}

    def get_paragraph_topics(self, paragraph_id: int) -> list:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT t.id, t.name FROM topics t '
                'INNER JOIN paragraph_topics pt ON pt.topic_id = t.id '
                'WHERE pt.paragraph_id = %s',
                (paragraph_id,))
            return [{'id': r[0], 'name': r[1]} for r in cur.fetchall()]

    # ---- Bookmark operations ----

    def add_bookmark(self, paragraph_id: int, project_id: int, annotation: str = '') -> dict:
        """Add bookmark with cross-project validation."""
        with self._write_lock:
            with self.cursor() as (cur, conn):
                # Verify paragraph belongs to project
                self._execute(cur,
                    'SELECT project_id FROM paragraphs WHERE id = %s',
                    (paragraph_id,))
                r = cur.fetchone()
                if not r:
                    return {'error': '段落不存在', 'code': 404}
                if r[0] != project_id:
                    return {'error': '段落不属于该项目', 'code': 400}

                # Check existing bookmark
                self._execute(cur,
                    'SELECT id FROM bookmarks WHERE paragraph_id = %s AND project_id = %s',
                    (paragraph_id, project_id))
                existing = cur.fetchone()
                if existing:
                    if annotation:
                        self._execute(cur,
                            'UPDATE bookmarks SET annotation = %s WHERE id = %s',
                            (annotation, existing[0]))
                        conn.commit()
                    return {'bookmark_id': existing[0], 'status': 'exists'}

                self._execute(cur,
                    'INSERT INTO bookmarks (paragraph_id, project_id, annotation) '
                    'VALUES (%s, %s, %s)',
                    (paragraph_id, project_id, annotation))
                cur.execute('SELECT LAST_INSERT_ID()')
                bm_id = cur.fetchone()[0]
                conn.commit()
                return {'bookmark_id': bm_id, 'status': 'created'}

    def remove_bookmark(self, bookmark_id: int, project_id: int = None) -> dict:
        """Remove bookmark with optional project validation."""
        with self._write_lock:
            with self.cursor() as (cur, conn):
                if project_id:
                    self._execute(cur,
                        'SELECT id FROM bookmarks WHERE id = %s AND project_id = %s',
                        (bookmark_id, project_id))
                    if not cur.fetchone():
                        return {'error': '收藏不存在或不属于该项目', 'code': 404}

                self._execute(cur, 'DELETE FROM bookmarks WHERE id = %s', (bookmark_id,))
                conn.commit()
                return {'status': 'removed'}

    def update_bookmark_annotation(self, bookmark_id: int, annotation: str, project_id: int = None) -> dict:
        """Update bookmark annotation with optional project validation."""
        with self._write_lock:
            with self.cursor() as (cur, conn):
                if project_id:
                    self._execute(cur,
                        'SELECT id FROM bookmarks WHERE id = %s AND project_id = %s',
                        (bookmark_id, project_id))
                    if not cur.fetchone():
                        return {'error': '收藏不存在或不属于该项目', 'code': 404}

                self._execute(cur,
                    'UPDATE bookmarks SET annotation = %s WHERE id = %s',
                    (annotation, bookmark_id))
                conn.commit()
                return {'status': 'updated'}

    def list_bookmarks(self, project_id: int) -> list:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT b.id, b.paragraph_id, b.annotation, b.created_at, '
                'p.content, p.paragraph_index, p.source_location, '
                'd.title as doc_title, d.id as doc_id '
                'FROM bookmarks b '
                'INNER JOIN paragraphs p ON p.id = b.paragraph_id '
                'INNER JOIN documents d ON d.id = p.document_id '
                'WHERE b.project_id = %s '
                'ORDER BY b.created_at DESC',
                (project_id,))
            rows = cur.fetchall()
            results = []
            for r in rows:
                topics = self.get_paragraph_topics(r[1])
                results.append({
                    'bookmark_id': r[0], 'paragraph_id': r[1], 'annotation': r[2],
                    'created_at': str(r[3]) if r[3] else None,
                    'content': r[4], 'paragraph_index': r[5], 'source_location': r[6],
                    'doc_title': r[7], 'doc_id': r[8], 'topics': topics,
                })
            return results

    def get_bookmark(self, bookmark_id: int) -> Optional[dict]:
        with self.cursor() as (cur, conn):
            self._execute(cur,
                'SELECT b.id, b.paragraph_id, b.annotation, b.created_at, b.project_id, '
                'p.content, p.paragraph_index, p.source_location, '
                'd.title as doc_title, d.id as doc_id '
                'FROM bookmarks b '
                'INNER JOIN paragraphs p ON p.id = b.paragraph_id '
                'INNER JOIN documents d ON d.id = p.document_id '
                'WHERE b.id = %s',
                (bookmark_id,))
            r = cur.fetchone()
            if not r:
                return None
            topics = self.get_paragraph_topics(r[1])
            return {
                'bookmark_id': r[0], 'paragraph_id': r[1], 'annotation': r[2],
                'created_at': str(r[3]) if r[3] else None, 'project_id': r[4],
                'content': r[5], 'paragraph_index': r[6], 'source_location': r[7],
                'doc_title': r[8], 'doc_id': r[9], 'topics': topics,
            }

    # ---- Export / Report ----

    def export_report(self, project_id: int) -> dict:
        """Generate a Markdown report from bookmarks and annotations."""
        project = self.get_project(project_id)
        if not project:
            return {'error': '项目不存在', 'code': 404}

        bookmarks = self.list_bookmarks(project_id)
        if not bookmarks:
            return {'project': project, 'bookmarks': [], 'markdown': '', 'error': '暂无收藏证据'}

        lines = []
        lines.append(f"# 研读报告：{project['name']}")
        lines.append('')
        if project['description']:
            lines.append(f"> {project['description']}")
            lines.append('')
        lines.append(f"生成时间：{self._now_str()}")
        lines.append(f"收藏证据数：{len(bookmarks)}")
        lines.append('')
        lines.append('---')
        lines.append('')

        for i, bm in enumerate(bookmarks, 1):
            lines.append(f"## 证据 {i}")
            lines.append('')
            lines.append(f"**来源**：{bm['doc_title']}（{bm['source_location']}）")
            lines.append('')
            if bm['topics']:
                topic_names = '、'.join(t['name'] for t in bm['topics'])
                lines.append(f"**主题**：{topic_names}")
                lines.append('')
            lines.append("### 原文")
            lines.append('')
            # Format multi-line content with > for each line
            for content_line in bm['content'].split('\n'):
                lines.append(f"> {content_line}")
            lines.append('')
            if bm['annotation']:
                lines.append("### 我的解读")
                lines.append('')
                lines.append(bm['annotation'])
                lines.append('')
            lines.append('---')
            lines.append('')

        return {
            'project': project,
            'bookmarks': bookmarks,
            'markdown': '\n'.join(lines),
        }

    def _now_str(self) -> str:
        return datetime.now().strftime('%Y-%m-%d %H:%M')

    def get_version(self) -> str:
        """Get database version for health check."""
        try:
            with self.cursor() as (cur, conn):
                cur.execute('SELECT VERSION()')
                return cur.fetchone()[0]
        except Exception:
            return 'unknown'

    def close(self):
        if self._instance and not self._instance.closed:
            self._instance.close()
            self._instance = None

"""Functional tests for ReadLedger application.

Tests use independent temporary database and verify all functionality
including cross-project validation, persistence, and proper escaping.
"""
import os
import sys
import json
import time
import shutil
import hashlib
import tempfile
import subprocess
import urllib.request
import urllib.error
import urllib.parse

TESTS_PASSED = 0
TESTS_FAILED = 0
TEST_LOG = []
TEMP_DIR = None
SERVER_PROC = None


def log(msg):
    print(msg)
    TEST_LOG.append(msg)


def api_request(method, path, data=None, expect_status=200, base_url='http://127.0.0.1:5000'):
    url = base_url + path
    headers = {'Content-Type': 'application/json'}
    body = json.dumps(data).encode('utf-8') if data else None
    req = urllib.request.Request(url, data=body, headers=headers, method=method)
    try:
        resp = urllib.request.urlopen(req)
        result = json.loads(resp.read().decode('utf-8'))
        status = resp.status
    except urllib.error.HTTPError as e:
        result = json.loads(e.read().decode('utf-8'))
        status = e.code
    except urllib.error.URLError as e:
        log(f'  FAIL: Connection error: {e}')
        return None, 0

    return result, status


def test(name, condition, detail=''):
    global TESTS_PASSED, TESTS_FAILED
    if condition:
        TESTS_PASSED += 1
        log(f'  PASS: {name}')
    else:
        TESTS_FAILED += 1
        log(f'  FAIL: {name} {detail}')


def wait_for_server(timeout=15, base_url='http://127.0.0.1:5000'):
    start = time.time()
    while time.time() - start < timeout:
        try:
            urllib.request.urlopen(base_url + '/api/health', timeout=2)
            return True
        except Exception:
            time.sleep(0.5)
    return False


def start_server(db_dir, audit_file):
    """Start Flask server with custom DB directory."""
    global SERVER_PROC
    env = os.environ.copy()
    env['READLEDGER_DB_DIR'] = db_dir
    env['READLEDGER_AUDIT_FILE'] = audit_file

    project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    SERVER_PROC = subprocess.Popen(
        [sys.executable, '-m', 'readledger'],
        cwd=project_dir,
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
    )
    return SERVER_PROC


def stop_server():
    global SERVER_PROC
    if SERVER_PROC:
        SERVER_PROC.terminate()
        try:
            SERVER_PROC.wait(timeout=5)
        except subprocess.TimeoutExpired:
            SERVER_PROC.kill()
        SERVER_PROC = None


def compute_source_sha256():
    """Compute SHA256 of source files for version tracking."""
    project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    files_to_hash = [
        'readledger/db.py',
        'readledger/app.py',
        'readledger/static/app.js',
        'tests/test_functional.py',
    ]
    hashes = {}
    for f in files_to_hash:
        path = os.path.join(project_dir, f)
        if os.path.exists(path):
            with open(path, 'rb') as fp:
                hashes[f] = hashlib.sha256(fp.read()).hexdigest()[:12]
    return hashes


def run_tests():
    global TESTS_PASSED, TESTS_FAILED

    log('=' * 60)
    log('ReadLedger 功能测试（独立临时数据库）')
    log('=' * 60)

    # Record source hashes
    hashes = compute_source_sha256()
    log(f'\n源码版本摘要:')
    for f, h in hashes.items():
        log(f'  {f}: {h}')

    # Test 1: Health check
    log('\n[1] 健康检查')
    data, status = api_request('GET', '/api/health')
    test('健康检查返回200', status == 200, f'status={status}')
    test('返回版本号', data and 'version' in data, f'data={data}')

    # Test 2: Create project
    log('\n[2] 创建项目')
    data, status = api_request('POST', '/api/projects', {
        'name': '测试项目A',
        'description': '用于功能测试的项目A'
    })
    test('创建项目A', status == 200 and 'id' in data, f'status={status} data={data}')
    project_a_id = data.get('id') if data else None
    test('有项目ID', project_a_id is not None)

    data, status = api_request('POST', '/api/projects', {
        'name': '测试项目B',
        'description': '用于隔离测试的项目B'
    })
    project_b_id = data.get('id') if data else None
    test('创建项目B', project_b_id is not None)

    # Test 3: Import samples
    log('\n[3] 导入示例笔记')
    data, status = api_request('POST', f'/api/projects/{project_a_id}/import-sample', {
        'sample_id': 'ai-intro'
    })
    test('导入AI示例到项目A', status == 200 and data.get('status') == 'imported',
         f'status={status} data={data}')
    ai_doc_id = data.get('document_id') if data else None

    data, status = api_request('POST', f'/api/projects/{project_a_id}/import-sample', {
        'sample_id': 'research-method'
    })
    test('导入科研方法示例', status == 200 and data.get('status') == 'imported')

    # Test 4: Dedup
    log('\n[4] 去重测试')
    data, status = api_request('POST', f'/api/projects/{project_a_id}/import-sample', {
        'sample_id': 'ai-intro'
    })
    test('重复导入返回duplicate', status == 200 and data.get('status') == 'duplicate',
         f'status={status} data={data}')

    # Test 5: Full-text search
    log('\n[5] 全文检索')
    encoded_q = urllib.parse.quote('人工智能')
    data, status = api_request('GET', f'/api/projects/{project_a_id}/search?q={encoded_q}')
    test('检索"人工智能"', status == 200 and 'results' in data, f'status={status}')
    results = data.get('results', []) if data else []
    test('检索到结果>0', len(results) > 0, f'count={len(results)}')
    if results:
        log(f'  首条: {results[0].get("content", "")[:40]}...')

    # Test 6: Topics
    log('\n[6] 主题管理')
    data, status = api_request('POST', f'/api/projects/{project_a_id}/topics', {'name': 'AI基础'})
    test('创建主题', status == 200 and 'id' in data, f'status={status}')
    topic_a_id = data.get('id') if data else None

    # Create topic in project B
    data, status = api_request('POST', f'/api/projects/{project_b_id}/topics', {'name': 'AI基础'})
    topic_b_id = data.get('id') if data else None
    test('项目B创建同名主题', topic_b_id is not None and topic_b_id != topic_a_id)

    # Assign topic to paragraph
    if topic_a_id and results:
        para_id = results[0]['id']
        data, status = api_request('POST', f'/api/paragraphs/{para_id}/topics', {
            'topic_id': topic_a_id,
            'project_id': project_a_id
        })
        test('段落分配主题', status == 200, f'status={status}')

    # Test 7: Cross-project validation
    log('\n[7] 跨项目验证')
    if results and topic_b_id:
        para_id = results[0]['id']
        # Try to assign topic from project B to paragraph in project A
        data, status = api_request('POST', f'/api/paragraphs/{para_id}/topics', {
            'topic_id': topic_b_id,
            'project_id': project_a_id
        })
        test('跨项目主题分配返回400', status == 400, f'status={status} data={data}')

    # Try to bookmark paragraph from project A with project B ID
    if results:
        para_id = results[0]['id']
        data, status = api_request('POST', '/api/bookmarks', {
            'paragraph_id': para_id,
            'project_id': project_b_id,  # Wrong project!
            'annotation': 'test'
        })
        test('跨项目收藏返回400', status == 400, f'status={status} data={data}')

    # Test 8: Bookmarks
    log('\n[8] 收藏证据')
    if results:
        para_id = results[0]['id']
        data, status = api_request('POST', '/api/bookmarks', {
            'paragraph_id': para_id,
            'project_id': project_a_id,
            'annotation': '这是AI定义的关键段落'
        })
        test('添加收藏', status == 200 and 'bookmark_id' in data, f'status={status} data={data}')
        bookmark_id = data.get('bookmark_id') if data else None

        if bookmark_id:
            data, status = api_request('PUT', f'/api/bookmarks/{bookmark_id}', {
                'annotation': '更新后的解读：这段定义了AI的基本概念',
                'project_id': project_a_id
            })
            test('更新收藏解读', status == 200, f'status={status}')

    # List bookmarks
    data, status = api_request('GET', f'/api/projects/{project_a_id}/bookmarks')
    bookmarks = data.get('bookmarks', []) if data else []
    test('列出收藏', len(bookmarks) >= 1, f'count={len(bookmarks)}')

    # Test 9: Project isolation
    log('\n[9] 项目隔离')
    data, status = api_request('GET', f'/api/projects/{project_b_id}/bookmarks')
    other_bm = data.get('bookmarks', []) if data else []
    test('项目B无收藏', len(other_bm) == 0, f'count={len(other_bm)}')

    data, status = api_request('GET', f'/api/projects/{project_b_id}/documents')
    other_docs = data.get('documents', []) if data else []
    test('项目B无文档', len(other_docs) == 0, f'count={len(other_docs)}')

    encoded_q = urllib.parse.quote('人工智能')
    data, status = api_request('GET', f'/api/projects/{project_b_id}/search?q={encoded_q}')
    other_results = data.get('results', []) if data else []
    test('项目B检索为空', len(other_results) == 0, f'count={len(other_results)}')

    # Test 10: Report with multi-line quotes
    log('\n[10] 报告导出')
    data, status = api_request('GET', f'/api/projects/{project_a_id}/report')
    test('生成报告', status == 200 and 'markdown' in data, f'status={status}')
    report = data.get('markdown', '') if data else ''
    test('报告包含标题', '研读报告' in report)
    test('报告包含原文', '人工智能' in report)
    test('报告包含来源', '来源' in report)
    test('报告包含解读', '解读' in report)

    # Check multi-line quote format
    lines = report.split('\n')
    quote_lines = [l for l in lines if l.startswith('>')]
    test('报告有多行引用格式', len(quote_lines) > 1, f'quote_lines={len(quote_lines)}')

    # Test 11: Paste import with special chars
    log('\n[11] 特殊字符处理')
    special_content = "It's a \"test\" with 'quotes' and \\backslash\n\n第二行内容"
    data, status = api_request('POST', f'/api/projects/{project_a_id}/documents', {
        'title': "Special <script> chars & \"quotes\"",
        'content': special_content,
        'source_type': 'paste',
        'source_name': 'test'
    })
    test('粘贴特殊字符内容', status == 200 and data.get('status') == 'imported', f'status={status}')
    special_doc_id = data.get('document_id') if data else None

    if special_doc_id:
        data, status = api_request('GET', f'/api/documents/{special_doc_id}')
        paras = data.get('paragraphs', []) if data else []
        if paras:
            test('特殊字符往返一致', paras[0].get('content') == special_content.split('\n\n')[0],
                 f'content={repr(paras[0].get("content"))}')

    # Test 12: Invalid project
    log('\n[12] 错误处理')
    data, status = api_request('GET', '/api/projects/99999')
    test('不存在项目返回404', status == 404, f'status={status}')

    data, status = api_request('POST', '/api/projects/99999/documents', {
        'title': 'test', 'content': 'test'
    })
    test('导入到不存在项目返回404', status == 404, f'status={status}')

    # Summary
    log('\n' + '=' * 60)
    log(f'测试完成: {TESTS_PASSED} 通过, {TESTS_FAILED} 失败')
    log('=' * 60)

    return TESTS_FAILED == 0


def test_persistence():
    """Test data persistence across server restart."""
    global TESTS_PASSED, TESTS_FAILED

    log('\n' + '=' * 60)
    log('持久化测试')
    log('=' * 60)

    # Stop current server
    stop_server()
    time.sleep(1)

    # Restart server with same DB
    db_dir = os.path.join(TEMP_DIR, 'data', 'readledger.db')
    audit_file = os.path.join(TEMP_DIR, 'sql.jsonl')
    start_server(db_dir, audit_file)

    if not wait_for_server():
        log('  FAIL: Server failed to restart')
        TESTS_FAILED += 1
        return False

    log('服务器重启成功')

    # Check data persisted
    data, status = api_request('GET', '/api/projects')
    projects = data.get('projects', []) if data else []
    test('项目数据持久', len(projects) >= 2, f'count={len(projects)}')

    if projects:
        project_a_id = projects[0]['id']

        # Check documents persisted
        data, status = api_request('GET', f'/api/projects/{project_a_id}/documents')
        docs = data.get('documents', []) if data else []
        test('文档数据持久', len(docs) >= 1, f'count={len(docs)}')

        # Check bookmarks persisted
        data, status = api_request('GET', f'/api/projects/{project_a_id}/bookmarks')
        bookmarks = data.get('bookmarks', []) if data else []
        test('收藏数据持久', len(bookmarks) >= 1, f'count={len(bookmarks)}')

        # Check search still works
        encoded_q = urllib.parse.quote('人工智能')
        data, status = api_request('GET', f'/api/projects/{project_a_id}/search?q={encoded_q}')
        results = data.get('results', []) if data else []
        test('检索功能持久', len(results) >= 1, f'count={len(results)}')

    return TESTS_FAILED == 0


def main():
    global TEMP_DIR

    # Create temp directory for isolated test
    TEMP_DIR = tempfile.mkdtemp(prefix='readledger_test_')
    db_dir = os.path.join(TEMP_DIR, 'data', 'readledger.db')
    audit_file = os.path.join(TEMP_DIR, 'sql.jsonl')
    os.makedirs(os.path.dirname(db_dir), exist_ok=True)

    log(f'临时数据库: {db_dir}')
    log(f'审计日志: {audit_file}')

    # Start server
    log('\n启动测试服务器...')
    start_server(db_dir, audit_file)

    try:
        if not wait_for_server():
            stdout, stderr = SERVER_PROC.communicate(timeout=2)
            log('Server failed to start!')
            log('STDOUT: ' + stdout.decode())
            log('STDERR: ' + stderr.decode())
            sys.exit(1)

        log('服务器启动成功\n')

        # Run main tests
        success = run_tests()

        # Run persistence tests
        if success:
            success = test_persistence()

    finally:
        stop_server()

        # Save test log
        project_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        log_path = os.path.join(project_dir, 'TEST_RESULTS.txt')
        with open(log_path, 'w', encoding='utf-8') as f:
            f.write('\n'.join(TEST_LOG))
        print(f'\n测试日志保存至: {log_path}')

        # Save audit log for inspection
        if os.path.exists(audit_file):
            audit_dest = os.path.join(project_dir, '.work', 'test_sql.jsonl')
            os.makedirs(os.path.dirname(audit_dest), exist_ok=True)
            shutil.copy(audit_file, audit_dest)
            print(f'审计日志保存至: {audit_dest}')

        # Clean up temp dir
        shutil.rmtree(TEMP_DIR, ignore_errors=True)

    sys.exit(0 if success else 1)


if __name__ == '__main__':
    main()

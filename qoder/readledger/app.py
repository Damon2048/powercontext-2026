"""Flask backend for ReadLedger application."""
import os
import atexit
from flask import Flask, request, jsonify, render_template, send_file
from io import BytesIO
from readledger.db import ReadLedgerDB

app = Flask(__name__, template_folder='templates', static_folder='static')
app.config['MAX_CONTENT_LENGTH'] = 16 * 1024 * 1024  # 16MB limit

# Global DB instance
db = ReadLedgerDB()
db.initialize()


@atexit.register
def cleanup():
    """Close DB on shutdown."""
    try:
        db.close()
    except Exception:
        pass


# ---- Error handlers ----

@app.errorhandler(413)
def too_large(e):
    return jsonify({'error': '请求内容过大'}), 413


@app.errorhandler(400)
def bad_request(e):
    return jsonify({'error': '请求格式错误'}), 400


@app.errorhandler(500)
def internal_error(e):
    return jsonify({'error': '服务器内部错误'}), 500


# ---- Helper functions ----

def get_current_project_id() -> int:
    """Get current project ID from cookie or return first project."""
    pid = request.cookies.get('current_project_id')
    if pid:
        try:
            pid = int(pid)
            project = db.get_project(pid)
            if project:
                return pid
        except (ValueError, TypeError):
            pass
    projects = db.list_projects()
    if projects:
        return projects[0]['id']
    return 0


def parse_json_request():
    """Parse JSON request with error handling."""
    if not request.is_json:
        return None, '请求必须是 JSON 格式'
    try:
        data = request.get_json()
        if not isinstance(data, dict):
            return None, '请求体必须是 JSON 对象'
        return data, None
    except Exception as e:
        return None, f'JSON 解析错误: {str(e)}'


# ---- Page routes ----

@app.route('/')
def index():
    return render_template('index.html')


# ---- Health check ----

@app.route('/api/health', methods=['GET'])
def api_health():
    """Health check endpoint - returns DB version without exposing credentials."""
    try:
        version = db.get_version()
        return jsonify({'status': 'ok', 'version': version})
    except Exception as e:
        return jsonify({'status': 'error', 'error': str(e)}), 500


# ---- Project API ----

@app.route('/api/projects', methods=['GET'])
def api_list_projects():
    projects = db.list_projects()
    current_id = get_current_project_id()
    return jsonify({'projects': projects, 'current_project_id': current_id})


@app.route('/api/projects', methods=['POST'])
def api_create_project():
    data, err = parse_json_request()
    if err:
        return jsonify({'error': err}), 400

    name = data.get('name', '').strip()
    if not name:
        return jsonify({'error': '项目名称不能为空'}), 400

    description = data.get('description', '').strip()
    pid = db.create_project(name, description)

    resp = jsonify({'id': pid, 'name': name, 'description': description})
    resp.set_cookie('current_project_id', str(pid), max_age=30*24*3600)
    return resp


@app.route('/api/projects/<int:project_id>', methods=['GET'])
def api_get_project(project_id):
    project = db.get_project(project_id)
    if not project:
        return jsonify({'error': '项目不存在'}), 404
    return jsonify(project)


@app.route('/api/projects/<int:project_id>', methods=['DELETE'])
def api_delete_project(project_id):
    db.delete_project(project_id)
    return jsonify({'status': 'deleted'})


@app.route('/api/projects/switch/<int:project_id>', methods=['POST'])
def api_switch_project(project_id):
    """Switch to a specific project - sets cookie to the target project ID."""
    project = db.get_project(project_id)
    if not project:
        return jsonify({'error': '项目不存在'}), 404

    resp = jsonify(project)
    # Set cookie to the ACTUAL target project, not projects[0]
    resp.set_cookie('current_project_id', str(project_id), max_age=30*24*3600)
    return resp


# ---- Document API ----

@app.route('/api/projects/<int:project_id>/documents', methods=['GET'])
def api_list_documents(project_id):
    # Validate project exists
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404
    docs = db.list_documents(project_id)
    return jsonify({'documents': docs})


@app.route('/api/projects/<int:project_id>/documents', methods=['POST'])
def api_import_document(project_id):
    # Validate project exists
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404

    if 'file' in request.files:
        file = request.files['file']
        if file.filename:
            content = file.read().decode('utf-8', errors='replace')
            title = request.form.get('title', file.filename)
            source_type = 'file'
            source_name = file.filename
        else:
            return jsonify({'error': '文件为空'}), 400
    else:
        data, err = parse_json_request()
        if err:
            return jsonify({'error': err}), 400
        content = data.get('content', '').strip()
        title = data.get('title', '').strip()
        source_type = data.get('source_type', 'paste')
        source_name = data.get('source_name', '')

    if not content:
        return jsonify({'error': '内容为空'}), 400
    if not title:
        title = source_name or '未命名文档'

    result = db.import_document(project_id, title, content, source_type, source_name)

    if result.get('status') == 'error':
        code = result.get('code', 500)
        return jsonify(result), code

    return jsonify(result)


@app.route('/api/documents/<int:doc_id>', methods=['GET'])
def api_get_document(doc_id):
    doc = db.get_document(doc_id)
    if not doc:
        return jsonify({'error': '文档不存在'}), 404
    paragraphs = db.get_document_paragraphs(doc_id)
    return jsonify({'document': doc, 'paragraphs': paragraphs})


@app.route('/api/documents/<int:doc_id>', methods=['DELETE'])
def api_delete_document(doc_id):
    db.delete_document(doc_id)
    return jsonify({'status': 'deleted'})


# ---- Search API ----

@app.route('/api/projects/<int:project_id>/search', methods=['GET'])
def api_search(project_id):
    # Validate project exists
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404

    query = request.args.get('q', '').strip()
    topic_id = request.args.get('topic_id', type=int)
    limit = request.args.get('limit', 50, type=int)

    if not query:
        return jsonify({'results': [], 'query': ''})

    results = db.search_paragraphs(project_id, query, topic_id, limit)
    return jsonify({'results': results, 'query': query})


# ---- Topic API ----

@app.route('/api/projects/<int:project_id>/topics', methods=['GET'])
def api_list_topics(project_id):
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404
    topics = db.list_topics(project_id)
    return jsonify({'topics': topics})


@app.route('/api/projects/<int:project_id>/topics', methods=['POST'])
def api_create_topic(project_id):
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404

    data, err = parse_json_request()
    if err:
        return jsonify({'error': err}), 400

    name = data.get('name', '').strip()
    if not name:
        return jsonify({'error': '主题名称不能为空'}), 400

    tid = db.create_topic(project_id, name)
    return jsonify({'id': tid, 'name': name})


@app.route('/api/paragraphs/<int:paragraph_id>/topics', methods=['POST'])
def api_assign_topic(paragraph_id):
    data, err = parse_json_request()
    if err:
        return jsonify({'error': err}), 400

    topic_id = data.get('topic_id')
    project_id = data.get('project_id')  # Optional, for validation

    if not topic_id:
        return jsonify({'error': '请指定主题'}), 400

    result = db.assign_topic(paragraph_id, topic_id, project_id)

    if 'error' in result:
        return jsonify(result), result.get('code', 400)

    topics = db.get_paragraph_topics(paragraph_id)
    return jsonify({'topics': topics})


@app.route('/api/paragraphs/<int:paragraph_id>/topics', methods=['GET'])
def api_get_paragraph_topics(paragraph_id):
    topics = db.get_paragraph_topics(paragraph_id)
    return jsonify({'topics': topics})


# ---- Bookmark API ----

@app.route('/api/bookmarks', methods=['POST'])
def api_add_bookmark():
    data, err = parse_json_request()
    if err:
        return jsonify({'error': err}), 400

    paragraph_id = data.get('paragraph_id')
    project_id = data.get('project_id')
    annotation = data.get('annotation', '').strip()

    if not paragraph_id or not project_id:
        return jsonify({'error': '缺少必要参数'}), 400

    # Validate project exists
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404

    result = db.add_bookmark(paragraph_id, project_id, annotation)

    if 'error' in result:
        return jsonify(result), result.get('code', 400)

    return jsonify(result)


@app.route('/api/bookmarks/<int:bookmark_id>', methods=['DELETE'])
def api_remove_bookmark(bookmark_id):
    project_id = request.args.get('project_id', type=int)
    result = db.remove_bookmark(bookmark_id, project_id)

    if 'error' in result:
        return jsonify(result), result.get('code', 404)

    return jsonify(result)


@app.route('/api/bookmarks/<int:bookmark_id>', methods=['PUT'])
def api_update_bookmark(bookmark_id):
    data, err = parse_json_request()
    if err:
        return jsonify({'error': err}), 400

    annotation = data.get('annotation', '').strip()
    project_id = data.get('project_id')  # Optional

    result = db.update_bookmark_annotation(bookmark_id, annotation, project_id)

    if 'error' in result:
        return jsonify(result), result.get('code', 404)

    return jsonify(result)


@app.route('/api/projects/<int:project_id>/bookmarks', methods=['GET'])
def api_list_bookmarks(project_id):
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404
    bookmarks = db.list_bookmarks(project_id)
    return jsonify({'bookmarks': bookmarks})


@app.route('/api/bookmarks/<int:bookmark_id>', methods=['GET'])
def api_get_bookmark(bookmark_id):
    bm = db.get_bookmark(bookmark_id)
    if not bm:
        return jsonify({'error': '收藏不存在'}), 404
    return jsonify(bm)


# ---- Report API ----

@app.route('/api/projects/<int:project_id>/report', methods=['GET'])
def api_export_report(project_id):
    report = db.export_report(project_id)

    if 'error' in report and report.get('code'):
        return jsonify(report), report['code']

    return jsonify(report)


@app.route('/api/projects/<int:project_id>/report/download', methods=['GET'])
def api_download_report(project_id):
    report = db.export_report(project_id)

    if 'error' in report and report.get('code'):
        return jsonify(report), report['code']

    markdown = report['markdown']
    project_name = report['project']['name']
    filename = f"研读报告_{project_name}.md"

    buffer = BytesIO()
    buffer.write(markdown.encode('utf-8'))
    buffer.seek(0)

    return send_file(
        buffer,
        mimetype='text/markdown; charset=utf-8',
        as_attachment=True,
        download_name=filename
    )


# ---- Sample API ----

@app.route('/api/samples', methods=['GET'])
def api_get_samples():
    """Return sample course notes for demo."""
    samples = get_sample_data()
    return jsonify({'samples': samples})


@app.route('/api/projects/<int:project_id>/import-sample', methods=['POST'])
def api_import_sample(project_id):
    """Import a sample document."""
    if not db.get_project(project_id):
        return jsonify({'error': '项目不存在'}), 404

    data, err = parse_json_request()
    if err:
        return jsonify({'error': err}), 400

    sample_id = data.get('sample_id')
    samples = get_sample_data()

    sample = next((s for s in samples if s['id'] == sample_id), None)
    if not sample:
        return jsonify({'error': '示例不存在'}), 404

    result = db.import_document(
        project_id,
        sample['title'],
        sample['content'],
        'sample',
        f"示例：{sample['title']}"
    )

    if result.get('status') == 'error':
        code = result.get('code', 500)
        return jsonify(result), code

    return jsonify(result)


def get_sample_data():
    """Return sample course notes - clearly marked as demo material."""
    return [
        {
            'id': 'ai-intro',
            'title': '【演示】人工智能导论笔记',
            'category': '计算机科学',
            'content': '''# 人工智能导论课程笔记

## 第一章：AI概述

人工智能（Artificial Intelligence，AI）是计算机科学的一个分支，致力于创建能够模拟人类智能行为的系统。AI的研究始于1956年的达特茅斯会议，当时科学家们首次提出了"人工智能"这一术语。

## 第二章：机器学习基础

机器学习是人工智能的核心技术之一。它使计算机能够从数据中学习，而不需要显式编程。Tom Mitchell在1997年给出了经典定义：如果计算机程序在任务T上的性能P随着经验E而改进，则称该系统在学习。

## 第三章：深度学习

深度学习属于机器学习的子集，主要使用多层神经网络。2012年，AlexNet在ImageNet竞赛中的突破性表现标志着深度学习时代的开始。卷积神经网络（CNN）和循环神经网络（RNN）是两种最常用的架构。

## 第四章：自然语言处理

自然语言处理（NLP）研究人与计算机之间的语言交互。主要任务包括文本分类、情感分析、机器翻译和问答系统。近年来，基于Transformer的预训练模型（如BERT和GPT）极大地推动了NLP的发展。
'''
        },
        {
            'id': 'research-method',
            'title': '【演示】科研方法论笔记',
            'category': '研究方法',
            'content': '''# 科研方法论课程笔记

## 文献综述方法

文献综述是科研工作的基础环节。系统性文献综述需要明确研究问题、制定检索策略、设定纳入排除标准。常用的数据库包括Web of Science、Scopus和中国知网。

## 实验设计原则

良好的实验设计应遵循对照、随机、重复三原则。对照实验可以排除干扰因素的影响；随机化减少系统误差；重复实验验证结果的可靠性。

## 数据分析方法

定量研究常用统计分析方法，包括描述性统计和推断性统计。定性研究则采用编码、主题分析等方法。混合研究方法结合两者的优势，能更全面地回答研究问题。

## 学术写作规范

学术论文应包含摘要、引言、方法、结果、讨论和参考文献等部分。引用格式需统一，避免抄袭。写作时应注意逻辑清晰、论证有力、语言准确。
'''
        },
        {
            'id': 'data-science',
            'title': '【演示】数据科学基础笔记',
            'category': '数据科学',
            'content': '''# 数据科学基础课程笔记

## 数据收集与清洗

数据科学的第一步是数据收集。数据来源包括数据库、API、网页爬虫和传感器。收集到的原始数据通常包含缺失值、异常值和重复记录，需要进行清洗处理。

## 探索性数据分析

探索性数据分析（EDA）帮助理解数据的分布特征和变量关系。常用工具包括直方图、箱线图、散点图和相关性矩阵。Python的pandas和matplotlib库是EDA的常用工具。

## 特征工程

特征工程是从原始数据中提取有用特征的过程。好的特征能够显著提升模型性能。常见方法包括特征缩放、编码分类变量、创建多项式特征和特征选择。

## 模型评估

模型评估使用多种指标，如准确率、精确率、召回率和F1分数。交叉验证是评估模型泛化能力的标准方法。过拟合和欠拟合是模型训练中需要平衡的两个问题。
'''
        },
    ]


def main():
    """Entry point for python -m readledger."""
    import argparse
    parser = argparse.ArgumentParser(description='研读台 ReadLedger')
    parser.add_argument('--host', default='127.0.0.1', help='Host to bind (default: 127.0.0.1)')
    parser.add_argument('--port', type=int, default=5000, help='Port to bind (default: 5000)')
    parser.add_argument('--debug', action='store_true', help='Enable debug mode (default: False)')
    args = parser.parse_args()

    print(f'研读台 ReadLedger 启动中...')
    print(f'访问 http://{args.host}:{args.port}')
    # debug=False, use_reloader=False for production-like behavior
    app.run(host=args.host, port=args.port, debug=args.debug, use_reloader=False)


if __name__ == '__main__':
    main()

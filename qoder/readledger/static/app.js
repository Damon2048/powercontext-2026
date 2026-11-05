/**
 * ReadLedger 前端应用逻辑
 */

let currentProjectId = null;
let currentDocuments = [];
let currentTopics = [];
let currentBookmarks = [];
let requestEpoch = 0;  // Track request freshness - increment on every project change
let searchSequence = 0;
let reportSequence = 0;

// ---- Initialization ----

document.addEventListener('DOMContentLoaded', () => {
    loadProjects();
    loadSamples();
    setupFileUpload();
});

// ---- API helpers ----

async function api(url, options = {}) {
    const defaults = {
        headers: { 'Content-Type': 'application/json' },
    };
    const resp = await fetch(url, { ...defaults, ...options });
    if (!resp.ok) {
        const err = await resp.json().catch(() => ({ error: resp.statusText }));
        throw new Error(err.error || '请求失败');
    }
    return resp;
}

async function apiJson(url, options = {}) {
    const resp = await api(url, options);
    return resp.json();
}

// ---- Toast notifications ----

function showToast(message, type = 'info') {
    const toast = document.getElementById('toast');
    toast.textContent = message;
    toast.className = 'toast ' + type;
    toast.style.display = 'block';
    setTimeout(() => { toast.style.display = 'none'; }, 3000);
}

// ---- Modal helpers ----

function showModal(id) {
    document.getElementById(id).style.display = 'flex';
}

function closeModal(id) {
    document.getElementById(id).style.display = 'none';
}

// ---- Tab switching ----

function switchTab(tabName) {
    document.querySelectorAll('.tab-btn').forEach(btn => {
        btn.classList.toggle('active', btn.dataset.tab === tabName);
    });
    document.querySelectorAll('.tab-content').forEach(section => {
        section.classList.toggle('active', section.id === 'tab-' + tabName);
    });

    if (tabName === 'search') {
        loadTopics();
    } else if (tabName === 'bookmarks') {
        loadBookmarks();
    } else if (tabName === 'import') {
        loadDocuments();
    }
}

// ---- Epoch-guarded data loading ----
// All async loads check both project ID and epoch before updating DOM.
// This prevents stale responses from overwriting new project data.

function isCurrentContext(projectId, epoch) {
    return projectId === currentProjectId && epoch === requestEpoch;
}

// ---- Project management ----

async function loadProjects() {
    try {
        const data = await apiJson('/api/projects');
        const select = document.getElementById('project-select');
        select.innerHTML = '';

        if (data.projects.length === 0) {
            select.innerHTML = '<option value="">无项目</option>';
            currentProjectId = null;
            clearAllViews();
            showNewProjectDialog();
            return;
        }

        data.projects.forEach(p => {
            const opt = document.createElement('option');
            opt.value = p.id;
            opt.textContent = p.name;
            if (p.id === data.current_project_id) opt.selected = true;
            select.appendChild(opt);
        });

        const newProjectId = parseInt(select.value);

        // Only update if project actually changed
        if (newProjectId !== currentProjectId) {
            requestEpoch++;  // Increment epoch on project change
            currentProjectId = newProjectId;
            clearAllViews();
        }

        // Load all data for current project with epoch protection
        await loadAllProjectData();
    } catch (e) {
        showToast('加载项目失败: ' + e.message, 'error');
    }
}

async function loadAllProjectData() {
    const projectId = currentProjectId;
    const epoch = requestEpoch;

    // Load documents, topics, bookmarks in parallel with epoch protection
    await Promise.all([
        loadDocumentsWithGuard(projectId, epoch),
        loadTopicsWithGuard(projectId, epoch),
        loadBookmarksWithGuard(projectId, epoch)
    ]);
}

function clearAllViews() {
    // Clear all dynamic content when switching projects
    document.getElementById('search-results').innerHTML = '<p class="empty-hint">输入关键词开始检索</p>';
    document.getElementById('search-input').value = '';
    document.getElementById('report-preview').innerHTML = '<p class="empty-hint">点击"生成报告预览"查看报告内容</p>';
    document.getElementById('document-list').innerHTML = '<p class="empty-hint">暂无文档。请导入笔记或加载示例。</p>';
    document.getElementById('bookmark-list').innerHTML = '<p class="empty-hint">暂无收藏。在检索结果中点击"收藏"按钮添加证据。</p>';
    document.getElementById('topic-filter').value = '';

    // Clear cached data
    currentDocuments = [];
    currentTopics = [];
    currentBookmarks = [];
}

function clearStaleViews() {
    clearAllViews();
}

async function switchProject() {
    const select = document.getElementById('project-select');
    const pid = parseInt(select.value);
    if (!pid || pid === currentProjectId) return;

    // Increment epoch to invalidate all pending requests
    requestEpoch++;
    const thisEpoch = requestEpoch;

    currentProjectId = pid;
    clearAllViews();

    try {
        await api(`/api/projects/switch/${pid}`, { method: 'POST' });

        // Only proceed if this is still the current request
        if (isCurrentContext(pid, thisEpoch)) {
            await loadAllProjectData();
            showToast('已切换到项目', 'success');
        }
    } catch (e) {
        if (isCurrentContext(pid, thisEpoch)) {
            showToast('切换项目失败: ' + e.message, 'error');
        }
    }
}

function showNewProjectDialog() {
    document.getElementById('new-project-name').value = '';
    document.getElementById('new-project-desc').value = '';
    showModal('modal-new-project');
}

async function createProject() {
    const name = document.getElementById('new-project-name').value.trim();
    const description = document.getElementById('new-project-desc').value.trim();

    if (!name) {
        showToast('请输入项目名称', 'error');
        return;
    }

    try {
        const data = await apiJson('/api/projects', {
            method: 'POST',
            body: JSON.stringify({ name, description }),
        });

        // Increment epoch for new project
        requestEpoch++;
        currentProjectId = data.id;

        // Clear all stale views from previous project
        clearAllViews();

        // Reload project list and select new project
        await loadProjects();
        document.getElementById('project-select').value = data.id;

        closeModal('modal-new-project');
        showToast('项目创建成功', 'success');
    } catch (e) {
        showToast('创建项目失败: ' + e.message, 'error');
    }
}

// ---- Document management ----

async function loadDocuments() {
    if (!currentProjectId) return;
    await loadDocumentsWithGuard(currentProjectId, requestEpoch);
}

async function loadDocumentsWithGuard(projectId, epoch) {
    try {
        const data = await apiJson(`/api/projects/${projectId}/documents`);

        // Only update if still current project and epoch
        if (!isCurrentContext(projectId, epoch)) return;

        currentDocuments = data.documents;
        renderDocumentList();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            console.error('Load documents failed:', e);
        }
    }
}

function renderDocumentList() {
    const container = document.getElementById('document-list');

    if (currentDocuments.length === 0) {
        container.innerHTML = '<p class="empty-hint">暂无文档。请导入笔记或加载示例。</p>';
        return;
    }

    container.innerHTML = currentDocuments.map(doc => `
        <div class="document-item">
            <div class="document-info">
                <div class="document-title">${escapeHtml(doc.title)}</div>
                <div class="document-meta">
                    ${doc.source_type === 'file' ? '📄' : doc.source_type === 'sample' ? '📋' : '📝'}
                    ${doc.paragraph_count} 段 · ${escapeHtml(doc.source_name || doc.source_type)} · ${escapeHtml(doc.created_at || '')}
                </div>
            </div>
            <div class="document-actions">
                <button class="btn btn-sm" onclick="viewDocument(${doc.id})">查看</button>
                <button class="btn btn-sm btn-danger" onclick="deleteDocument(${doc.id})">删除</button>
            </div>
        </div>
    `).join('');
}

async function viewDocument(docId) {
    try {
        const data = await apiJson(`/api/documents/${docId}`);
        const doc = data.document;
        const paragraphs = data.paragraphs;

        let content = `## ${escapeHtml(doc.title)}\n\n`;
        content += `来源：${escapeHtml(doc.source_name || doc.source_type)}\n`;
        content += `段落数：${paragraphs.length}\n\n---\n\n`;
        paragraphs.forEach((p, i) => {
            content += `**段落 ${i + 1}** (${escapeHtml(p.source_location || '')})\n\n`;
            content += `> ${escapeHtml(p.content)}\n\n`;
        });

        alert(content);
    } catch (e) {
        showToast('查看文档失败: ' + e.message, 'error');
    }
}

async function deleteDocument(docId) {
    if (!confirm('确定删除此文档及其所有段落？')) return;

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        await api(`/api/documents/${docId}`, { method: 'DELETE' });

        if (!isCurrentContext(projectId, epoch)) return;

        showToast('文档已删除', 'success');
        loadDocuments();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('删除失败: ' + e.message, 'error');
        }
    }
}

// ---- File upload ----

function setupFileUpload() {
    const area = document.getElementById('file-upload-area');
    const input = document.getElementById('file-input');

    area.addEventListener('click', () => input.click());

    area.addEventListener('dragover', (e) => {
        e.preventDefault();
        area.style.borderColor = 'var(--ink-blue)';
        area.style.background = 'var(--ink-blue-pale)';
    });

    area.addEventListener('dragleave', () => {
        area.style.borderColor = '';
        area.style.background = '';
    });

    area.addEventListener('drop', (e) => {
        e.preventDefault();
        area.style.borderColor = '';
        area.style.background = '';
        handleFiles(e.dataTransfer.files);
    });

    input.addEventListener('change', () => {
        handleFiles(input.files);
        input.value = '';
    });
}

async function handleFiles(files) {
    if (!currentProjectId) {
        showToast('请先创建或选择项目', 'error');
        return;
    }

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    for (const file of files) {
        const formData = new FormData();
        formData.append('file', file);
        formData.append('title', file.name.replace(/\.[^.]+$/, ''));

        try {
            const resp = await fetch(`/api/projects/${projectId}/documents`, {
                method: 'POST',
                body: formData,
            });
            const data = await resp.json();

            if (!isCurrentContext(projectId, epoch)) continue;

            if (data.status === 'duplicate') {
                showToast(`"${escapeHtml(data.title)}" 已导入过，已跳过`, 'info');
            } else if (data.status === 'error') {
                showToast(`导入失败: ${escapeHtml(data.error || '未知错误')}`, 'error');
            } else {
                showToast(`"${escapeHtml(data.title)}" 导入成功，${data.paragraph_count} 段`, 'success');
            }
        } catch (e) {
            if (isCurrentContext(projectId, epoch)) {
                showToast(`导入 "${escapeHtml(file.name)}" 失败: ${e.message}`, 'error');
            }
        }
    }

    if (isCurrentContext(projectId, epoch)) {
        loadDocuments();
    }
}

// ---- Paste import ----

async function importPasted() {
    if (!currentProjectId) {
        showToast('请先创建或选择项目', 'error');
        return;
    }

    const title = document.getElementById('paste-title').value.trim();
    const content = document.getElementById('paste-content').value.trim();

    if (!content) {
        showToast('请输入内容', 'error');
        return;
    }

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        const data = await apiJson(`/api/projects/${projectId}/documents`, {
            method: 'POST',
            body: JSON.stringify({
                title: title || '粘贴笔记',
                content,
                source_type: 'paste',
                source_name: '粘贴输入',
            }),
        });

        if (!isCurrentContext(projectId, epoch)) return;

        if (data.status === 'duplicate') {
            showToast('相同内容已导入过', 'info');
        } else if (data.status === 'error') {
            showToast(`导入失败: ${escapeHtml(data.error || '未知错误')}`, 'error');
        } else {
            showToast(`导入成功，${data.paragraph_count} 段`, 'success');
        }

        document.getElementById('paste-title').value = '';
        document.getElementById('paste-content').value = '';
        loadDocuments();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('导入失败: ' + e.message, 'error');
        }
    }
}

// ---- Sample data ----

async function loadSamples() {
    try {
        const data = await apiJson('/api/samples');
        renderSampleList(data.samples);
    } catch (e) {
        console.error('Load samples failed:', e);
    }
}

function renderSampleList(samples) {
    const container = document.getElementById('sample-list');
    container.innerHTML = samples.map(s => `
        <div class="sample-item">
            <div class="sample-info">
                <div class="sample-title">${escapeHtml(s.title)}</div>
                <div class="sample-category">${escapeHtml(s.category)}</div>
            </div>
            <button class="btn btn-sm btn-primary" onclick="importSample('${s.id}')">导入</button>
        </div>
    `).join('');
}

async function importSample(sampleId) {
    if (!currentProjectId) {
        showToast('请先创建或选择项目', 'error');
        return;
    }

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        const data = await apiJson(`/api/projects/${projectId}/import-sample`, {
            method: 'POST',
            body: JSON.stringify({ sample_id: sampleId }),
        });

        if (!isCurrentContext(projectId, epoch)) return;

        if (data.status === 'duplicate') {
            showToast('该示例已导入过', 'info');
        } else if (data.status === 'error') {
            showToast(`导入失败: ${escapeHtml(data.error || '未知错误')}`, 'error');
        } else {
            showToast(`示例导入成功，${data.paragraph_count} 段`, 'success');
        }
        loadDocuments();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('导入示例失败: ' + e.message, 'error');
        }
    }
}

// ---- Search ----

function handleSearchKeyup(event) {
    if (event.key === 'Enter') {
        doSearch();
    }
}

async function doSearch() {
    if (!currentProjectId) {
        showToast('请先创建或选择项目', 'error');
        return;
    }

    const query = document.getElementById('search-input').value.trim();
    const topicId = document.getElementById('topic-filter').value;
    const sequence = ++searchSequence;

    if (!query) {
        document.getElementById('search-results').innerHTML = '<p class="empty-hint">输入关键词开始检索</p>';
        return;
    }

    // Track this request's project and epoch
    const projectId = currentProjectId;
    const thisEpoch = requestEpoch;

    try {
        let url = `/api/projects/${projectId}/search?q=${encodeURIComponent(query)}`;
        if (topicId) url += `&topic_id=${topicId}`;

        const data = await apiJson(url);

        // Only update if this is still the current project and epoch
        if (isCurrentContext(projectId, thisEpoch) && sequence === searchSequence) {
            renderSearchResults(data.results, query);
        }
    } catch (e) {
        if (isCurrentContext(projectId, thisEpoch) && sequence === searchSequence) {
            showToast('检索失败: ' + e.message, 'error');
        }
    }
}

function renderSearchResults(results, query) {
    const container = document.getElementById('search-results');

    if (results.length === 0) {
        container.innerHTML = `<p class="empty-hint">未找到与"${escapeHtml(query)}"相关的内容</p>`;
        return;
    }

    container.innerHTML = `<p class="hint">找到 ${results.length} 条结果</p>` +
        results.map(r => renderEvidenceCard(r)).join('');
}

function renderEvidenceCard(item) {
    const isBookmarked = item.bookmarked;
    const bookmarkClass = isBookmarked ? 'evidence-card bookmarked' : 'evidence-card';
    const bookmarkBtnClass = isBookmarked ? 'btn btn-sm btn-bookmark active' : 'btn btn-sm btn-bookmark';
    const bookmarkText = isBookmarked ? '已收藏' : '收藏';

    let annotationHtml = '';
    if (item.annotation) {
        annotationHtml = `<div class="evidence-annotation">${escapeHtml(item.annotation)}</div>`;
    }

    let topicsHtml = '';
    if (item.topics && item.topics.length > 0) {
        topicsHtml = `<div class="evidence-topics">${item.topics.map(t =>
            `<span class="topic-tag">${escapeHtml(t.name)}</span>`
        ).join('')}</div>`;
    }

    const topicOptions = currentTopics.map(t =>
        `<option value="${t.id}">${escapeHtml(t.name)}</option>`
    ).join('');

    return `
        <div class="${bookmarkClass}" id="evidence-${item.id}">
            <div class="evidence-header">
                <div class="evidence-source">
                    <span class="doc-title">${escapeHtml(item.doc_title || '未知来源')}</span>
                    <span>·</span>
                    <span>${escapeHtml(item.source_location || '')}</span>
                </div>
                <div class="evidence-actions">
                    <button class="${bookmarkBtnClass}" data-bookmark-id="${item.bookmark_id || ''}" onclick="toggleBookmark(${item.id}, ${item.document_id || 'null'})">
                        ${bookmarkText}
                    </button>
                    ${isBookmarked ? `<button class="btn btn-sm" onclick="editAnnotation(${item.bookmark_id})">编辑解读</button>` : ''}
                    <div class="topic-selector">
                        <select onchange="assignTopic(${item.id}, this.value); this.value='';">
                            <option value="">+ 添加主题</option>
                            ${topicOptions}
                        </select>
                    </div>
                </div>
            </div>
            <div class="evidence-content">${highlightText(escapeHtml(item.content), document.getElementById('search-input').value)}</div>
            ${annotationHtml}
            ${topicsHtml}
        </div>
    `;
}

function highlightText(text, query) {
    if (!query) return text;
    const terms = query.split(/\s+/).filter(Boolean);
    let result = text;
    terms.forEach(term => {
        const regex = new RegExp(`(${term.replace(/[.*+?^${}()|[\]\\]/g, '\\$&')})`, 'gi');
        result = result.replace(regex, '<mark>$1</mark>');
    });
    return result;
}

// ---- Topics ----

async function loadTopics() {
    if (!currentProjectId) return;
    await loadTopicsWithGuard(currentProjectId, requestEpoch);
}

async function loadTopicsWithGuard(projectId, epoch) {
    try {
        const data = await apiJson(`/api/projects/${projectId}/topics`);

        if (!isCurrentContext(projectId, epoch)) return;

        currentTopics = data.topics;
        renderTopicFilter();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            console.error('Load topics failed:', e);
        }
    }
}

function renderTopicFilter() {
    const select = document.getElementById('topic-filter');
    const currentVal = select.value;
    select.innerHTML = '<option value="">全部主题</option>';
    currentTopics.forEach(t => {
        const opt = document.createElement('option');
        opt.value = t.id;
        opt.textContent = `${escapeHtml(t.name)} (${t.paragraph_count})`;
        select.appendChild(opt);
    });
    select.value = currentVal;
}

function showNewTopicDialog() {
    document.getElementById('new-topic-name').value = '';
    showModal('modal-new-topic');
}

async function createTopic() {
    const name = document.getElementById('new-topic-name').value.trim();
    if (!name) {
        showToast('请输入主题名称', 'error');
        return;
    }

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        await apiJson(`/api/projects/${projectId}/topics`, {
            method: 'POST',
            body: JSON.stringify({ name }),
        });

        if (!isCurrentContext(projectId, epoch)) return;

        closeModal('modal-new-topic');
        showToast('主题创建成功', 'success');
        loadTopics();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('创建主题失败: ' + e.message, 'error');
        }
    }
}

async function assignTopic(paragraphId, topicId) {
    if (!topicId || !currentProjectId) return;

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        await apiJson(`/api/paragraphs/${paragraphId}/topics`, {
            method: 'POST',
            body: JSON.stringify({
                topic_id: parseInt(topicId),
                project_id: projectId
            }),
        });

        if (!isCurrentContext(projectId, epoch)) return;

        showToast('主题已添加', 'success');
        doSearch();
        loadTopics();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('添加主题失败: ' + e.message, 'error');
        }
    }
}

// ---- Bookmarks ----

async function toggleBookmark(paragraphId, documentId) {
    if (!currentProjectId) return;

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    // Check if already bookmarked by looking at the card
    const card = document.getElementById(`evidence-${paragraphId}`);
    const isBookmarked = card && card.classList.contains('bookmarked');

    if (isBookmarked) {
        // Find bookmark ID from the button
        const btn = card.querySelector('.btn-bookmark');
        const bookmarkId = btn ? btn.dataset.bookmarkId : null;

        if (bookmarkId) {
            try {
                await api(`/api/bookmarks/${bookmarkId}?project_id=${projectId}`, { method: 'DELETE' });

                if (!isCurrentContext(projectId, epoch)) return;

                showToast('已取消收藏', 'success');
                doSearch();
                loadBookmarks();
            } catch (e) {
                if (isCurrentContext(projectId, epoch)) {
                    showToast('取消收藏失败: ' + e.message, 'error');
                }
            }
        }
    } else {
        try {
            const data = await apiJson('/api/bookmarks', {
                method: 'POST',
                body: JSON.stringify({
                    paragraph_id: paragraphId,
                    project_id: projectId,
                    annotation: '',
                }),
            });

            if (!isCurrentContext(projectId, epoch)) return;

            if (data.error) {
                showToast(data.error, 'error');
            } else {
                showToast('已收藏', 'success');
                doSearch();
                loadBookmarks();
            }
        } catch (e) {
            if (isCurrentContext(projectId, epoch)) {
                showToast('收藏失败: ' + e.message, 'error');
            }
        }
    }
}

async function loadBookmarks() {
    if (!currentProjectId) return;
    await loadBookmarksWithGuard(currentProjectId, requestEpoch);
}

async function loadBookmarksWithGuard(projectId, epoch) {
    try {
        const data = await apiJson(`/api/projects/${projectId}/bookmarks`);

        if (!isCurrentContext(projectId, epoch)) return;

        currentBookmarks = data.bookmarks;
        renderBookmarkList();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            console.error('Load bookmarks failed:', e);
        }
    }
}

function renderBookmarkList() {
    const container = document.getElementById('bookmark-list');

    if (currentBookmarks.length === 0) {
        container.innerHTML = '<p class="empty-hint">暂无收藏。在检索结果中点击"收藏"按钮添加证据。</p>';
        return;
    }

    container.innerHTML = currentBookmarks.map(bm => {
        let topicsHtml = '';
        if (bm.topics && bm.topics.length > 0) {
            topicsHtml = `<div class="bookmark-topics">${bm.topics.map(t =>
                `<span class="topic-tag">${escapeHtml(t.name)}</span>`
            ).join('')}</div>`;
        }

        let annotationHtml = '';
        if (bm.annotation) {
            annotationHtml = `<div class="bookmark-annotation">${escapeHtml(bm.annotation)}</div>`;
        }

        return `
            <div class="bookmark-card">
                <div class="bookmark-source">
                    <span class="doc-title">${escapeHtml(bm.doc_title || '未知来源')}</span>
                    <span>·</span>
                    <span>${escapeHtml(bm.source_location || '')}</span>
                    <span>·</span>
                    <span>${escapeHtml(bm.created_at || '')}</span>
                </div>
                <div class="bookmark-content">${escapeHtml(bm.content)}</div>
                ${annotationHtml}
                ${topicsHtml}
                <div class="bookmark-actions">
                    <button class="btn btn-sm" onclick="editAnnotation(${bm.bookmark_id})">编辑解读</button>
                    <button class="btn btn-sm btn-danger" onclick="removeBookmark(${bm.bookmark_id})">取消收藏</button>
                </div>
            </div>
        `;
    }).join('');
}

function editAnnotation(bookmarkId) {
    const bm = currentBookmarks.find(b => b.bookmark_id === bookmarkId);
    const textarea = document.getElementById('edit-annotation-text');
    const hiddenInput = document.getElementById('edit-annotation-bookmark-id');

    textarea.value = bm ? bm.annotation || '' : '';
    hiddenInput.value = bookmarkId;
    showModal('modal-edit-annotation');
}

async function saveAnnotation() {
    const bookmarkId = document.getElementById('edit-annotation-bookmark-id').value;
    const annotation = document.getElementById('edit-annotation-text').value.trim();

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        await apiJson(`/api/bookmarks/${bookmarkId}`, {
            method: 'PUT',
            body: JSON.stringify({
                annotation,
                project_id: projectId
            }),
        });

        if (!isCurrentContext(projectId, epoch)) return;

        closeModal('modal-edit-annotation');
        showToast('解读已保存', 'success');
        loadBookmarks();
        doSearch();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('保存失败: ' + e.message, 'error');
        }
    }
}

async function removeBookmark(bookmarkId) {
    if (!confirm('确定取消收藏此证据？')) return;

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        await api(`/api/bookmarks/${bookmarkId}?project_id=${projectId}`, { method: 'DELETE' });

        if (!isCurrentContext(projectId, epoch)) return;

        showToast('已取消收藏', 'success');
        loadBookmarks();
        doSearch();
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('取消收藏失败: ' + e.message, 'error');
        }
    }
}

// ---- Report ----

async function generateReport() {
    if (!currentProjectId) {
        showToast('请先创建或选择项目', 'error');
        return;
    }

    const projectId = currentProjectId;
    const thisEpoch = requestEpoch;
    const sequence = ++reportSequence;

    try {
        const data = await apiJson(`/api/projects/${projectId}/report`);

        if (!isCurrentContext(projectId, thisEpoch) || sequence !== reportSequence) return;

        if (data.error) {
            document.getElementById('report-preview').innerHTML =
                `<p class="empty-hint">${escapeHtml(data.error)}</p>`;
            return;
        }

        const preview = document.getElementById('report-preview');
        preview.textContent = data.markdown;
        showToast('报告已生成', 'success');
    } catch (e) {
        if (isCurrentContext(projectId, thisEpoch) && sequence === reportSequence) {
            showToast('生成报告失败: ' + e.message, 'error');
        }
    }
}

async function downloadReport() {
    if (!currentProjectId) {
        showToast('请先创建或选择项目', 'error');
        return;
    }

    const projectId = currentProjectId;
    const epoch = requestEpoch;

    try {
        const resp = await fetch(`/api/projects/${projectId}/report/download`);
        if (!resp.ok) {
            const err = await resp.json();
            throw new Error(err.error || '下载失败');
        }

        if (!isCurrentContext(projectId, epoch)) return;

        const blob = await resp.blob();
        const url = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = url;
        a.download = `研读报告_${new Date().toISOString().slice(0, 10)}.md`;
        document.body.appendChild(a);
        a.click();
        document.body.removeChild(a);
        URL.revokeObjectURL(url);
        showToast('报告已下载', 'success');
    } catch (e) {
        if (isCurrentContext(projectId, epoch)) {
            showToast('下载失败: ' + e.message, 'error');
        }
    }
}

// ---- Utilities ----

function escapeHtml(text) {
    if (!text) return '';
    const div = document.createElement('div');
    div.textContent = String(text);
    return div.innerHTML;
}

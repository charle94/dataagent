let sessionId = localStorage.getItem('pda_session_id') || null;
let ontology = null;

const $ = (id) => document.getElementById(id);

function modelText(m) {
  if (!m) return '-';
  return [
    `模型: ${m.model}`,
    `思考: ${m.reasoning_effort || '-'} / thinking=${m.thinking_enabled}`,
    `base_url: ${m.base_url}`,
    `密钥环境变量: ${m.api_key_env} (${m.api_key_configured ? '已配置' : '未配置'})`,
  ].join('\n');
}

async function api(path, opts = {}) {
  const res = await fetch(path, opts);
  const text = await res.text();
  let data;
  try { data = JSON.parse(text); } catch { data = { detail: text }; }
  if (!res.ok) throw new Error(data.detail || res.statusText);
  return data;
}

function renderFiles(files) {
  const ul = $('fileList');
  ul.innerHTML = '';
  (files || []).forEach(f => {
    const li = document.createElement('li');
    li.textContent = `${f.path} (${f.size} bytes)`;
    ul.appendChild(li);
  });
}

function renderHits(hits) {
  const ul = $('hitList');
  ul.innerHTML = '';
  (hits || []).forEach(h => {
    const li = document.createElement('li');
    li.innerHTML = `<span class="pill">${h.kind}</span><b>${h.name}</b> <span class="muted">${h.score.toFixed(1)}</span><div class="muted">${h.snippet || ''}</div>`;
    ul.appendChild(li);
  });
}

function renderOntology(ont) {
  ontology = ont;
  const ul = $('ontoList');
  ul.innerHTML = '';
  if (!ont) { ul.innerHTML = '<li class="muted">暂无本体，请先推断</li>'; return; }
  const add = (title, items) => {
    const h = document.createElement('li');
    h.innerHTML = `<b>${title}</b>`;
    ul.appendChild(h);
    items.forEach(it => ul.appendChild(it));
  };
  add('概念', (ont.concepts || []).map(c => {
    const li = document.createElement('li');
    li.innerHTML = `<span class="pill">${c.status}</span>${c.name}<div class="muted">${c.description || ''}</div>
      <div class="row" style="margin-top:6px">
        <button class="secondary" data-kind="concept" data-target="${c.name}" data-status="reviewed">标记 reviewed</button>
        <button class="secondary" data-kind="concept" data-target="${c.name}" data-status="certified">标记 certified</button>
      </div>`;
    return li;
  }));
  add('关系', (ont.relationships || []).map(r => {
    const li = document.createElement('li');
    const ev = r.evidence || {};
    li.innerHTML = `<span class="pill ${ev.validated ? 'ok' : 'warn'}">${r.status}</span>${r.left_table}.${r.left_column} → ${r.right_table}.${r.right_column} (${r.cardinality})
      <div class="muted">validated=${ev.validated} join_rows=${ev.join_row_count ?? '-'}</div>
      <div class="row" style="margin-top:6px">
        <button class="secondary" data-kind="relationship" data-target="${r.name}" data-status="reviewed">标记 reviewed</button>
      </div>`;
    return li;
  }));
  add('指标', (ont.metrics || []).map(m => {
    const li = document.createElement('li');
    li.innerHTML = `<span class="pill">${m.status}</span>${m.name}<div class="muted">${m.description || ''}</div><div class="sql">${m.sql || ''}</div>`;
    return li;
  }));
  add('待确认', (ont.review_queue || []).map(r => {
    const li = document.createElement('li');
    li.innerHTML = `<span class="pill warn">${r.status}</span>[${r.kind}] ${r.target}<div class="muted">${r.message || ''}</div>`;
    return li;
  }));
  ul.querySelectorAll('button[data-kind]').forEach(btn => {
    btn.onclick = async () => {
      await api(`/api/session/${sessionId}/ontology`, {
        method: 'PATCH',
        headers: {'Content-Type': 'application/json'},
        body: JSON.stringify({ updates: [{ kind: btn.dataset.kind, target: btn.dataset.target, status: btn.dataset.status }] }),
      }).then(d => {
        renderOntology(d.ontology);
        $('ontoStatus').textContent = '已更新状态';
      }).catch(e => alert(e.message));
    };
  });
}

function addBubble(role, html) {
  const div = document.createElement('div');
  div.className = 'bubble ' + role;
  div.innerHTML = html;
  $('messages').appendChild(div);
  $('messages').scrollTop = $('messages').scrollHeight;
  return div;
}

function parsePreviewTable(text) {
  if (!text) return '';
  const lines = text.trim().split('\n').filter(Boolean);
  if (lines.length < 2) return `<div class="sql">${escapeHtml(text)}</div>`;
  const header = lines[0].split(' | ');
  let bodyLines = lines.slice(2);
  if (lines[1] && lines[1].includes('-+-')) bodyLines = lines.slice(2);
  else bodyLines = lines.slice(1);
  let html = '<table class="result"><thead><tr>' + header.map(h => `<th>${escapeHtml(h)}</th>`).join('') + '</tr></thead><tbody>';
  bodyLines.forEach(line => {
    if (line.startsWith('...')) return;
    const cols = line.split(' | ');
    html += '<tr>' + cols.map(c => `<td>${escapeHtml(c)}</td>`).join('') + '</tr>';
  });
  html += '</tbody></table>';
  return html;
}

function escapeHtml(s) {
  return String(s).replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function ensureSession(forceNew = false) {
  if (!forceNew && sessionId) {
    try {
      const info = await api(`/api/session/${sessionId}`);
      $('sessionId').textContent = 'session: ' + sessionId;
      $('modelMeta').textContent = modelText(info.model);
      renderFiles(info.files);
      $('ontoStatus').textContent = info.has_ontology
        ? `已有本体：概念 ${info.ontology_summary.concepts} / 关系 ${info.ontology_summary.relationships}；已推断表 ${(info.ontology_summary.inferred_tables||[]).join(',')||'-'}；检索=${info.retrieval_algorithm||'rrf'}`
        : `尚未推断本体；历史代码目录已配置=${info.history_code_dir ? '是' : '否'}；检索=${info.retrieval_algorithm||'rrf'}`;
      return info;
    } catch {
      sessionId = null;
      localStorage.removeItem('pda_session_id');
    }
  }
  const created = await api('/api/session', { method: 'POST' });
  sessionId = created.session_id;
  localStorage.setItem('pda_session_id', sessionId);
  $('sessionId').textContent = 'session: ' + sessionId;
  $('modelMeta').textContent = modelText(created.model);
  renderFiles(created.files);
  $('ontoStatus').textContent = '新会话已创建，默认挂载示例数据';
  return created;
}

async function refreshOntology() {
  const d = await api(`/api/session/${sessionId}/ontology`);
  renderOntology(d.ontology);
}

async function loadTables() {
  const d = await api(`/api/session/${sessionId}/tables`);
  $('tablesBox').textContent = JSON.stringify(d.tables, null, 2);
}

$('btnNewSession').onclick = () => ensureSession(true);
$('btnUseSample').onclick = async () => {
  await api(`/api/session/${sessionId}/sources/sample`, { method: 'POST' });
  await ensureSession(false);
};
$('fileUpload').onchange = async (e) => {
  const f = e.target.files[0];
  if (!f) return;
  const fd = new FormData();
  fd.append('file', f);
  $('ontoStatus').textContent = '上传中…';
  try {
    const d = await api(`/api/session/${sessionId}/upload`, { method: 'POST', body: fd });
    renderFiles(d.files);
    $('ontoStatus').textContent = '上传成功，已切换到 uploads 数据源';
  } catch (err) {
    alert(err.message);
  }
};
$('btnInfer').onclick = async () => {
  $('ontoStatus').textContent = '正在推断本体（调用真实模型，可能需要几十秒）…';
  $('btnInfer').disabled = true;
  try {
    const d = await api(`/api/session/${sessionId}/infer?use_llm=true`, { method: 'POST' });
    renderOntology(d.ontology);
    $('ontoStatus').textContent = `推断完成：概念 ${d.ontology.concepts.length}，关系 ${d.ontology.relationships.length}`;
    $('modelMeta').textContent = modelText(d.model);
  } catch (err) {
    $('ontoStatus').textContent = '推断失败: ' + err.message;
  } finally {
    $('btnInfer').disabled = false;
  }
};
$('btnRefreshOnto').onclick = () => refreshOntology().catch(e => alert(e.message));
$('btnSearch').onclick = async () => {
  const q = $('searchInput').value.trim();
  if (!q) return;
  const d = await api(`/api/session/${sessionId}/search`, {
    method: 'POST', headers: {'Content-Type':'application/json'}, body: JSON.stringify({query:q, limit:10})
  });
  renderHits(d.hits);
};
$('btnResetChat').onclick = async () => {
  await api(`/api/session/${sessionId}/chat/reset`, { method: 'POST' });
  $('messages').innerHTML = '';
};
$('btnAsk').onclick = async () => {
  const q = $('question').value.trim();
  if (!q) return;
  addBubble('user', escapeHtml(q));
  $('question').value = '';
  $('askProgress').textContent = '检索历史口径并渐进推断（如需）→ 问答中（DeepSeek flash / reasoning=max）…';
  $('btnAsk').disabled = true;
  try {
    const d = await api(`/api/session/${sessionId}/ask`, {
      method: 'POST',
      headers: {'Content-Type': 'application/json'},
      body: JSON.stringify({ question: q }),
    });
        const trace = (d.tool_trace || []).map(t => `<li>${escapeHtml(t.tool || '')} ${t.is_error ? '❌' : '✅'}</li>`).join('');
    const prog = d.progressive || {};
    const hist = (prog.retrieved_history || []).map(h => {
      const full = (h.content !== undefined && h.content !== null) ? h.content : (h.snippet || '');
      const chunk = (h.chunk_count && h.chunk_count > 1) ? ` 片段 ${h.chunk_index}/${h.chunk_count}` : '';
      const trunc = h.content_truncated ? ' <span class="muted">（片段过长，已截断）</span>' : '';
      const expandable = full && full !== (h.snippet || '');
      return `<li><b>${escapeHtml(h.path || '')}</b>${escapeHtml(chunk)} <span class="muted">#${h.rank} ${escapeHtml(h.algorithm || '')} ${(h.score||0).toFixed(3)}</span><div class="muted">${escapeHtml(h.title || '')}</div><div class="muted">${escapeHtml(h.snippet || '')}</div>` +
        (expandable || full.includes('\n') ? `<details class="hist-full"><summary>展开完整代码片段</summary><pre class="sql hist-code">${escapeHtml(full)}</pre>${trunc}</details>` : '') +
        `</li>`;
    }).join('');
    const progHtml = `
      <div class="trace">
        <div><b>渐进式本体</b> 算法=${escapeHtml(prog.retrieval_algorithm || '-')} 耗时=${(prog.retrieval_elapsed_ms||0).toFixed(2)}ms</div>
        <div class="muted">候选表: ${escapeHtml((prog.candidate_tables||[]).join(', ') || '-')}</div>
        <div class="muted">新推断: ${escapeHtml((prog.newly_inferred_tables||[]).join(', ') || '无')}；已有: ${escapeHtml((prog.already_inferred_tables||[]).join(', ') || '无')}</div>
        <div>命中历史代码</div>
        <ul>${hist || '<li class=\"muted\">无</li>'}</ul>
        <div class="muted">${escapeHtml((prog.notes||[]).join(' | '))}</div>
      </div>`;
    const html = [
      `<div>${escapeHtml(d.answer || '')}</div>`,
      d.sql ? `<div class="sql">${escapeHtml(d.sql)}</div>` : '',
      parsePreviewTable(d.sql_preview || ''),
      progHtml,
      `<div class="trace">工具轨迹（sql_calls=${d.sql_calls}）<ul>${trace}</ul></div>`,
    ].join('');
    addBubble('bot', html);
    if (d.auto_inferred || (prog.newly_inferred_tables || []).length) refreshOntology().catch(() => {});
    $('modelMeta').textContent = modelText(d.model);
  } catch (err) {
    addBubble('bot', '错误: ' + escapeHtml(err.message));
  } finally {
    $('askProgress').textContent = '';
    $('btnAsk').disabled = false;
  }
};

document.querySelectorAll('.tabs button').forEach(btn => {
  btn.onclick = async () => {
    document.querySelectorAll('.tabs button').forEach(b => b.classList.remove('active'));
    btn.classList.add('active');
    ['chat','ontology','tables'].forEach(name => {
      const el = document.getElementById('tab-' + name);
      if (name === btn.dataset.tab) el.classList.remove('hidden'); else el.classList.add('hidden');
    });
    if (btn.dataset.tab === 'ontology') refreshOntology().catch(() => {});
    if (btn.dataset.tab === 'tables') loadTables().catch(e => $('tablesBox').textContent = e.message);
  };
});

ensureSession(false).catch(e => {
  $('modelMeta').textContent = '初始化失败: ' + e.message;
});

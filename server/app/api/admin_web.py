"""Self-contained Web Admin Console served at GET /admin (zero external CDN dependencies)."""
from __future__ import annotations

ADMIN_HTML = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<title>NutriPulse 管理员控制台</title>
<style>
  :root {
    --green:#2ECC71; --deep:#18392C; --bg:#F4F6F8; --card:#FFFFFF;
    --ink:#1F2937; --muted:#6B7280; --line:#E5E7EB; --red:#EF4444; --amber:#D97706;
  }
  * { box-sizing:border-box; }
  body { margin:0; font-family:-apple-system,BlinkMacSystemFont,"Segoe UI","PingFang SC","Microsoft YaHei",sans-serif; background:var(--bg); color:var(--ink); }
  header { background:var(--deep); color:#fff; padding:16px 24px; display:flex; align-items:center; justify-content:space-between; }
  header h1 { margin:0; font-size:18px; display:flex; align-items:center; gap:8px; }
  .dot { width:10px; height:10px; border-radius:50%; background:var(--green); display:inline-block; }
  main { max-width:1080px; margin:24px auto; padding:0 16px 48px; }
  .card { background:var(--card); border-radius:16px; padding:20px; margin-bottom:16px; box-shadow:0 4px 18px rgba(0,0,0,.04); border:1px solid var(--line); }
  .login-box { max-width:420px; margin:64px auto; }
  label { display:block; font-size:13px; color:var(--muted); margin-bottom:6px; }
  input[type=text], input[type=password], input[type=number] {
    width:100%; padding:10px 12px; border:1px solid var(--line); border-radius:10px; font-size:14px; outline:none;
  }
  input:focus { border-color:var(--green); }
  button {
    border:none; border-radius:10px; padding:9px 14px; font-size:13px; font-weight:600; cursor:pointer;
    background:var(--green); color:#fff;
  }
  button.secondary { background:#EEF2F6; color:var(--ink); }
  button.danger { background:#FEE2E2; color:#B91C1C; }
  button.warn { background:#FEF3C7; color:#92400E; }
  button:disabled { opacity:.5; cursor:not-allowed; }
  .grid { display:grid; grid-template-columns:repeat(auto-fit, minmax(180px, 1fr)); gap:12px; margin-bottom:16px; }
  .kpi { background:var(--card); border-radius:14px; padding:16px; border:1px solid var(--line); }
  .kpi .v { font-size:26px; font-weight:800; color:var(--deep); margin-top:4px; }
  .kpi .k { font-size:12px; color:var(--muted); }
  table { width:100%; border-collapse:collapse; font-size:13px; }
  th, td { text-align:left; padding:10px 8px; border-bottom:1px solid var(--line); vertical-align:middle; }
  th { color:var(--muted); font-weight:600; }
  .badge { display:inline-block; padding:3px 9px; border-radius:999px; font-size:11px; font-weight:700; }
  .b-PENDING { background:#FEF3C7; color:#92400E; }
  .b-ACTIVE { background:#DCFCE7; color:#166534; }
  .b-DISABLED, .b-REJECTED { background:#FEE2E2; color:#991B1B; }
  .row-actions { display:flex; flex-wrap:wrap; gap:6px; align-items:center; }
  .quota-input { width:78px !important; padding:6px 8px !important; }
  .err { color:#B91C1C; font-size:13px; margin-top:8px; }
  .ok { color:#15803D; font-size:13px; margin-top:8px; }
  .hidden { display:none; }
</style>
</head>
<body>
<header>
  <h1><span class="dot"></span> NutriPulse 管理员控制台</h1>
  <div id="top-actions" class="hidden">
    <span id="admin-name" style="margin-right:12px;font-size:13px;opacity:.85;"></span>
    <button class="secondary" onclick="loadAll()">刷新</button>
    <button class="danger" onclick="logout()">退出</button>
  </div>
</header>
<main>
  <section id="login-view" class="card login-box">
    <h2 style="margin-top:0;">管理员登录</h2>
    <p style="font-size:13px;color:var(--muted);">用于审批新注册用户、管控每人每日 AI 额度与查看缓存命中率。</p>
    <div style="margin-bottom:12px;">
      <label>管理员用户名</label>
      <input id="u" type="text" value="admin" autocomplete="username" />
    </div>
    <div style="margin-bottom:16px;">
      <label>密码</label>
      <input id="p" type="password" placeholder="输入管理员密码" autocomplete="current-password" />
    </div>
    <button style="width:100%;padding:12px;" onclick="login()">登录控制台</button>
    <div id="login-err" class="err"></div>
  </section>

  <section id="dash-view" class="hidden">
    <div class="grid" id="kpis"></div>

    <div class="card">
      <div style="display:flex;justify-content:space-between;align-items:center;margin-bottom:10px;">
        <h3 style="margin:0;">待审批注册申请</h3>
        <span id="pending-tip" style="font-size:12px;color:var(--muted);"></span>
      </div>
      <div id="pending-wrap"></div>
    </div>

    <div class="card">
      <h3 style="margin-top:0;">全部用户与每日 AI 额度管控</h3>
      <div id="msg" class="ok"></div>
      <div style="overflow-x:auto;">
        <table>
          <thead>
            <tr>
              <th>账号 / 昵称</th>
              <th>状态</th>
              <th>角色</th>
              <th>今日 AI 已用 / 缓存命中</th>
              <th>每日 AI 额度</th>
              <th>操作</th>
            </tr>
          </thead>
          <tbody id="users-tbody"></tbody>
        </table>
      </div>
    </div>
  </section>
</main>
<script>
const TOKEN_KEY = 'nutripulse_admin_token';
function getToken() { return localStorage.getItem(TOKEN_KEY) || ''; }
function setToken(t) { t ? localStorage.setItem(TOKEN_KEY, t) : localStorage.removeItem(TOKEN_KEY); }

async function api(method, path, body) {
  const headers = { 'Accept': 'application/json' };
  const t = getToken();
  if (t) headers['Authorization'] = 'Bearer ' + t;
  if (body !== undefined) headers['Content-Type'] = 'application/json';
  const res = await fetch('/api/v1' + path, { method, headers, body: body !== undefined ? JSON.stringify(body) : undefined });
  const json = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(json.message || ('HTTP ' + res.status));
  return json.data;
}

async function login() {
  document.getElementById('login-err').textContent = '';
  try {
    const data = await api('POST', '/auth/login', {
      username: document.getElementById('u').value.trim(),
      password: document.getElementById('p').value
    });
    if (data.user.role !== 'admin') throw new Error('该账号不是管理员，无法进入控制台');
    setToken(data.access_token);
    showDash(data.user.username);
    await loadAll();
  } catch (e) {
    document.getElementById('login-err').textContent = e.message;
  }
}

async function logout() {
  try { await api('POST', '/auth/logout', {}); } catch (_) {}
  setToken('');
  document.getElementById('dash-view').classList.add('hidden');
  document.getElementById('top-actions').classList.add('hidden');
  document.getElementById('login-view').classList.remove('hidden');
}

function showDash(name) {
  document.getElementById('admin-name').textContent = '管理员：' + name;
  document.getElementById('login-view').classList.add('hidden');
  document.getElementById('dash-view').classList.remove('hidden');
  document.getElementById('top-actions').classList.remove('hidden');
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, c => ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'}[c]));
}

async function loadAll() {
  const [ov, users] = await Promise.all([api('GET', '/admin/overview'), api('GET', '/admin/users')]);
  document.getElementById('kpis').innerHTML = `
    <div class="kpi"><div class="k">总用户 / 活跃</div><div class="v">${ov.users.total} / ${ov.users.active}</div></div>
    <div class="kpi"><div class="k">待审批申请</div><div class="v" style="color:${ov.users.pending ? '#D97706' : '#18392C'}">${ov.users.pending}</div></div>
    <div class="kpi"><div class="k">今日真实 LLM 调用</div><div class="v">${ov.ai_usage.today_llm_calls}</div></div>
    <div class="kpi"><div class="k">今日缓存免费命中</div><div class="v" style="color:#15803D">${ov.ai_usage.today_cache_hits}</div></div>
    <div class="kpi"><div class="k">累计估算费用</div><div class="v">¥${ov.ai_usage.estimated_total_rmb.toFixed(3)}</div></div>
  `;

  const pending = users.filter(u => u.status === 'PENDING');
  document.getElementById('pending-tip').textContent = pending.length ? `共 ${pending.length} 条待处理` : '暂无待审批用户';
  document.getElementById('pending-wrap').innerHTML = pending.length === 0
    ? '<p style="font-size:13px;color:var(--muted);margin:0;">当前没有等待审核的新用户。</p>'
    : pending.map(u => `
      <div style="display:flex;justify-content:space-between;align-items:center;padding:10px 0;border-bottom:1px solid var(--line);gap:12px;flex-wrap:wrap;">
        <div>
          <strong>${esc(u.username)}</strong>（${esc(u.display_name)}）
          <div style="font-size:12px;color:var(--muted);">备注：${esc(u.note || '无')} · 申请时间 ${esc(u.created_at)}</div>
        </div>
        <div class="row-actions">
          <input class="quota-input" id="pq-${esc(u.user_id)}" type="number" min="0" max="10000" value="${u.daily_ai_quota}" title="每日 AI 额度" />
          <button onclick="approve('${esc(u.user_id)}')">批准</button>
          <button class="danger" onclick="rejectUser('${esc(u.user_id)}')">拒绝</button>
        </div>
      </div>`).join('');

  document.getElementById('users-tbody').innerHTML = users.map(u => `
    <tr>
      <td><strong>${esc(u.username)}</strong><div style="font-size:12px;color:var(--muted);">${esc(u.display_name)}</div></td>
      <td><span class="badge b-${esc(u.status)}">${esc(u.status)}</span></td>
      <td>${esc(u.role)}</td>
      <td>${u.used_today} 次 <span style="color:#15803D;">(缓存 ${u.cache_hits_today})</span><div style="font-size:11px;color:var(--muted);">累计 ${u.used_total} 次</div></td>
      <td>
        <div class="row-actions">
          <input class="quota-input" id="q-${esc(u.user_id)}" type="number" min="0" max="10000" value="${u.daily_ai_quota}" />
          <button class="secondary" onclick="saveQuota('${esc(u.user_id)}')">存额度</button>
        </div>
      </td>
      <td>
        <div class="row-actions">
          ${u.status === 'PENDING' ? `<button onclick="approve('${esc(u.user_id)}')">批准</button>` : ''}
          ${u.status === 'ACTIVE' && u.role !== 'admin' ? `<button class="warn" onclick="setStatus('${esc(u.user_id)}','DISABLED')">禁用</button>` : ''}
          ${(u.status === 'DISABLED' || u.status === 'REJECTED') ? `<button onclick="setStatus('${esc(u.user_id)}','ACTIVE')">启用</button>` : ''}
        </div>
      </td>
    </tr>`).join('');
}

async function approve(id) {
  const input = document.getElementById('pq-' + id) || document.getElementById('q-' + id);
  const quota = parseInt(input ? input.value : '20', 10);
  await api('POST', `/admin/users/${id}/approve`, { daily_ai_quota: isNaN(quota) ? 20 : quota });
  document.getElementById('msg').textContent = '已批准该用户并生效额度设置';
  await loadAll();
}
async function rejectUser(id) {
  await api('POST', `/admin/users/${id}/reject`, {});
  document.getElementById('msg').textContent = '已拒绝该注册申请';
  await loadAll();
}
async function saveQuota(id) {
  const quota = parseInt(document.getElementById('q-' + id).value, 10);
  await api('PATCH', `/admin/users/${id}`, { daily_ai_quota: quota });
  document.getElementById('msg').textContent = `已将每日 AI 额度更新为 ${quota} 次`;
  await loadAll();
}
async function setStatus(id, status) {
  await api('PATCH', `/admin/users/${id}`, { status });
  document.getElementById('msg').textContent = `已将用户状态更新为 ${status}`;
  await loadAll();
}

(async () => {
  if (getToken()) {
    try {
      const me = await api('GET', '/auth/me');
      if (me.role === 'admin') { showDash(me.username); await loadAll(); return; }
    } catch (_) { setToken(''); }
  }
})();
</script>
</body>
</html>
"""

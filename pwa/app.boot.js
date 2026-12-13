/* 记账渲染 + 数据加载 + 事件绑定 + 启动（必须最后加载） */
function ledgerCardHtml(it, today) {
  const isOpen = it.status === 'open';
  const isDue = isOpen && it.sellDate <= today;
  const state = isOpen
    ? `<span class="tag ${isDue ? 'warn' : 'open'}">${isDue ? '🔔 今日可卖' : '持仓等待'}</span>`
    : `<b style="color:${num(it.netProfit) >= 0 ? '#34D399' : '#FB7185'};font-size:16px;">${money(it.netProfit)}</b>`;
  const uncertain = it.uncertain ? ' <span class="tag warn">日期待核对</span>' : '';
  return `<div class="lof-card ${isDue ? 'hot' : ''}">
    <div class="lg-head">
      <div class="lg-title"><span class="lg-code">${esc(it.code)}</span><span class="lg-name">${esc(it.name)}</span></div>
      <div class="lg-state">${state}</div>
    </div>
    <div class="lg-line">申购 ${esc(it.buyDate)} · ¥${esc(it.amt)} · T+${esc(it.cycle)}</div>
    <div class="lg-line">预计到账 <b class="nowrap">${esc(it.sellDate)}</b>${uncertain}</div>
    ${it.note ? `<div class="lg-note">${esc(it.note)}</div>` : ''}
    <div class="lg-actions">
      ${isOpen ? `<button type="button" class="mini-btn" data-act="close" data-id="${esc(it.id)}">标记已卖 / 记盈亏</button>` : ''}
      <button type="button" class="mini-btn del" data-act="del" data-id="${esc(it.id)}">删除</button>
    </div>
  </div>`;
}

function renderLedger() {
  const arr = getLedger();
  const today = todayStr();
  const openItems = arr.filter(x => x.status === 'open');
  const totalProfit = arr.reduce((s, x) => s + num(x.netProfit), 0);
  document.getElementById('lgCount').textContent = arr.length;
  document.getElementById('lgOpen').textContent = openItems.length;
  const pEl = document.getElementById('lgProfit');
  pEl.textContent = money(totalProfit);
  pEl.style.color = totalProfit >= 0 ? '#34D399' : '#FB7185';

  const dueNow = openItems.filter(x => x.sellDate <= today);
  document.getElementById('dueBannerHome').innerHTML = dueNow.length
    ? `<div class="due-banner">🔔 <strong>到账可卖提醒：</strong>${dueNow.map(x => `${esc(x.code)} ${esc(x.name)} (¥${esc(x.amt)})`).join('、')}，记得 9:30 开盘后卖出落袋！</div>`
    : '';

  document.getElementById('ledgerList').innerHTML = arr.length
    ? arr.map(it => ledgerCardHtml(it, today)).join('')
    : '<div class="empty">还没有实盘申购记录。<br>第一笔下单后记一笔，到期日会自动在首页顶部提醒你卖出。</div>';
}

/* ---------- 远程数据源与原生网络桥（Android / iOS / Mac 三端统一） ---------- */
const REMOTE_URL_KEY = 'daye_lof_remote_url_v1';
const CACHED_DATA_KEY = 'daye_lof_cached_data_v1';
let _nativeReqSeq = 1;
const _nativePending = new Map();

window.__onNativeFetch = function (reqId, ok, body) {
  const cb = _nativePending.get(reqId);
  if (!cb) return;
  _nativePending.delete(reqId);
  if (ok) cb.resolve(body);
  else cb.reject(new Error(body || '原生网络请求失败'));
};

function hasNativeBridge() {
  return !!(
    (window.LofNative && typeof window.LofNative.fetchText === 'function') ||
    (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.lofNative)
  );
}

function nativeFetchText(url) {
  if (window.LofNative && typeof window.LofNative.fetchText === 'function') {
    return new Promise((resolve, reject) => {
      const id = _nativeReqSeq++;
      _nativePending.set(id, { resolve, reject });
      window.LofNative.fetchText(id, url);
    });
  }
  if (window.webkit && window.webkit.messageHandlers && window.webkit.messageHandlers.lofNative) {
    return new Promise((resolve, reject) => {
      const id = _nativeReqSeq++;
      _nativePending.set(id, { resolve, reject });
      window.webkit.messageHandlers.lofNative.postMessage({ cmd: 'fetch', reqId: id, url });
    });
  }
  return fetch(url, { cache: 'no-store' }).then(r => {
    if (!r.ok) throw new Error(`HTTP ${r.status}`);
    return r.text();
  });
}

function normalizeRemoteUrl(raw) {
  const s = (raw || '').trim();
  if (!s) return '';
  if (!/^https?:\/\//i.test(s)) return '';
  if (/\.json(\?.*)?$/i.test(s)) return s;
  return `${s.replace(/\/+$/, '')}/data/latest.json`;
}

function getRemoteUrl() {
  try { return localStorage.getItem(REMOTE_URL_KEY) || ''; } catch (e) { return ''; }
}

function saveCachedData(obj) {
  try { localStorage.setItem(CACHED_DATA_KEY, JSON.stringify(obj)); } catch (e) {}
}

function loadCachedData() {
  try {
    const raw = localStorage.getItem(CACHED_DATA_KEY);
    return raw ? JSON.parse(raw) : null;
  } catch (e) { return null; }
}

function parseJsonPayload(txt) {
  const obj = JSON.parse(txt);
  if (!obj || typeof obj !== 'object' || (!obj.run_time && !obj.top20)) {
    throw new Error('返回的不是有效的 LOF 雷达数据');
  }
  return obj;
}

function configureDataSource() {
  const cur = getRemoteUrl();
  const tip =
    '请输入云端数据源网址（填 GitHub Pages 网址即可，自动补全 /data/latest.json；也可填完整 JSON 地址；留空确定则恢复本机/内置模式）：';
  const input = prompt(tip, cur);
  if (input === null) return;
  const trimmed = input.trim();
  if (!trimmed) {
    try { localStorage.removeItem(REMOTE_URL_KEY); } catch (e) {}
    showToast('已清除云端数据源，恢复默认模式');
    loadData(true);
    return;
  }
  const normalized = normalizeRemoteUrl(trimmed);
  if (!normalized) {
    showToast('网址必须以 http:// 或 https:// 开头', true);
    return;
  }
  try { localStorage.setItem(REMOTE_URL_KEY, normalized); } catch (e) {}
  showToast('已保存数据源，正在同步...');
  loadData(true);
}

/* ---------- 数据加载（云端实时 ➔ Mac本机最新 ➔ 本地缓存 ➔ 内置快照） ---------- */
async function loadData(manual = false) {
  const btn = document.getElementById('refreshBtn');
  btn.disabled = true;
  let remoteErr = '';
  try {
    // 1. 若已配置云端数据源，优先联网拉取
    const remoteUrl = getRemoteUrl();
    if (remoteUrl) {
      try {
        const sep = remoteUrl.includes('?') ? '&' : '?';
        const txt = await nativeFetchText(`${remoteUrl}${sep}t=${Date.now()}`);
        DATA = parseJsonPayload(txt);
        DATA_SOURCE = '云端实时';
        saveCachedData(DATA);
        renderAll();
        if (manual) showToast('已从云端同步最新数据');
        return;
      } catch (e) {
        remoteErr = e && e.message ? e.message : '连接失败';
      }
    }

    // 2. Mac 桌面版未配云端时，优先直读本机工作区最新 data/latest.json
    if (window.__LOF_PLATFORM__ === 'mac' && hasNativeBridge()) {
      try {
        const txt = await nativeFetchText('local://latest');
        DATA = parseJsonPayload(txt);
        DATA_SOURCE = '本机最新';
        saveCachedData(DATA);
        renderAll();
        if (manual) showToast(remoteErr ? `云端失败(${remoteErr})，已读本机最新` : '已同步本机最新数据', !!remoteErr);
        return;
      } catch (e) { /* 本机无文件则继续兜底 */ }
    }

    // 3. HTTP / Android 虚拟域名下读取同目录 ./data/latest.json
    let bundleData = null;
    if (location.protocol.startsWith('http')) {
      try {
        const res = await fetch(`./data/latest.json?t=${Date.now()}`, { cache: 'no-store' });
        if (res.ok) bundleData = await res.json();
      } catch (e) {}
    }
    if (!bundleData && window.__LOF_LATEST__) bundleData = window.__LOF_LATEST__;

    // 4. 对比本地缓存与内置快照，优先展示较新的那份
    const cached = loadCachedData();
    const cachedTs = num(cached && cached.run_ts, 0);
    const bundleTs = num(bundleData && bundleData.run_ts, 0);
    if (cached && (!bundleData || cachedTs >= bundleTs)) {
      DATA = cached;
      DATA_SOURCE = '上次同步';
    } else if (bundleData) {
      DATA = bundleData;
      DATA_SOURCE = hasNativeBridge() || location.protocol === 'file:' ? '内置快照' : '';
    }

    if (DATA) {
      renderAll();
      if (manual) {
        if (remoteErr) showToast(`云端同步失败(${remoteErr})，已用缓存`, true);
        else if (DATA_SOURCE === '内置快照') showToast('未配置云端数据源，当前为内置快照（点右上角⚙配置）', true);
        else showToast('已同步最新数据');
      }
    } else {
      document.getElementById('runTime').textContent = '未找到数据，请先配置数据源或运行雷达';
      if (manual) showToast('刷新失败：未找到数据', true);
    }
  } finally {
    btn.disabled = false;
  }
}

/* file:// 双击预览时才需要的兜底数据脚本（http 下不加载，省 60KB） */
function loadFallbackScript() {
  return new Promise(resolve => {
    const s = document.createElement('script');
    s.src = './data/latest.js';
    s.onload = s.onerror = () => resolve();
    document.head.appendChild(s);
  });
}

/* ---------- 事件绑定（统一委托，不再用内联 onclick） ---------- */
document.addEventListener('click', (e) => {
  const copyEl = e.target.closest('[data-copy]');
  if (copyEl) { copyText(copyEl.dataset.copy); return; }
  const actEl = e.target.closest('[data-act]');
  if (!actEl) return;
  const id = Number(actEl.dataset.id);
  if (actEl.dataset.act === 'close') closeLedgerItem(id);
  else if (actEl.dataset.act === 'del') delLedgerItem(id);
  else if (actEl.dataset.act === 'export') exportLedger();
  else if (actEl.dataset.act === 'import') importLedger();
});

document.querySelectorAll('.tab').forEach(btn => {
  btn.addEventListener('click', () => {
    document.querySelectorAll('.tab').forEach(b => b.classList.remove('active'));
    document.querySelectorAll('.panel').forEach(p => p.classList.remove('active'));
    btn.classList.add('active');
    document.getElementById(`panel-${btn.dataset.tab}`).classList.add('active');
    window.scrollTo(0, 0);
  });
});
function bindSeg(segId, onPick) {
  document.querySelectorAll(`#${segId} button`).forEach(btn => {
    btn.addEventListener('click', () => {
      document.querySelectorAll(`#${segId} button`).forEach(b => b.classList.remove('active'));
      btn.classList.add('active');
      onPick(btn.dataset.filter);
    });
  });
}
bindSeg('marketSeg', f => { marketFilter = f; renderMarket(); });
bindSeg('annSeg', f => { annFilter = f; renderAnns(); });
document.getElementById('searchInput').addEventListener('input', renderMarket);
document.getElementById('refreshBtn').addEventListener('click', () => loadData(true));
const srcBtn = document.getElementById('srcBtn');
if (srcBtn) {
  // 原生 App 或本地打开时显示“⚙ 数据源”配置按钮（网页托管本身自带同源最新数据，也允许自定义）
  srcBtn.style.display = '';
  srcBtn.addEventListener('click', configureDataSource);
}
document.getElementById('addBtn').addEventListener('click', addLedgerItem);
document.getElementById('fCode').addEventListener('input', onCodeInput);
document.getElementById('fDate').value = todayStr();

// 从后台切回前台：补刷数据，并更新“今日可卖”与默认日期（页面跨天常开）
document.addEventListener('visibilitychange', () => {
  if (document.visibilityState !== 'visible') return;
  document.getElementById('fDate').value = todayStr();
  if (DATA) renderLedger();
  loadData(false);
});

if ('serviceWorker' in navigator && location.protocol.startsWith('http')) {
  navigator.serviceWorker.register('./sw.js').catch(() => {});
}

(async () => {
  if (location.protocol === 'file:') await loadFallbackScript();
  loadData(false);
})();

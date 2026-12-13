/* 记账本：存取、录入、平仓、删除（带确认）、备份导入导出 */
function getLedger() {
  try {
    const arr = JSON.parse(localStorage.getItem(LEDGER_KEY) || '[]');
    return Array.isArray(arr) ? arr : [];
  } catch (e) { return []; }
}
function saveLedger(arr) {
  try { localStorage.setItem(LEDGER_KEY, JSON.stringify(arr)); return true; }
  catch (e) { showToast('保存失败：浏览器存储不可用（无痕模式？）', true); return false; }
}

/* 输入代码时，从已加载数据里自动带出名称和到账周期 */
function findFund(code) {
  if (!DATA || !code) return null;
  const pool = [...(DATA.actionable || []), ...(DATA.top20 || []), ...(DATA.watch_paused || []), ...(DATA.universe || [])];
  return pool.find(x => String(x.code) === code) || null;
}
function onCodeInput() {
  const code = document.getElementById('fCode').value.trim();
  const hint = document.getElementById('fHint');
  if (code.length !== 6) { hint.textContent = ''; return; }
  const f = findFund(code);
  if (!f) { hint.textContent = '未在今日扫描列表中找到该代码，请手动填写名称与周期'; return; }
  const nameEl = document.getElementById('fName');
  if (!nameEl.value.trim()) nameEl.value = f.name || '';
  document.getElementById('fCycle').value = f.is_qdii ? '3' : '2';
  hint.textContent = `已识别：${f.name}（${f.settle_days}）· ${f.limit_desc}`;
}

function addLedgerItem() {
  const code = document.getElementById('fCode').value.trim();
  const name = document.getElementById('fName').value.trim() || code;
  const amt = parseFloat(document.getElementById('fAmt').value || '0');
  const cycle = parseInt(document.getElementById('fCycle').value || '2', 10);
  const dateRaw = document.getElementById('fDate').value || todayStr();
  const note = document.getElementById('fNote').value.trim();
  if (!/^\d{6}$/.test(code)) { showToast('请填写 6 位基金代码', true); return; }
  if (!(amt > 0)) { showToast('请填写大于 0 的申购金额', true); return; }
  if (!parseYmd(dateRaw)) { showToast('申购日期格式不正确', true); return; }
  const { date: sellDate, uncertain } = addTradingDays(dateRaw, cycle);
  const arr = getLedger();
  arr.unshift({ id: Date.now(), code, name, amt, cycle, buyDate: dateRaw, sellDate, uncertain, note, status: 'open', netProfit: null });
  if (!saveLedger(arr)) return;
  ['fCode', 'fName', 'fNote'].forEach(id => { document.getElementById(id).value = ''; });
  document.getElementById('fHint').textContent = '';
  showToast(uncertain ? '已记入台账（跨年，到账日待核对）' : '已记入台账！');
  renderLedger();
}

function closeLedgerItem(id) {
  const val = prompt('输入这笔卖出后的实际净盈亏（元，亏钱填负数，如 24.5 或 -3）：');
  if (val === null) return;
  const n = parseFloat(String(val).replace(/[¥,，\s]/g, ''));
  if (!Number.isFinite(n)) { showToast('请输入有效数字', true); return; }
  if (saveLedger(getLedger().map(it => it.id === id ? { ...it, status: 'closed', netProfit: n } : it))) renderLedger();
}

function delLedgerItem(id) {
  const it = getLedger().find(x => x.id === id);
  if (!it) return;
  if (!confirm(`确定删除 ${it.code} ${it.name}（¥${it.amt}）这条记录吗？删除后无法恢复。`)) return;
  if (saveLedger(getLedger().filter(x => x.id !== id))) { showToast('已删除'); renderLedger(); }
}

function exportLedger() {
  const arr = getLedger();
  if (!arr.length) { showToast('台账为空，无需备份', true); return; }
  copyText(JSON.stringify(arr), `已复制 ${arr.length} 条台账备份`);
}

function importLedger() {
  const raw = prompt('粘贴之前“复制备份”得到的内容（将与现有台账合并，重复记录自动跳过）：');
  if (raw === null || !raw.trim()) return;
  let incoming;
  try { incoming = JSON.parse(raw); } catch (e) { showToast('备份内容无法解析', true); return; }
  if (!Array.isArray(incoming)) { showToast('备份格式不正确', true); return; }
  const cur = getLedger();
  const ids = new Set(cur.map(x => x.id));
  const fresh = incoming.filter(x => x && x.id && /^\d{6}$/.test(String(x.code)) && !ids.has(x.id));
  if (saveLedger([...fresh, ...cur].sort((a, b) => b.id - a.id))) {
    showToast(`已导入 ${fresh.length} 条`);
    renderLedger();
  }
}

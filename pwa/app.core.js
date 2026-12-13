'use strict';
/* LOF 智能套利雷达 PWA v4.0 · 核心工具（共享全局状态与通用函数） */
let DATA = null;
let marketFilter = 'all';
let annFilter = 'all';
const LEDGER_KEY = 'daye_lof_ledger_v1';
const STALE_HOURS = 3;
let DATA_SOURCE = ''; // APP 内显示数据来源（远程 / 本机快照）

/* ---------- 通用工具 ---------- */
let toastTimer = null;
function showToast(msg, isErr) {
  const el = document.getElementById('toast');
  el.textContent = msg;
  el.classList.toggle('err', !!isErr);
  el.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => el.classList.remove('show'), isErr ? 2400 : 1600);
}

function esc(s) {
  return String(s ?? '').replace(/[&<>"']/g, m => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[m]));
}

function num(v, d = 0) {
  const n = Number(v);
  return Number.isFinite(n) ? n : d;
}
function fix(v, n) { return num(v).toFixed(n); }
function sign(v) { return num(v) >= 0 ? '+' : ''; }
function money(v, n = 1) {
  const x = num(v);
  return `${x < 0 ? '-' : '+'}¥${Math.abs(x).toFixed(n)}`;
}

function safeUrl(u) {
  try {
    const url = new URL(u, location.href);
    return /^https?:$/.test(url.protocol) ? url.href : '';
  } catch (e) { return ''; }
}

function mdToHtml(md) {
  const safe = esc(md || '').replace(/\*\*(.+?)\*\*/g, '<strong>$1</strong>');
  return safe.split(/\n+/).filter(Boolean).map(line => `<p>${line}</p>`).join('');
}

/* ---------- 本地日期（用设备本地时区，不用 toISOString，避免 UTC 差一天） ---------- */
function pad2(n) { return String(n).padStart(2, '0'); }
function ymd(d) { return `${d.getFullYear()}-${pad2(d.getMonth() + 1)}-${pad2(d.getDate())}`; }
function todayStr() { return ymd(new Date()); }
function parseYmd(s) {
  const m = /^(\d{4})-(\d{2})-(\d{2})$/.exec(s || '');
  return m ? new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]), 12, 0, 0) : null;
}

/* ---------- 2026 年 A 股休市日（来源：上交所休市安排） ---------- */
const HOLIDAY_YEAR = 2026;
const HOLIDAY_RANGES_2026 = [
  ['2026-01-01', '2026-01-03'], // 元旦
  ['2026-02-15', '2026-02-23'], // 春节
  ['2026-04-04', '2026-04-06'], // 清明
  ['2026-05-01', '2026-05-05'], // 劳动节
  ['2026-06-19', '2026-06-21'], // 端午
  ['2026-09-25', '2026-09-27'], // 中秋
  ['2026-10-01', '2026-10-07'], // 国庆
];
const CLOSED_DAYS = (() => {
  const set = new Set();
  HOLIDAY_RANGES_2026.forEach(([a, b]) => {
    for (let d = parseYmd(a); ymd(d) <= b; d.setDate(d.getDate() + 1)) set.add(ymd(d));
  });
  return set;
})();

function isTradingDay(d) {
  const wd = d.getDay();
  return wd !== 0 && wd !== 6 && !CLOSED_DAYS.has(ymd(d));
}

/* 从申购日起往后数 n 个交易日，返回 { date, uncertain }；跨出 2026 年则标记“待核对” */
function addTradingDays(dateStr, n) {
  const d = parseYmd(dateStr) || new Date();
  let added = 0;
  let uncertain = d.getFullYear() !== HOLIDAY_YEAR;
  while (added < n) {
    d.setDate(d.getDate() + 1);
    if (d.getFullYear() !== HOLIDAY_YEAR) uncertain = true;
    if (isTradingDay(d)) added++;
  }
  return { date: ymd(d), uncertain };
}

/* ---------- 一键复制 ---------- */
function legacyCopy(text) {
  const ta = document.createElement('textarea');
  ta.value = text;
  ta.setAttribute('readonly', '');
  ta.style.cssText = 'position:fixed;top:0;left:0;opacity:0;font-size:16px;';
  document.body.appendChild(ta);
  ta.focus();
  ta.select();
  ta.setSelectionRange(0, text.length);
  let ok = false;
  try { ok = document.execCommand('copy'); } catch (e) { ok = false; }
  document.body.removeChild(ta);
  return ok;
}

function copyText(text, okMsg) {
  const done = (ok) => {
    if (ok) showToast(okMsg || `已复制 ${text}`);
    else showToast(`复制失败，请长按手动复制：${text.slice(0, 20)}`, true);
  };
  if (navigator.clipboard && navigator.clipboard.writeText && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(() => done(true)).catch(() => done(legacyCopy(text)));
  } else {
    done(legacyCopy(text));
  }
}

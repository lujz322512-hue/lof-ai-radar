/* 终审卡片 / 外盘滑条 / 时效提示 / 首页渲染 */
const VERDICTS = {
  '值得下手': { cls: 'go', txt: '🟢 终审：值得下手' },
  '谨慎观望': { cls: 'watch', txt: '🟡 终审：谨慎观望' },
  '坚决空仓': { cls: 'stop', txt: '🔴 终审：坚决空仓' },
};

/* 优先用后端给的 verdict；旧数据没有时，先取【…】标记，再按保守优先（空仓 > 观望 > 下手）判断 */
function detectVerdict(ai) {
  if (ai.verdict && VERDICTS[ai.verdict]) return ai.verdict;
  const txt = ai.text || '';
  const m = /【\s*(值得下手|谨慎观望|坚决空仓)\s*】/.exec(txt);
  if (m) return m[1];
  const first = txt.split('\n').find(l => l.trim()) || '';
  for (const k of ['坚决空仓', '谨慎观望', '值得下手']) if (first.includes(k)) return k;
  return '谨慎观望';
}

function renderHero() {
  const ai = DATA.ai_advisor || {};
  const hero = document.getElementById('aiHero');
  if (!(ai.ok && ai.text)) {
    hero.innerHTML = '<div class="hero-meta">本次未生成 AI 终审研判，请查看下方实时校准数据。</div>';
    return;
  }
  const v = VERDICTS[detectVerdict(ai)];
  const bill = ai.token_bill || {};
  const draft = ai.draft || {};
  const paras = String(ai.text).split(/\n+/).filter(Boolean);
  const head = paras.slice(0, 1).join('\n');
  const rest = paras.slice(1).join('\n');
  const restHtml = rest
    ? `<details class="more-toggle"><summary>展开完整终审（${paras.length - 1} 段）▾</summary><div class="hero-body">${mdToHtml(rest)}</div></details>`
    : '';
  let draftHtml = '';
  if (draft.ok) {
    draftHtml = `
      <details class="draft-toggle">
        <summary>🔍 第 1 棒初审草稿 & Token 账单 ▾</summary>
        <div class="draft-box">
          <div class="bill-pill">
            初审 ${esc(bill.draft_model || '-')}：${num(bill.draft_in)}入 + ${num(bill.draft_out)}出 = ${num(bill.draft_total)} tok（约 ¥${fix(bill.est_ds_per_run_cny, 4)}/次，月约 ¥${fix(bill.est_ds_per_month_cny, 2)}）<br>
            终审 ${esc(bill.final_model || ai.model)}：${num(bill.final_in)}入 + ${num(bill.final_out)}出 + 思考${num(bill.final_thought)} = ${num(bill.final_total)} tok
          </div>
          ${mdToHtml(draft.text)}
        </div>
      </details>`;
  }
  hero.innerHTML = `
    <div class="hero-head">
      <span class="hero-badge ${v.cls}">${v.txt}</span>
      <span class="hero-meta">${esc(bill.final_model || ai.model || 'Gemini')} · ${esc(ai.sec ?? '-')}s</span>
    </div>
    <div class="hero-body">${mdToHtml(head)}</div>
    ${restHtml}
    ${draftHtml}`;
}

/* 终审结论与候选卡片矛盾时给出提示 */
function renderVerdictNote() {
  const el = document.getElementById('verdictNote');
  const ai = DATA.ai_advisor || {};
  const act = DATA.actionable || [];
  if (ai.ok && act.length && detectVerdict(ai) === '坚决空仓') {
    el.innerHTML = '<div class="verdict-note">⚠️ 终审结论为「坚决空仓」，下方候选仅是机器筛选结果，不代表建议下单。</div>';
  } else {
    el.innerHTML = '';
  }
}

/* 数据时效提示（超过 STALE_HOURS 小时显示） */
function renderStale() {
  const el = document.getElementById('staleBanner');
  const ts = num(DATA.run_ts, 0) * 1000 || Date.parse(String(DATA.run_time || '').replace(' ', 'T')) || 0;
  if (!ts) { el.innerHTML = ''; return; }
  const hours = (Date.now() - ts) / 3600000;
  if (hours < STALE_HOURS) { el.innerHTML = ''; return; }
  const txt = hours >= 24 ? `${Math.floor(hours / 24)} 天` : `${Math.floor(hours)} 小时`;
  el.innerHTML = `<div class="stale-banner">🕒 数据生成于 ${esc(DATA.run_time)}，已过去约 ${txt}；“盘中”价格仅供参考，请以券商 App 实时行情为准。</div>`;
}

/* 外盘滑条：关键品种在前，其余品种补齐在后（共约 25 项） */
const TICKER_FIRST = ['gb_ndx', 'gb_sox', 'gb_inx', 'hf_NQ', 'hf_ES', 'nf_AG0', 'nf_AU0', 'hf_SI', 'hf_GC', 'hf_CL',
  'rt_hkHSTECH', 'rt_hkHSI', 'sh000300', 'sh000905', 'sz399006', 'fx_susdcnh'];
function renderTicker() {
  const bm = DATA.benchmarks || {};
  const keys = [...TICKER_FIRST.filter(k => bm[k]), ...Object.keys(bm).filter(k => !TICKER_FIRST.includes(k))];
  document.getElementById('globalTicker').innerHTML = keys.map(k => {
    const b = bm[k];
    const chg = num(b.chg_pct);
    return `<div class="t-card">
      <div class="t-name">${esc(b.label)}</div>
      <div class="t-chg ${chg >= 0 ? 'up' : 'down'}">${sign(chg)}${chg.toFixed(2)}%</div>
      <div class="t-px">${esc(b.price)}</div>
    </div>`;
  }).join('') || '<div class="empty" style="width:100%">暂无外盘数据</div>';
}

function renderAll() {
  if (!DATA) return;
  document.getElementById('runTime').textContent =
    `更新 ${DATA.run_time} · 历史 ${DATA.history_days || 1} 天${DATA_SOURCE ? ' · ' + DATA_SOURCE : ''}`;
  document.getElementById('kpiScanned').textContent = DATA.total_scanned ?? '-';
  const act = DATA.actionable || [];
  document.getElementById('kpiActionable').textContent = act.length;
  const gc = (DATA.repos || []).find(r => r.code === '204001') || (DATA.repos || [])[0];
  document.getElementById('kpiRepo').textContent = gc ? gc.rate : '-';
  document.getElementById('capMeta').textContent = `单户本金池 ¥${DATA.capital_cap || 500}`;

  renderStale();
  renderHero();
  renderTicker();
  renderVerdictNote();

  const homeEl = document.getElementById('homeActionable');
  homeEl.innerHTML = act.length
    ? act.map(it => lofCardHtml(it, true)).join('')
    : '<div class="empty">今日暂无满足单户阈值的可申购厚肉。<br>严守纪律空仓观望，安心潜水 🤿</div>';

  renderMarket();
  renderAnns();
  renderLedger();
}

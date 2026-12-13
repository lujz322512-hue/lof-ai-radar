/* LOF 卡片渲染（首页候选与行情页共用） */
function lofCardHtml(it, highlight = false) {
  const est = num(it.est_premium_pct);
  const pCls = est >= 3 ? '' : (est > 0 ? 'mid' : 'neg');
  const exCls = it.exchange === '深市' ? 'sz' : 'sh';
  const stTag = it.can_subscribe
    ? `<span class="tag open">✅ ${esc(it.limit_desc)}</span>`
    : `<span class="tag paused">⏸ ${esc(it.limit_desc)}</span>`;
  const streak = num(it.streak_days);
  const streakTag = streak >= 3
    ? `<span class="tag warn">连续第${streak}天(防砸盘)</span>`
    : (streak > 0 ? `<span class="tag">高溢价第${streak}天</span>` : '');
  const ann = (it.announcements || [])[0];
  let annHtml = '';
  if (ann) {
    const t = String(ann.title || '');
    const short = t.length > 34 ? `${t.slice(0, 34)}…` : t;
    const href = safeUrl(ann.url);
    const label = `${esc(ann.tag)} · ${esc(ann.date)}：${esc(short)}`;
    annHtml = `<div class="lof-ann">${href ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${label}</a>` : label}</div>`;
  }
  const profitRow = it.can_subscribe
    ? `<div>投¥${esc(it.invest_amt)} 免5: <b style="color:#34D399">${money(it.net_profit_mian5)}</b></div>
       <div>不免5对比: <b>${money(it.net_profit_no_mian5)}</b></div>`
    : `<div>1折申购费: <b>${esc(it.fee_1zhe ?? '-')}%</b></div><div>总规模: <b>${esc(it.endnav_yi || '-')}亿</b></div>`;
  const hot = highlight && it.liquidity !== '偏低';
  return `<div class="lof-card ${hot ? 'hot' : ''}">
    <div class="lof-top">
      <div>
        <button type="button" class="lof-code" data-copy="${esc(it.code)}" aria-label="复制代码 ${esc(it.code)}">${esc(it.code)} <span class="copy-hint">复制</span></button>
        <div class="lof-name">${esc(it.name)}</div>
      </div>
      <div class="lof-prem">
        <div class="lof-prem-val ${pCls}">${sign(est)}${est.toFixed(2)}%</div>
        <div class="lof-prem-raw">表观 ${sign(it.raw_premium_pct)}${fix(it.raw_premium_pct, 2)}%</div>
      </div>
    </div>
    <div class="tags">
      <span class="tag ${exCls}">${esc(it.exchange)}</span>
      <span class="tag ${it.is_qdii ? 'qdii' : ''}">${esc(it.settle_days)}</span>
      ${stTag}
      ${streakTag}
      ${it.liquidity === '偏低' ? '<span class="tag warn">流动性偏低</span>' : ''}
    </div>
    <div class="lof-grid">
      <div>现价: <b>¥${fix(it.price, 3)}</b> (${sign(it.chg_pct)}${fix(it.chg_pct, 2)}%)</div>
      <div>校准估值: <b>¥${fix(it.est_nav, 4)}</b></div>
      <div>成交额: <b>${(num(it.turnover) / 10000).toFixed(0)}万</b> (${esc(it.liquidity)})</div>
      <div>走势: <b>${esc(it.prem_trend || '首次记录')}</b></div>
      ${profitRow}
    </div>
    <div class="lof-cal">📐 校准依据：${esc(it.cal_note)}</div>
    ${annHtml}
  </div>`;
}

/* 行情筛选 + 搜索 + 公告 + 可转债 */
function dedupByCode(list) {
  const seen = new Set();
  return list.filter(x => { if (seen.has(x.code)) return false; seen.add(x.code); return true; });
}

function renderMarket() {
  if (!DATA) return;
  const q = (document.getElementById('searchInput').value || '').trim().toLowerCase();
  const universe = DATA.universe || [];
  const top20 = DATA.top20 || [];
  let list;
  let scope;
  if (q) {
    // 有搜索词时：在全市场（universe）里搜，再按当前筛选收窄
    const pool = dedupByCode([...(DATA.actionable || []), ...top20, ...(DATA.watch_paused || []), ...universe]);
    list = pool.filter(x =>
      String(x.code).toLowerCase().includes(q) ||
      String(x.name || '').toLowerCase().includes(q) ||
      String(x.full_name || '').toLowerCase().includes(q));
    if (marketFilter === 'open') list = list.filter(x => x.can_subscribe);
    else if (marketFilter === 'paused') list = list.filter(x => !x.can_subscribe);
    scope = `在 ${pool.length} 只 LOF 中搜到 ${list.length} 只`;
  } else if (marketFilter === 'all') {
    list = top20;
    scope = `溢价最高 TOP ${top20.length}（共扫描 ${num(DATA.total_scanned)} 只）`;
  } else if (marketFilter === 'open') {
    list = dedupByCode([...(DATA.actionable || []), ...top20.filter(x => x.can_subscribe)]);
    scope = `TOP 榜内可申购 ${list.length} 只`;
  } else {
    list = DATA.watch_paused || [];
    scope = `暂停申购高溢价监控池 ${list.length} 只`;
  }
  list = dedupByCode(list);
  if (list.length > 60) { scope += '，仅显示前 60 条'; list = list.slice(0, 60); }
  document.getElementById('marketNote').textContent = scope;
  document.getElementById('marketList').innerHTML = list.length
    ? list.map(it => lofCardHtml(it)).join('')
    : '<div class="empty">没有匹配的 LOF 标的。</div>';
}

function renderAnns() {
  if (!DATA) return;
  let anns = DATA.announcements || [];
  if (annFilter === 'resume') anns = anns.filter(a => String(a.tag || '').includes('恢复'));
  else if (annFilter === 'alert') anns = anns.filter(a => /停牌|溢价|限购|暂停/.test(String(a.tag || '')));
  document.getElementById('annList').innerHTML = anns.length
    ? anns.map(a => {
      const href = safeUrl(a.url);
      const title = `${esc(a.title)} ${href ? '↗' : ''}`;
      const body = href
        ? `<a href="${esc(href)}" target="_blank" rel="noopener noreferrer">${title}</a>`
        : `<div style="font-size:13px;font-weight:600;line-height:1.5;margin-top:4px">${title}</div>`;
      return `<div class="ann-card">
        <div class="ann-meta"><span><b>${esc(a.code)}</b> ${esc(a.name)} · ${esc(a.tag)}</span><span>${esc(a.date)}</span></div>
        ${body}
      </div>`;
    }).join('')
    : '<div class="empty">当前筛选下暂无近 12 日异动公告。</div>';

  const cbs = DATA.cb_calendar || [];
  const live = cbs.filter(c => c.status !== '已结束');
  const ended = cbs.filter(c => c.status === '已结束');
  const cbCard = c => `<div class="ann-card">
    <div class="ann-meta"><span><b>${esc(c.code)}</b> ${esc(c.name)} (${esc(c.rating)} / ${esc(c.scale)})</span><span><b>${esc(c.status)}</b></span></div>
    <div style="font-size:11.5px;color:#94A3B8;margin-top:4px;">申购 ${esc(c.pub_date)} ｜ 上市 ${esc(c.list_date)}</div>
  </div>`;
  const liveHtml = live.length ? live.map(cbCard).join('') : '<div class="empty">近期暂无待申购/待上市的可转债</div>';
  const endedHtml = ended.length
    ? `<details class="cb-ended"><summary>已结束 ${ended.length} 只（点开查看）▾</summary>${ended.map(cbCard).join('')}</details>`
    : '';
  document.getElementById('cbList').innerHTML = liveHtml + endedHtml;
}

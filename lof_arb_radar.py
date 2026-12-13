#!/Library/Frameworks/Python.framework/Versions/3.15/bin/python3
# -*- coding: utf-8 -*-
"""
A股 LOF 溢价套利 + 历史记忆 + 早盘公告巡检 + 双核 AI 独立研判雷达 v3.0（华宝单户智能体版）
- 零新增第三方依赖（纯 Python 3.15 + requests + concurrent.futures）
- 权威公开数据层：
  1. 新浪财经全市场 LOF 实时行情（东方财富自动兜底）
  2. 新浪全球 23 项外盘指数/ETF昨收 + 盘中期货 + 离岸人民币汇率（彻底消除 QDII T-2 滞后假溢价）
  3. 集思录（Jisilu）LOF/QDII 专业字段叠加（场内份额、昨日新增份额拥挤度；可选 .env JISILU_COOKIE）
  4. 东方财富 F10 基金档案 + 官方原发公告流（停牌 / 溢价警示 / 暂停或恢复申购）
  5. 本地每日历史存档（data/lof_history.json）：自动计算「连续高溢价第 N 天」与「近 3 日溢价走势」
- 双核 AI 独立研判大脑：
  - 主脑：Gemini 3.8 Flash（结合用户华宝单户画像 + 强制 4 步批判性风控思考链）
  - 兜底备脑：DeepSeek Reasoner / Chat（当 Gemini 限流或大陆直连受限时自动无缝切换）
- 运行模式：
  - --mode afternoon（默认）：尾盘全市场扫描 + 历史更新 + AI 独立研判 + HTML 日报 + latest.json + 微信推送
  - --mode morning：早盘 08:50 高溢价监控池隔夜公告抢先巡检，一旦捕捉「恢复申购/调整限额」立刻 AI 研判并微信预警
"""

import argparse
import concurrent.futures
import datetime
import html as html_lib
import json
import os
import re
import time
from pathlib import Path

import requests

BASE_DIR = Path(__file__).resolve().parent
ENV_PATH = BASE_DIR / ".env"
DATA_DIR = BASE_DIR / "data"
PWA_DATA_DIR = BASE_DIR / "pwa" / "data"
# PWA 全市场搜索用的精简字段（卡片渲染所需），避免 latest.json 过大
PWA_UNIVERSE_FIELDS = (
    "code", "name", "full_name", "exchange", "is_qdii", "settle_days", "can_subscribe", "limit_desc",
    "price", "chg_pct", "turnover", "liquidity", "est_nav", "est_premium_pct", "raw_premium_pct",
    "cal_note", "invest_amt", "net_profit_mian5", "net_profit_no_mian5", "fee_1zhe", "endnav_yi",
    "streak_days", "prem_trend", "announcements",
)
REPORTS_DIR = BASE_DIR / "reports"
HISTORY_PATH = DATA_DIR / "lof_history.json"
LATEST_JSON_PATH = DATA_DIR / "latest.json"
PUBLIC_REPORT_PATH = Path("/Users/daye/Desktop/gemini/LOF套利与打新日报_最新.html")


def load_env(path: Path) -> dict[str, str]:
    """同时支持本地 .env 与云端 GitHub Actions 环境变量（os.environ 优先兜底）。"""
    env: dict[str, str] = {}
    if path.exists():
        for line in path.read_text(encoding="utf-8").splitlines():
            s = line.strip()
            if not s or s.startswith("#") or "=" not in s:
                continue
            k, v = s.split("=", 1)
            env[k.strip()] = v.strip().strip('"').strip("'")
    for k in (
        "GEMINI_API_KEY", "GEMINI_MODEL", "GEMINI_FINAL_MODEL",
        "DEEPSEEK_API_KEY", "DEEPSEEK_BASE_URL", "DEEPSEEK_MODEL",
        "BOCHA_API_KEY", "JISILU_COOKIE",
        "WXPUSHER_SPT", "WXPUSHER_APP_TOKEN", "WXPUSHER_UID",
        "HUABAO_SELL_RATE_PCT", "HUABAO_SELL_MIN_FEE",
    ):
        if os.environ.get(k):
            env[k] = os.environ[k].strip()
    return env


def push_wxpusher(env: dict[str, str], summary: str, content_md: str) -> tuple[bool, str]:
    """自包含 WxPusher 微信推送（兼容极简 SPT 与标准 APP_TOKEN+UID，云端/本机通用）。"""
    spt = env.get("WXPUSHER_SPT", "").strip()
    app_token = env.get("WXPUSHER_APP_TOKEN", "").strip()
    uid = env.get("WXPUSHER_UID", "").strip()
    try:
        if spt:
            r = requests.post(
                "https://wxpusher.zjiecode.com/api/send/message/simple-push",
                json={"content": content_md, "summary": summary[:100], "contentType": 3, "spt": spt},
                timeout=12,
            )
            d = r.json()
            return (d.get("code") == 1000, str(d.get("msg", "")))
        if app_token and uid:
            r = requests.post(
                "https://wxpusher.zjiecode.com/api/send/message",
                json={"appToken": app_token, "content": content_md, "summary": summary[:100], "contentType": 3, "uids": [uid]},
                timeout=12,
            )
            d = r.json()
            return (d.get("code") == 1000, str(d.get("msg", "")))
        return False, "未配置 WxPusher 凭据"
    except Exception as e:
        return False, str(e)

UA = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
EM_HEADERS = {"User-Agent": UA, "Referer": "https://quote.eastmoney.com/"}
SINA_HEADERS = {"User-Agent": UA, "Referer": "https://finance.sina.com.cn/"}

# 早盘 08:50 重点紧盯的高弹性核心 LOF 观察池（外加昨日历史表中的高溢价标的）
CORE_WATCHLIST = [
    ("501225", "全球芯片LOF"),
    ("161226", "白银基金"),
    ("161128", "标普科技"),
    ("161130", "纳指LOF"),
    ("501046", "财通福鑫定开混合"),
    ("161125", "标普500"),
    ("162411", "华宝油气"),
    ("160723", "嘉实原油"),
    ("501018", "南方原油LOF"),
    ("162719", "广发石油"),
    ("164824", "印度基金"),
    ("161127", "标普生物"),
    ("161116", "易方达黄金主题"),
    ("501312", "海外科技LOF"),
    ("164906", "中国互联"),
]


# 2026 年 A 股休市日区间（与 pwa/app.core.js 保持一致，来源：上交所休市安排）
HOLIDAY_RANGES_2026 = (
    ("2026-01-01", "2026-01-03"),  # 元旦
    ("2026-02-15", "2026-02-23"),  # 春节
    ("2026-04-04", "2026-04-06"),  # 清明
    ("2026-05-01", "2026-05-05"),  # 劳动节
    ("2026-06-19", "2026-06-21"),  # 端午
    ("2026-09-25", "2026-09-27"),  # 中秋
    ("2026-10-01", "2026-10-07"),  # 国庆
)


def is_a_share_trading_day(d: datetime.date) -> bool:
    if d.weekday() >= 5:
        return False
    ds = d.isoformat()
    return not any(a <= ds <= b for a, b in HOLIDAY_RANGES_2026)


def _safe_float(val, default=None):
    if val is None:
        return default
    try:
        s = str(val).replace("%", "").replace(",", "").strip()
        if not s or s in ("-", "--", "None", "null"):
            return default
        return float(s)
    except Exception:
        return default


def _get_json_with_retry(urls: list[str], params: dict, headers: dict, timeout: int = 12) -> dict:
    last_err = None
    for attempt in range(3):
        url = urls[attempt % len(urls)]
        try:
            r = requests.get(url, params=params, headers=headers, timeout=timeout)
            if r.status_code == 200:
                return r.json()
            last_err = RuntimeError(f"HTTP {r.status_code} from {url}")
        except Exception as e:
            last_err = e
        time.sleep(0.8 + attempt * 0.6)
    raise last_err


# ==============================================================================
# 1. 全球外盘 / 期货 / 汇率实时基准看板
# ==============================================================================
GLOBAL_SYMBOLS = [
    ("gb_ndx", "纳斯达克100(昨收)", "us_close"),
    ("gb_inx", "标普500(昨收)", "us_close"),
    ("gb_xlk", "标普科技XLK(昨收)", "us_close"),
    ("gb_sox", "费城半导体SOX(昨收)", "us_close"),
    ("gb_smh", "半导体ETF(昨收)", "us_close"),
    ("gb_xop", "标普油气XOP(昨收)", "us_close"),
    ("gb_kweb", "中概互联KWEB(昨收)", "us_close"),
    ("gb_xbi", "标普生物XBI(昨收)", "us_close"),
    ("gb_inda", "印度ETF(昨收)", "us_close"),
    ("gb_ewj", "日本ETF(昨收)", "us_close"),
    ("gb_ewg", "德国ETF(昨收)", "us_close"),
    ("gb_bnd", "美国全债BND(昨收)", "us_close"),
    ("hf_NQ", "纳指100期货(盘中)", "fut_hf"),
    ("hf_ES", "标普500期货(盘中)", "fut_hf"),
    ("hf_CL", "WTI原油(盘中)", "fut_hf"),
    ("hf_GC", "COMEX黄金(盘中)", "fut_hf"),
    ("hf_SI", "COMEX白银(盘中)", "fut_hf"),
    ("nf_AG0", "沪银主力(盘中)", "fut_nf"),
    ("nf_AU0", "沪金主力(盘中)", "fut_nf"),
    ("rt_hkHSTECH", "恒生科技(盘中)", "hk"),
    ("rt_hkHSI", "恒生指数(盘中)", "hk"),
    ("sh000300", "沪深300(盘中)", "cn"),
    ("sh000905", "中证500(盘中)", "cn"),
    ("sz399006", "创业板指(盘中)", "cn"),
    ("fx_susdcnh", "离岸人民币USDCNH", "fx"),
]


def fetch_global_benchmarks() -> dict[str, dict]:
    syms = ",".join(k for k, _, _ in GLOBAL_SYMBOLS)
    meta = {k: (label, kind) for k, label, kind in GLOBAL_SYMBOLS}
    out: dict[str, dict] = {}
    try:
        r = requests.get(f"https://hq.sinajs.cn/list={syms}", headers=SINA_HEADERS, timeout=10)
        r.encoding = "gbk"
        for line in r.text.splitlines():
            if "=" not in line or '"' not in line:
                continue
            prefix, rest = line.split("=", 1)
            sym = prefix.replace("var hq_str_", "").strip()
            if sym not in meta:
                continue
            raw = rest.split('"')[1]
            if not raw:
                continue
            parts = raw.split(",")
            label, kind = meta[sym]
            price = None
            chg_pct = None
            dt = ""
            trade_date = ""
            if kind == "us_close" and len(parts) > 3:
                price = _safe_float(parts[1])
                chg_pct = _safe_float(parts[2])
                raw_dt = parts[3].strip()
                dt = raw_dt[:10]
                # 新浪美股时间为北京时间次日凌晨(00:00~11:59)，实际美股交易日需减 1 天
                try:
                    d_obj = datetime.date.fromisoformat(dt)
                    hour = int(raw_dt[11:13]) if len(raw_dt) >= 13 else 6
                    trade_date = (d_obj - datetime.timedelta(days=1)).isoformat() if hour < 12 else dt
                except Exception:
                    trade_date = dt
            elif kind == "fut_hf" and len(parts) > 12:
                price = _safe_float(parts[0])
                prev_settle = _safe_float(parts[7])
                if price and prev_settle and prev_settle > 0:
                    chg_pct = (price - prev_settle) / prev_settle * 100.0
                dt = parts[12]
            elif kind == "fut_nf" and len(parts) > 17:
                price = _safe_float(parts[8]) or _safe_float(parts[6])
                prev_settle = _safe_float(parts[10])
                if price and prev_settle and prev_settle > 0:
                    chg_pct = (price - prev_settle) / prev_settle * 100.0
                dt = parts[17]
            elif kind == "hk" and len(parts) > 17:
                price = _safe_float(parts[6])
                chg_pct = _safe_float(parts[8])
                dt = parts[17].replace("/", "-")
            elif kind == "cn" and len(parts) > 30:
                prev_close = _safe_float(parts[2])
                price = _safe_float(parts[3])
                if price and prev_close and prev_close > 0:
                    chg_pct = (price - prev_close) / prev_close * 100.0
                dt = parts[30]
            elif kind == "fx" and len(parts) > 17:
                price = _safe_float(parts[1])
                prev_close = _safe_float(parts[3])
                if price and prev_close and prev_close > 0:
                    chg_pct = (price - prev_close) / prev_close * 100.0
                else:
                    chg_pct = _safe_float(parts[10], 0.0)
                dt = parts[17]
            if price is not None and chg_pct is not None:
                out[sym] = {
                    "sym": sym,
                    "label": label,
                    "kind": kind,
                    "price": round(price, 4),
                    "chg_pct": round(chg_pct, 3),
                    "date": dt,
                    "trade_date": trade_date or dt,
                }
    except Exception as e:
        print(f"  [WARN] 全球外盘基准拉取波动: {e}")
    return out


# ==============================================================================
# 2. 集思录专业套利数据叠加
# ==============================================================================
def fetch_jisilu_overlay(cookie: str = "") -> tuple[dict[str, dict], bool]:
    headers = {"User-Agent": UA, "Referer": "https://www.jisilu.cn/data/lof/"}
    if cookie:
        headers["Cookie"] = cookie.strip()
    urls = [
        ("lof_stock", "https://www.jisilu.cn/data/lof/stock_lof_list/?rp=50&page=1"),
        ("lof_idx", "https://www.jisilu.cn/data/lof/index_lof_list/?rp=50&page=1"),
        ("qdii_e", "https://www.jisilu.cn/data/qdii/qdii_list/E?rp=50&page=1"),
        ("qdii_a", "https://www.jisilu.cn/data/qdii/qdii_list/A?rp=50&page=1"),
    ]
    overlay: dict[str, dict] = {}
    logged_in = bool(cookie)

    def _pull(item):
        tag, url = item
        try:
            r = requests.get(url, headers=headers, timeout=10)
            if r.status_code != 200:
                return tag, [], True
            d = r.json()
            rows = d.get("rows") or []
            is_guest = bool(d.get("warn") and "游客" in str(d.get("warn")))
            return tag, rows, is_guest
        except Exception:
            return tag, [], True

    with concurrent.futures.ThreadPoolExecutor(max_workers=4) as ex:
        for tag, rows, is_guest in ex.map(_pull, urls):
            if is_guest:
                logged_in = False
            for row in rows:
                cell = row.get("cell") or {}
                code = str(cell.get("fund_id") or row.get("id") or "").strip()
                if not code:
                    continue
                est_val = _safe_float(cell.get("estimate_value2")) or _safe_float(cell.get("estimate_value"))
                disc = _safe_float(cell.get("discount_rt2"))
                if disc is None:
                    disc = _safe_float(cell.get("discount_rt"))
                overlay[code] = {
                    "jsl_source": tag,
                    "jsl_est_nav": est_val,
                    "jsl_est_dt": str(cell.get("est_val_dt2") or cell.get("est_val_dt") or ""),
                    "jsl_discount_rt": disc,
                    "jsl_shares": _safe_float(cell.get("amount")),
                    "jsl_shares_incr": _safe_float(cell.get("amount_incr")),
                    "jsl_shares_incr_rt": _safe_float(cell.get("amount_increase_rt")),
                    "jsl_apply_status": str(cell.get("apply_status") or "").strip(),
                    "jsl_apply_fee": str(cell.get("apply_fee") or "").strip(),
                    "jsl_min_amt": str(cell.get("min_amt") or "").strip(),
                    "jsl_index_nm": str(cell.get("index_nm") or "").strip(),
                }
    return overlay, logged_in


# ==============================================================================
# 3. 全市场活跃 LOF 列表
# ==============================================================================
def fetch_all_active_lofs(min_turnover: float = 50_000.0) -> list[dict]:
    lofs = []
    seen = set()

    try:
        for page in range(1, 6):
            r = requests.get(
                "https://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/Market_Center.getHQNodeData",
                params={"page": page, "num": 100, "sort": "amount", "asc": 0, "node": "lof_hq_fund"},
                headers=SINA_HEADERS,
                timeout=10,
            )
            r.raise_for_status()
            arr = r.json() or []
            if not arr:
                break
            reached_floor = False
            for d in arr:
                code = str(d.get("code", "")).strip()
                if not code or code in seen:
                    continue
                price = _safe_float(d.get("trade"), 0.0)
                turnover = _safe_float(d.get("amount"), 0.0)
                chg_pct = _safe_float(d.get("changepercent"), 0.0)
                if price <= 0:
                    continue
                if turnover < min_turnover:
                    reached_floor = True
                    continue
                seen.add(code)
                lofs.append(
                    {
                        "code": code,
                        "name": str(d.get("name", "")).strip(),
                        "exchange": "深市" if code.startswith(("16", "15")) else "沪市",
                        "price": price,
                        "chg_pct": chg_pct,
                        "turnover": turnover,
                    }
                )
            if reached_floor or len(arr) < 100:
                break
        if lofs:
            return lofs
    except Exception as e:
        print(f"  [WARN] 新浪 LOF 主通道波动 ({e})，切换东方财富备用通道...")

    urls = [
        "https://push2.eastmoney.com/api/qt/clist/get",
        "https://82.push2.eastmoney.com/api/qt/clist/get",
    ]
    for page in range(1, 6):
        data = _get_json_with_retry(
            urls,
            params={
                "pn": page,
                "pz": 100,
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "fid": "f6",
                "fs": "b:MK0404",
                "fields": "f12,f14,f2,f3,f6,f18",
            },
            headers=EM_HEADERS,
            timeout=12,
        )
        diffs = (data.get("data") or {}).get("diff") or []
        if not diffs:
            break
        reached_floor = False
        for d in diffs:
            code = str(d.get("f12", ""))
            if not code or code in seen:
                continue
            price = _safe_float(d.get("f2"), 0.0)
            turnover = _safe_float(d.get("f6"), 0.0)
            if price <= 0:
                continue
            if turnover < min_turnover:
                reached_floor = True
                continue
            seen.add(code)
            lofs.append(
                {
                    "code": code,
                    "name": str(d.get("f14", "")),
                    "exchange": "深市" if code.startswith(("16", "15")) else "沪市",
                    "price": price,
                    "chg_pct": _safe_float(d.get("f3"), 0.0),
                    "turnover": turnover,
                }
            )
        if reached_floor or len(diffs) < 100:
            break
    return lofs


# ==============================================================================
# 4. 跨市场净值校准 + 单户精准算账
# ==============================================================================
def calibrate_nav(
    item: dict,
    benchmarks: dict[str, dict],
    jsl: dict | None,
    today_str: str,
) -> tuple[float, float, str, bool]:
    price = item["price"]
    nav = item["nav"]
    nav_date = item["nav_date"]
    name = item["name"] + " " + item.get("full_name", "")
    code = item["code"]
    is_qdii = item["is_qdii"]

    if jsl and jsl.get("jsl_est_nav") and jsl["jsl_est_nav"] > 0:
        est_nav = jsl["jsl_est_nav"]
        est_prem = (price - est_nav) / est_nav * 100.0
        dt_tag = jsl.get("jsl_est_dt") or "实时"
        return est_nav, est_prem, f"集思录实时估值({dt_tag})", True

    try:
        d_today = datetime.date.fromisoformat(today_str)
        d_nav = datetime.date.fromisoformat(nav_date)
        lag_days = (d_today - d_nav).days
    except Exception:
        lag_days = 2 if is_qdii else 1

    fx_chg = benchmarks.get("fx_susdcnh", {}).get("chg_pct", 0.0)
    factor = 1.0
    notes: list[str] = []

    def _us_unpriced(sym: str) -> bool:
        """只有当美股实际交易日严格晚于基金最新净值日时，才叠加美股昨收（避免周一/节后重复计算）。"""
        b = benchmarks.get(sym)
        if not b:
            return False
        td = b.get("trade_date") or ""
        if td and nav_date and len(td) == 10 and len(nav_date) == 10:
            return td > nav_date
        return lag_days >= 2

    def _apply(sym: str, label: str, beta: float = 1.0):
        nonlocal factor
        b = benchmarks.get(sym)
        if b:
            c = b["chg_pct"] * beta
            factor *= 1.0 + c / 100.0
            notes.append(f"{label}{c:+.2f}%")

    if code == "161226" or "白银" in name:
        _apply("nf_AG0", "沪银主力", 0.95)
    elif code == "161116" or ("黄金" in name and "股" not in name):
        _apply("nf_AU0", "沪金主力", 0.95)
    elif code == "501225" or "全球芯片" in name or ("芯片" in name and is_qdii) or ("半导体" in name and is_qdii):
        if _us_unpriced("gb_sox"):
            _apply("gb_sox", "昨费半SOX", 0.90)
        _apply("hf_NQ", "盘中纳指期", 0.60)
        if abs(fx_chg) >= 0.15:
            _apply("fx_susdcnh", "汇率", 1.0)
    elif code == "501312" or "海外科技" in name or "全球科技" in name:
        if _us_unpriced("gb_xlk"):
            _apply("gb_xlk", "昨XLK", 0.50)
        if _us_unpriced("gb_ndx"):
            _apply("gb_ndx", "昨纳指100", 0.45)
        _apply("hf_NQ", "盘中纳指期", 0.85)
        if abs(fx_chg) >= 0.15:
            _apply("fx_susdcnh", "汇率", 1.0)
    elif code == "161128" or "标普科技" in name or "信息科技" in name:
        if _us_unpriced("gb_xlk"):
            _apply("gb_xlk", "昨XLK", 0.95)
        _apply("hf_NQ", "盘中纳指期", 0.90)
        if abs(fx_chg) >= 0.15:
            _apply("fx_susdcnh", "汇率", 1.0)
    elif code in ("161130", "160213") or "纳指" in name or "纳斯达克" in name:
        if _us_unpriced("gb_ndx"):
            _apply("gb_ndx", "昨纳指100", 0.95)
        _apply("hf_NQ", "盘中纳指期", 0.95)
        if abs(fx_chg) >= 0.15:
            _apply("fx_susdcnh", "汇率", 1.0)
    elif code in ("161125", "501305") or "标普500" in name:
        if _us_unpriced("gb_inx"):
            _apply("gb_inx", "昨标普500", 0.95)
        _apply("hf_ES", "盘中标普期", 0.95)
        if abs(fx_chg) >= 0.15:
            _apply("fx_susdcnh", "汇率", 1.0)
    elif code in ("162411", "162719") or "油气" in name or "石油" in name:
        if _us_unpriced("gb_xop"):
            _apply("gb_xop", "昨XOP", 0.92)
        _apply("hf_CL", "盘中原油", 0.50)
    elif code in ("160723", "501018", "161129", "160416") or "原油" in name:
        _apply("hf_CL", "WTI原油", 0.92)
    elif code == "161127" or "标普生物" in name:
        if _us_unpriced("gb_xbi"):
            _apply("gb_xbi", "昨XBI", 0.95)
    elif code == "164906" or "中国互联" in name or "中概" in name:
        if _us_unpriced("gb_kweb"):
            _apply("gb_kweb", "昨KWEB", 0.60)
        _apply("rt_hkHSTECH", "盘中恒科", 0.60)
    elif code == "164824" or "印度" in name:
        if _us_unpriced("gb_inda"):
            _apply("gb_inda", "昨印度ETF", 0.90)
    elif "日本" in name or "日经" in name:
        if _us_unpriced("gb_ewj"):
            _apply("gb_ewj", "昨日本ETF", 0.90)
    elif "德国" in name:
        if _us_unpriced("gb_ewg"):
            _apply("gb_ewg", "昨德国ETF", 0.90)
    elif "恒生科技" in name:
        _apply("rt_hkHSTECH", "恒科", 0.92)
    elif "恒生" in name or "港股" in name or "香港" in name:
        _apply("rt_hkHSI", "恒指", 0.90)
    elif "美元债" in name or "全球收益债" in name or "海外债" in name:
        if _us_unpriced("gb_bnd"):
            _apply("gb_bnd", "昨美债BND", 0.70)
        _apply("fx_susdcnh", "汇率", 0.90)
    elif "沪深300" in name:
        _apply("sh000300", "沪深300", 0.95)
    elif "中证500" in name or "500ETF联接" in name:
        _apply("sh000905", "中证500", 0.95)
    elif "创业板" in name:
        _apply("sz399006", "创业板指", 0.95)

    if notes:
        est_nav = nav * factor
        est_prem = (price - est_nav) / est_nav * 100.0
        return est_nav, est_prem, " × ".join(notes), True

    raw_prem = (price - nav) / nav * 100.0
    return nav, raw_prem, f"历史净值({nav_date})，需人工核估值", False


def fetch_fund_detail(
    lof: dict,
    benchmarks: dict[str, dict],
    jsl_map: dict[str, dict],
    today_str: str,
    sell_rate_pct: float,
    sell_min_fee: float,
    capital_cap: float,
) -> dict | None:
    code = lof["code"]
    try:
        r = requests.get(
            "https://fundmobapi.eastmoney.com/FundMNewApi/FundMNNBasicInformation",
            params={
                "FCODE": code,
                "deviceid": "123",
                "plat": "Android",
                "product": "EFund",
                "version": "6.5.5",
            },
            headers=EM_HEADERS,
            timeout=8,
        )
        if r.status_code != 200:
            return None
        info = r.json().get("Datas") or {}
        nav = _safe_float(info.get("DWJZ"))
        if not nav or nav <= 0:
            return None

        full_name = str(info.get("SHORTNAME") or lof["name"]).strip()
        nav_date = str(info.get("FSRQ") or "").strip()
        fund_type = str(info.get("FTYPE") or "").strip()
        sgzt = str(info.get("SGZT") or "未知").strip()
        maxsg_raw = str(info.get("MAXSG") or "").strip()
        minsg = _safe_float(info.get("MINSG"), 10.0)
        endnav = _safe_float(info.get("ENDNAV"), 0.0)

        jsl = jsl_map.get(code)
        jsl_status = (jsl or {}).get("jsl_apply_status", "")

        is_qdii = (
            "QDII" in fund_type.upper()
            or "海外" in fund_type
            or "QDII" in full_name.upper()
            or any(
                k in (lof["name"] + full_name)
                for k in ("纳指", "标普", "原油", "油气", "石油", "德国", "日经", "日本", "印度", "海外", "美国", "全球", "美元债", "恒生", "港股", "中国互联")
            )
        )
        settle_days = "T+3(QDII)" if is_qdii else "T+2"

        fee_1zhe = _safe_float(info.get("RATE"), 0.15)
        fee_orig = _safe_float(info.get("SOURCERATE"), 1.50)

        can_subscribe = (
            ("暂停" not in sgzt)
            and ("封闭" not in sgzt)
            and ("场内交易" != sgzt)
            and ("暂停" not in jsl_status)
        )

        limit_amt = None
        limit_desc = "不限额"
        if not can_subscribe:
            limit_desc = jsl_status if ("暂停" in jsl_status) else sgzt
        else:
            mv = _safe_float(maxsg_raw)
            if mv is not None and mv > 0:
                if mv >= 100_000_000:
                    limit_desc = "不限额"
                elif mv >= 10000:
                    limit_amt = mv
                    limit_desc = f"限 {mv/10000:g}万/日"
                else:
                    limit_amt = mv
                    limit_desc = f"限 ¥{mv:g}/日"
            elif jsl_status and ("限" in jsl_status):
                limit_desc = jsl_status

        item = dict(lof)
        item.update(
            {
                "full_name": full_name,
                "nav": nav,
                "nav_date": nav_date,
                "fund_type": fund_type,
                "is_qdii": is_qdii,
                "settle_days": settle_days,
                "sgzt": sgzt,
                "jsl_status": jsl_status,
                "limit_amt": limit_amt,
                "limit_desc": limit_desc,
                "minsg_otc": minsg,
                "endnav_yi": round(endnav / 1e8, 2) if endnav else 0.0,
                "can_subscribe": can_subscribe,
                "fee_1zhe": fee_1zhe,
                "fee_orig": fee_orig,
                "raw_premium_pct": round((lof["price"] - nav) / nav * 100.0, 2),
                "jsl_shares": (jsl or {}).get("jsl_shares"),
                "jsl_shares_incr": (jsl or {}).get("jsl_shares_incr"),
                "jsl_shares_incr_rt": (jsl or {}).get("jsl_shares_incr_rt"),
            }
        )

        est_nav, est_prem, cal_note, is_calibrated = calibrate_nav(item, benchmarks, jsl, today_str)
        item["est_nav"] = round(est_nav, 4)
        item["est_premium_pct"] = round(est_prem, 2)
        item["cal_note"] = cal_note
        item["is_calibrated"] = is_calibrated

        invest_amt = capital_cap if limit_amt is None else min(limit_amt, capital_cap)
        if invest_amt <= 0:
            invest_amt = 100.0

        sub_fee_amt = invest_amt * (fee_1zhe / 100.0)
        gross_profit = invest_amt * (est_prem / 100.0)
        sell_fee_mian5 = max(invest_amt * (1.0 + est_prem / 100.0) * (sell_rate_pct / 100.0), sell_min_fee)
        sell_fee_no_mian5 = max(invest_amt * (1.0 + est_prem / 100.0) * (sell_rate_pct / 100.0), 5.0)

        net_profit_mian5 = gross_profit - sub_fee_amt - sell_fee_mian5
        net_profit_no_mian5 = gross_profit - sub_fee_amt - sell_fee_no_mian5
        net_pct_mian5 = net_profit_mian5 / invest_amt * 100.0

        if lof["turnover"] >= 5_000_000:
            liq = "充裕"
        elif lof["turnover"] >= 1_000_000:
            liq = "正常"
        else:
            liq = "偏低"

        item.update(
            {
                "invest_amt": invest_amt,
                "net_profit_mian5": round(net_profit_mian5, 2),
                "net_profit_no_mian5": round(net_profit_no_mian5, 2),
                "net_pct_mian5": round(net_pct_mian5, 2),
                "liquidity": liq,
                "announcements": [],
                "streak_days": 1 if est_prem >= 3.0 else 0,
                "prem_trend": "",
                "status_changed": "",
            }
        )
        return item
    except Exception:
        return None


# ==============================================================================
# 5. 历史记忆引擎（连续高溢价天数、近 3 日走势、申购状态突变检测）
# ==============================================================================
def load_history() -> dict:
    if HISTORY_PATH.exists():
        try:
            return json.loads(HISTORY_PATH.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"days": {}}


def apply_and_save_history(enriched: list[dict], today_str: str) -> dict:
    """将今日数据与过去 30 天历史比对，计算连续高溢价天数、走势与状态突变，并持久化。"""
    DATA_DIR.mkdir(parents=True, exist_ok=True)
    hist = load_history()
    days_map: dict[str, dict] = hist.get("days") or {}

    # 仅取严格早于今天的已存档日期（按日期升序）
    prev_dates = sorted(d for d in days_map.keys() if d < today_str)

    for it in enriched:
        code = it["code"]
        cur_prem = it["est_premium_pct"]
        cur_open = it["can_subscribe"]

        # 统计连续高溢价天数（阈值 >= 3.0%）
        streak = 1 if cur_prem >= 3.0 else 0
        if streak:
            for d in reversed(prev_dates):
                rec = (days_map.get(d) or {}).get(code)
                if rec and rec.get("est_prem", -999) >= 3.0:
                    streak += 1
                else:
                    break

        # 提取近 2 个历史交易日 + 今日的溢价走势
        recent_vals = []
        for d in prev_dates[-2:]:
            rec = (days_map.get(d) or {}).get(code)
            if rec is not None and rec.get("est_prem") is not None:
                recent_vals.append(f"{rec['est_prem']:+.1f}%")
        recent_vals.append(f"{cur_prem:+.1f}%")
        trend_str = " → ".join(recent_vals) if len(recent_vals) > 1 else "首次记录"

        # 检测昨日暂停 → 今日恢复申购（头口神肉信号！）
        status_changed = ""
        if prev_dates:
            y_rec = (days_map.get(prev_dates[-1]) or {}).get(code)
            if y_rec:
                if (not y_rec.get("can_sub")) and cur_open:
                    status_changed = "🔥 昨日暂停→今日恢复"
                elif y_rec.get("can_sub") and (not cur_open):
                    status_changed = "⚠️ 昨日开放→今日暂停"

        it["streak_days"] = streak
        it["prem_trend"] = trend_str
        it["status_changed"] = status_changed

    # 仅保存重点高溢价/活跃前 45 只快照，控制历史文件轻量（<100KB）
    today_snapshot = {}
    for it in enriched[:45]:
        today_snapshot[it["code"]] = {
            "name": it["name"],
            "est_prem": it["est_premium_pct"],
            "raw_prem": it["raw_premium_pct"],
            "can_sub": it["can_subscribe"],
            "limit": it["limit_desc"],
            "turnover_w": round(it["turnover"] / 10000.0, 1),
        }
    days_map[today_str] = today_snapshot

    # 仅保留最近 30 个交易日
    keep_dates = sorted(days_map.keys())[-30:]
    hist["days"] = {d: days_map[d] for d in keep_dates}
    hist["updated_at"] = datetime.datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    HISTORY_PATH.write_text(json.dumps(hist, ensure_ascii=False, indent=2), encoding="utf-8")
    return hist


# ==============================================================================
# 6. 交易所 / 基金公司官方公告雷达
# ==============================================================================
def fetch_fund_announcements(code: str, days: int = 12) -> list[dict]:
    try:
        r = requests.get(
            "https://api.fund.eastmoney.com/f10/JJGG",
            params={"fundcode": code, "pageIndex": 1, "pageSize": 6, "type": 0},
            headers={"User-Agent": UA, "Referer": "https://fundf10.eastmoney.com/"},
            timeout=8,
        )
        if r.status_code != 200:
            return []
        rows = r.json().get("Data") or []
        cutoff = (datetime.date.today() - datetime.timedelta(days=days)).isoformat()
        out = []
        for row in rows:
            pub = str(row.get("PUBLISHDATEDesc") or str(row.get("PUBLISHDATE") or "")[:10])
            if pub and pub < cutoff:
                continue
            title = str(row.get("TITLE") or "").strip()
            ann_id = str(row.get("ID") or "").strip()
            tag = ""
            priority = 0
            if "恢复" in title and ("申购" in title or "大额" in title):
                tag = "🟢 恢复申购公告"
                priority = 3
            elif any(k in title for k in ("停牌", "停复牌", "溢价风险", "交易价格波动")):
                tag = "🚨 溢价/停牌提示"
                priority = 2
            elif any(k in title for k in ("暂停申购", "暂停大额", "限制大额", "调整大额")):
                tag = "⏸ 限购/暂停公告"
                priority = 1
            if tag:
                out.append(
                    {
                        "code": code,
                        "date": pub,
                        "title": title,
                        "tag": tag,
                        "priority": priority,
                        "url": f"https://fundf10.eastmoney.com/gonggao_{code}_{ann_id}.html" if ann_id else "",
                    }
                )
        return out[:3]
    except Exception:
        return []


# ==============================================================================
# 7. 博查财经新闻快搜 + 双阶段终审 AI 引擎（DeepSeek 初审 -> Gemini 旗舰终审）
# ==============================================================================
def fetch_market_news_context(env: dict, benchmarks: dict[str, dict], actionable: list[dict]) -> list[dict]:
    """使用博查 API（国内直连）快搜当日导致外盘/商品/LOF 异动的核心财经新闻，最多 4 条。"""
    api_key = env.get("BOCHA_API_KEY", "").strip()
    if not api_key:
        return []
    topics = []
    if abs((benchmarks.get("gb_ndx") or {}).get("chg_pct", 0)) >= 1.5:
        topics.append("美股纳斯达克大跌原因" if benchmarks["gb_ndx"]["chg_pct"] < 0 else "美股纳斯达克大涨原因")
    if abs((benchmarks.get("nf_AG0") or {}).get("chg_pct", 0)) >= 2.5:
        topics.append("白银暴跌原因" if benchmarks["nf_AG0"]["chg_pct"] < 0 else "白银大涨原因")
    if abs((benchmarks.get("hf_CL") or {}).get("chg_pct", 0)) >= 2.5:
        topics.append("国际原油大跌原因" if benchmarks["hf_CL"]["chg_pct"] < 0 else "国际原油大涨原因")
    if actionable:
        topics.append(f"{actionable[0]['name']} LOF 溢价")
    if not topics:
        topics.append("A股 QDII LOF 溢价 停牌")
    query = " ".join(topics[:2])
    try:
        r = requests.post(
            "https://api.bochaai.com/v1/web-search",
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json={"query": query, "freshness": "oneDay", "summary": True, "count": 4},
            timeout=10,
        )
        if r.status_code != 200:
            return []
        pages = (r.json().get("data") or {}).get("webPages", {}).get("value", []) or []
        out = []
        for p in pages[:4]:
            title = str(p.get("name") or "").strip()
            snippet = str(p.get("summary") or p.get("snippet") or "").strip()
            if title:
                out.append({"title": title, "snippet": snippet[:160], "url": str(p.get("url") or "")})
        return out
    except Exception as e:
        print(f"  [WARN] 博查新闻检索跳过: {type(e).__name__}")
        return []


ACCOUNT_CONSTRAINTS = """【用户真实账户画像与硬常识约束】
- 券商：华宝证券（深圳福华一路营业部），单户模式（无一拖六），实盘总资金 ¥1,500；
- 资金分配：¥500 专用于 LOF 单户套利雷达，¥1,000 偏向稳健长线/低波动（习惯支付宝买黄金、纯债放长线，不盯盘、厌恶折腾）；
- 铁律常识（严禁说错门槛）：
  • 场内纯债 ETF（如短融ETF/国开债ETF）1 手约 ¥10,000，¥1,000 买不了；¥1,000 买稳健长线只能买「场外纯债/短债基金（¥10起）」或「1天期国债逆回购（¥1,000起）」或「1手场内黄金ETF（约¥750）」或「1元档场内红利低波/宽基ETF（1手约¥100~¥150）」；
  • LOF 场内申购的起购金额因基金/券商而异；摘要里没有给出明确起购金额的，只能写「需到券商 App 核实起购金额」，严禁凭印象断言「通常 ¥1,000 起」或「¥500 买不了」；若基金限额低于 ¥500，则单笔上限以限额为准；
  • 华宝「场内 LOF 申购 1 折 + 场内基金卖出免 5」如未生效，小额买卖会被扣最低 ¥5 佣金反噬。"""

DRAFT_SYSTEM_PROMPT = f"""你是第 1 棒【初审研究员】，负责把最新行情、新闻与官方公告整理成简洁的初步研判草稿，提交给终审风控总监复核。
{ACCOUNT_CONSTRAINTS}

【初审输出要求（220~300 字，纯简体中文，不编造数字）】
1. 盘面核心异动归因（结合外盘与新闻）；
2. 候选标的一览与初步结论（值得关注 / 观望 / 空仓）；
3. 初步操作建议与待终审核查的疑点。"""

FINAL_REVIEW_SYSTEM_PROMPT = f"""你是第 2 棒【终审风控总监】（大野r 最信任的最终把关人）。
你会同时拿到「原始实盘硬数据 + 财经新闻 + 第 1 棒初审研究员的草稿」。
你的核心职责是**独立批判性终审**：不要盲从初审！必须核查初审有没有漏掉流动性坑、起购门槛硬伤、未免5佣金反噬、T+3外盘隔夜风险或公告暗雷，并替大野r签发最稳妥、最省心的最终行动方案。
{ACCOUNT_CONSTRAINTS}

【强制终审输出结构（总字数 320~450 字，极简、锐利、纯简体中文）】
1. **终审一句话拍板**：结论必须严格写成【值得下手】、【谨慎观望】、【坚决空仓】三者之一（带方括号，全文只出现这一次方括号结论）+ 最核心理由；
2. **终审复核与盘面真相**：简明点评初审意见（认可或直接纠偏）+ 结合外盘、新闻与官方公告说透今天表象背后的真实逻辑；
3. **针对 ¥500 套利池（总资金 ¥1,500）的挑刺与防坑**：至少指出 2 个最致命的实操坑；
4. **最终行动清单**：给 1~2 条最省心、可立即照做的具体建议（兼顾 ¥500 套利池与 ¥1,000 稳健池）。"""


def _call_deepseek(env: dict, sys_prompt: str, user_text: str, models: tuple[str, ...] = ("deepseek-chat", "deepseek-reasoner")) -> dict:
    ds_key = env.get("DEEPSEEK_API_KEY", "").strip()
    ds_base = env.get("DEEPSEEK_BASE_URL", "https://api.deepseek.com").rstrip("/")
    if not ds_key:
        return {"ok": False, "provider": "DeepSeek", "model": "-", "status": "NO_KEY", "err": "未配置 Key"}
    last_err = ""
    last_status = ""
    for ds_model in models:
        t0 = time.time()
        try:
            r = requests.post(
                f"{ds_base}/chat/completions",
                headers={"Authorization": f"Bearer {ds_key}", "Content-Type": "application/json"},
                json={
                    "model": ds_model,
                    "messages": [
                        {"role": "system", "content": sys_prompt},
                        {"role": "user", "content": user_text},
                    ],
                    "temperature": 0.3,
                },
                timeout=50,
            )
            dt = round(time.time() - t0, 2)
            if r.status_code == 200:
                data = r.json()
                text = (data["choices"][0]["message"].get("content") or "").strip()
                usage = data.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or 0)
                ct = int(usage.get("completion_tokens") or 0)
                # DeepSeek 公开标准参考价估算（约 ¥2/百万输入, ¥8/百万输出）
                est_cny = round(pt / 1e6 * 2.0 + ct / 1e6 * 8.0, 5)
                return {
                    "ok": True,
                    "provider": "DeepSeek",
                    "model": ds_model,
                    "sec": dt,
                    "prompt_tokens": pt,
                    "completion_tokens": ct,
                    "thought_tokens": 0,
                    "total_tokens": int(usage.get("total_tokens") or (pt + ct)),
                    "est_cny": est_cny,
                    "text": text,
                }
            last_status = f"HTTP {r.status_code}"
            last_err = "余额不足(402，待充值)" if r.status_code == 402 else r.text[:120]
            if r.status_code == 402:
                break
        except Exception as e:
            last_status = "ERR"
            last_err = type(e).__name__
    return {"ok": False, "provider": "DeepSeek", "model": models[0], "status": last_status, "err": last_err}


def _call_gemini(env: dict, sys_prompt: str, user_text: str, candidates: list[str]) -> dict:
    gemini_key = env.get("GEMINI_API_KEY", "").strip()
    if not gemini_key:
        return {"ok": False, "provider": "Gemini", "model": "-", "status": "NO_KEY", "err": "未配置 Key"}
    last_err = ""
    for cand_model in dict.fromkeys(candidates):
        if not cand_model:
            continue
        m = cand_model if cand_model.startswith("models/") else f"models/{cand_model}"
        t0 = time.time()
        try:
            r = requests.post(
                f"https://generativelanguage.googleapis.com/v1beta/{m}:generateContent",
                headers={"x-goog-api-key": gemini_key, "Content-Type": "application/json"},
                json={
                    "systemInstruction": {"parts": [{"text": sys_prompt}]},
                    "contents": [{"role": "user", "parts": [{"text": user_text}]}],
                    "generationConfig": {"temperature": 0.35},
                },
                timeout=60,
            )
            dt = round(time.time() - t0, 2)
            if r.status_code == 200:
                data = r.json()
                parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                text = "".join(p.get("text", "") for p in parts if not p.get("thought")).strip()
                if text:
                    usage = data.get("usageMetadata") or {}
                    pt = int(usage.get("promptTokenCount") or 0)
                    ct = int(usage.get("candidatesTokenCount") or 0)
                    tt = int(usage.get("thoughtsTokenCount") or 0)
                    return {
                        "ok": True,
                        "provider": "Gemini",
                        "model": m.replace("models/", ""),
                        "sec": dt,
                        "prompt_tokens": pt,
                        "completion_tokens": ct,
                        "thought_tokens": tt,
                        "total_tokens": int(usage.get("totalTokenCount") or (pt + ct + tt)),
                        "est_cny": 0.0,
                        "text": text,
                    }
            last_err = f"HTTP {r.status_code}"
        except Exception as e:
            last_err = type(e).__name__
    return {"ok": False, "provider": "Gemini", "model": "-", "status": "ERR", "err": last_err}


def parse_verdict(text: str) -> str:
    """从终审文本里提取结论（值得下手 / 谨慎观望 / 坚决空仓），供 PWA 徽章直接使用。"""
    m = re.search(r"【\s*(值得下手|谨慎观望|坚决空仓)\s*】", text or "")
    if m:
        return m.group(1)
    first = (text or "").strip().split("\n")[0]
    for key in ("坚决空仓", "谨慎观望", "值得下手"):  # 保守优先：多个词同时出现时取更谨慎的
        if key in first:
            return key
    return ""


def run_two_stage_ai_review(env: dict, market_brief: str, mode: str = "afternoon") -> dict:
    """
    双阶段审核流水线：
    - 第 1 棒【初审研究员】：优先 DeepSeek（充值后自动启用）；未充值/402 时由 Gemini-3.5-Flash 顶班初审；
    - 第 2 棒【终审风控总监】：Gemini 旗舰思考模型（优先 gemini-4-neon -> gemini-3.8-flash -> gemini-3.5-flash），
      同时审阅「原始硬数据 + 第 1 棒初审草稿」并签发最终拍板方案。
    """
    draft_sys = DRAFT_SYSTEM_PROMPT
    final_sys = FINAL_REVIEW_SYSTEM_PROMPT
    if mode == "morning":
        extra = "\n\n【当前为早盘 08:50 恢复申购公告巡检】聚焦隔夜恢复申购/限额调整公告，判断今天 14:40 是否值得盯防，240 字内说透！"
        draft_sys += extra
        final_sys += extra

    # 第 1 棒：DeepSeek 初审（失败自动由 gemini-3.5-flash 顶班）
    ds_try = _call_deepseek(env, draft_sys, market_brief, models=("deepseek-chat", "deepseek-reasoner"))
    fallback_note = ""
    if ds_try.get("ok"):
        draft = ds_try
    else:
        fallback_note = f"DeepSeek 暂不可用（{ds_try.get('err', '未充值')}），已自动由 Gemini Flash 顶班初审"
        print(f"  [INFO] 第1棒初审：{fallback_note}")
        draft = _call_gemini(env, draft_sys, market_brief, ["models/gemini-3.5-flash", "models/gemini-3.5-flash-lite"])
        draft["fallback_note"] = fallback_note

    # 第 2 棒：Gemini 旗舰终审（审查原始数据 + 初审草稿）
    final_override = env.get("GEMINI_FINAL_MODEL", "").strip()
    final_candidates = [final_override, "models/gemini-4-neon", "models/gemini-3.8-flash", "models/gemini-3.5-flash"]
    final_input = market_brief
    if draft.get("ok"):
        final_input += (
            f"\n\n==============================\n"
            f"【第 1 棒初审研究员（{draft['provider']}/{draft['model']}）提交的草稿】\n"
            f"{draft['text']}\n"
            f"==============================\n"
            f"请你以【终审风控总监】身份严格复核上述原始数据与初审草稿，指出初审遗漏或直接确认，并签发最终行动方案。"
        )
    final = _call_gemini(env, final_sys, final_input, final_candidates)
    if not final.get("ok") and ds_try.get("ok"):
        # 若回国直连 Gemini 失败且 DeepSeek 可用，由 DeepSeek 兜底终审
        final = _call_deepseek(env, final_sys, final_input, models=("deepseek-reasoner", "deepseek-chat"))

    # 汇总精确 Token 账单（含：若由 DeepSeek 跑第 1 棒的精确费用测算）
    d_pt = draft.get("prompt_tokens", 0)
    d_ct = draft.get("completion_tokens", 0)
    f_pt = final.get("prompt_tokens", 0)
    f_ct = final.get("completion_tokens", 0)
    f_tt = final.get("thought_tokens", 0)
    est_ds_single_cny = round(d_pt / 1e6 * 2.0 + d_ct / 1e6 * 8.0, 5)
    est_ds_monthly_cny = round(est_ds_single_cny * 44, 3)  # 每月约 22 交易日 × 2 次

    if final.get("ok"):
        return {
            "ok": True,
            "mode": "two_stage",
            "provider": f"{final['provider']} 终审",
            "model": final["model"],
            "sec": round(draft.get("sec", 0) + final.get("sec", 0), 2),
            "tokens": draft.get("total_tokens", 0) + final.get("total_tokens", 0),
            "text": final["text"],
            "verdict": parse_verdict(final["text"]),
            "draft": draft,
            "final": final,
            "token_bill": {
                "draft_model": f"{draft.get('provider')}/{draft.get('model')}",
                "draft_in": d_pt,
                "draft_out": d_ct,
                "draft_total": draft.get("total_tokens", 0),
                "final_model": f"{final.get('provider')}/{final.get('model')}",
                "final_in": f_pt,
                "final_out": f_ct,
                "final_thought": f_tt,
                "final_total": final.get("total_tokens", 0),
                "ds_status": "正常" if ds_try.get("ok") else ds_try.get("err", "未充值"),
                "est_ds_per_run_cny": est_ds_single_cny,
                "est_ds_per_month_cny": est_ds_monthly_cny,
            },
        }
    return {"ok": False, "provider": "None", "model": "-", "sec": 0, "tokens": 0, "text": "", "draft": draft, "final": final}


def build_ai_market_brief(
    run_time: str,
    benchmarks: dict[str, dict],
    actionable: list[dict],
    enriched: list[dict],
    all_anns: list[dict],
    repos: list[dict],
    news_items: list[dict],
    min_premium: float,
    capital_cap: float,
) -> str:
    lines = [f"【{run_time} A股 LOF 实盘扫描摘要（有效 {len(enriched)} 只，单户本金池 ¥{capital_cap:g}，门槛 ≥{min_premium:.1f}%）】"]
    b_parts = []
    for k in ("gb_ndx", "gb_inx", "hf_NQ", "hf_CL", "nf_AG0", "nf_AU0", "rt_hkHSTECH", "sh000300", "fx_susdcnh"):
        if k in benchmarks:
            b = benchmarks[k]
            b_parts.append(f"{b['label']} {b['chg_pct']:+.2f}%")
    lines.append("一、全球外盘/期货/汇率：" + " | ".join(b_parts))
    if repos:
        lines.append("二、国债逆回购1天期：" + " | ".join(f"{r['name']} {r['rate']}" for r in repos))

    lines.append(f"三、可申购且校准净溢价≥{min_premium:.1f}% 候选数：{len(actionable)} 只")
    for it in actionable[:6]:
        lines.append(
            f"  [候选] {it['code']} {it['name']}({it['exchange']}/{it['settle_days']}) | "
            f"校准溢价 {it['est_premium_pct']:+.2f}% (表观 {it['raw_premium_pct']:+.2f}%, {it['cal_note']}) | "
            f"{it['limit_desc']} | 投¥{it['invest_amt']:g} 免5净赚¥{it['net_profit_mian5']:+.1f} / 不免5 ¥{it['net_profit_no_mian5']:+.1f} | "
            f"成交{it['turnover']/10000:.0f}万 | 连续高溢价第{it['streak_days']}天 ({it['prem_trend']}) {it['status_changed']}"
        )

    lines.append("四、全市场校准溢价 TOP 10 概览：")
    for it in enriched[:10]:
        st = f"可申购:{it['limit_desc']}" if it["can_subscribe"] else f"暂停:{it['limit_desc']}"
        ann_str = f" | 公告:{it['announcements'][0]['tag']}({it['announcements'][0]['date']})" if it["announcements"] else ""
        lines.append(
            f"  - {it['code']} {it['name']} [{st}] | 校准{it['est_premium_pct']:+.2f}% (表观{it['raw_premium_pct']:+.2f}%) "
            f"| 成交{it['turnover']/10000:.0f}万 | 连续{it['streak_days']}天 ({it['prem_trend']}) {it['status_changed']}{ann_str}"
        )

    if all_anns:
        lines.append("五、近 12 日重点官方异动公告（前 6 条）：")
        for a in all_anns[:6]:
            lines.append(f"  - {a['date']} {a['code']} {a['name']} | {a['tag']}：{a['title']}")
    if news_items:
        lines.append("六、当日财经异动新闻（博查快搜）：")
        for n in news_items[:4]:
            lines.append(f"  - {n['title']}：{n['snippet']}")
    return "\n".join(lines)


def _md_to_simple_html(md_text: str) -> str:
    """将 AI 输出的轻量 Markdown（加粗/换行/列表）转为安全 HTML。"""
    esc = html_lib.escape(md_text)
    esc = re.sub(r"\*\*(.+?)\*\*", r"<strong>\1</strong>", esc)
    html_lines = []
    for line in esc.splitlines():
        s = line.strip()
        if not s:
            html_lines.append("<div style='height:6px'></div>")
        elif s.startswith(("- ", "• ")):
            html_lines.append(f"<div class='ai-li'>• {s[2:]}</div>")
        else:
            html_lines.append(f"<div class='ai-p'>{s}</div>")
    return "\n".join(html_lines)


# ==============================================================================
# 8. 可转债日历 + 国债逆回购利率
# ==============================================================================
def fetch_cb_calendar() -> list[dict]:
    try:
        r = requests.get(
            "https://datacenter-web.eastmoney.com/api/data/v1/get",
            params={
                "sortColumns": "PUBLIC_START_DATE",
                "sortTypes": "-1",
                "pageSize": "10",
                "pageNumber": "1",
                "reportName": "RPT_BOND_CB_LIST",
                "columns": "SECURITY_CODE,SECURITY_NAME_ABBR,PUBLIC_START_DATE,LISTING_DATE,RATING,ACTUAL_ISSUE_SCALE",
            },
            headers=EM_HEADERS,
            timeout=10,
        )
        items = (r.json().get("result") or {}).get("data") or []
        today = datetime.date.today().isoformat()
        out = []
        for it in items:
            pub = str(it.get("PUBLIC_START_DATE") or "")[:10]
            lst = str(it.get("LISTING_DATE") or "")[:10]
            status = "已结束"
            if pub == today:
                status = "🔥 今日可申购"
            elif pub > today:
                status = "⏳ 即将申购"
            elif lst == today:
                status = "🎉 今日上市"
            elif lst and lst > today:
                status = "📅 待上市"
            out.append(
                {
                    "code": it.get("SECURITY_CODE", ""),
                    "name": it.get("SECURITY_NAME_ABBR", ""),
                    "pub_date": pub or "-",
                    "list_date": lst or "待定",
                    "rating": it.get("RATING") or "-",
                    "scale": f"{float(it['ACTUAL_ISSUE_SCALE']):.2f}亿" if it.get("ACTUAL_ISSUE_SCALE") else "-",
                    "status": status,
                }
            )
        return out[:6]
    except Exception:
        return []


def fetch_repo_rates() -> list[dict]:
    res = []
    try:
        r = requests.get("https://qt.gtimg.cn/q=sh204001,sz131810", timeout=6)
        r.encoding = "gbk"
        mapping = {"sh204001": ("204001", "沪市1天期 GC001"), "sz131810": ("131810", "深市1天期 R-001")}
        for line in r.text.splitlines():
            for key, (code, name) in mapping.items():
                if f"v_{key}=" in line and '"' in line:
                    parts = line.split('"')[1].split("~")
                    if len(parts) > 3 and parts[3]:
                        res.append({"code": code, "name": name, "rate": f"{float(parts[3]):.3f}%"})
    except Exception:
        pass
    return res


# ==============================================================================
# 9. 早盘 08:50 恢复申购 / 限额变动官方公告专项巡检模式
# ==============================================================================
def run_morning_announcement_patrol(env: dict, no_push: bool = False):
    now = datetime.datetime.now()
    run_time = now.strftime("%Y-%m-%d %H:%M:%S")
    today_str = now.date().isoformat()
    yesterday_str = (now.date() - datetime.timedelta(days=1)).isoformat()
    print(f"=== 早盘 08:50 LOF 恢复申购与重大公告抢先巡检 ({run_time}) ===")

    # 合并核心监控池 + 历史最近一天所有高溢价(≥3%)标的
    watch_map = dict(CORE_WATCHLIST)
    hist = load_history()
    days_map = hist.get("days") or {}
    if days_map:
        last_day = sorted(days_map.keys())[-1]
        for code, rec in (days_map.get(last_day) or {}).items():
            if rec.get("est_prem", 0) >= 3.0 and code not in watch_map:
                watch_map[code] = rec.get("name", code)

    print(f"[1/3] 并发扫描 {len(watch_map)} 只重点高溢价 LOF 的隔夜最新官方公告（{yesterday_str} ~ {today_str}）...")
    fresh_resume = []
    fresh_alerts = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        futs = {ex.submit(fetch_fund_announcements, code, 2): (code, name) for code, name in watch_map.items()}
        for fut, (code, name) in futs.items():
            for a in fut.result():
                rec = {**a, "name": name}
                if a["tag"].startswith("🟢"):
                    fresh_resume.append(rec)
                elif a["date"] >= yesterday_str:
                    fresh_alerts.append(rec)

    print(f"[2/3] 巡检结果：🟢 恢复申购/放宽限额公告 {len(fresh_resume)} 条 | 🚨 隔夜停牌/限购公告 {len(fresh_alerts)} 条")
    for a in fresh_resume:
        print(f"  🟢 {a['date']} {a['code']} {a['name']}：{a['title']} ({a['url']})")
    for a in fresh_alerts[:8]:
        print(f"  • {a['date']} {a['code']} {a['name']} | {a['tag']}：{a['title']}")

    # 只有在出现「恢复申购/放宽限额」或「昨日高溢价标的突发新停牌/限购」且需要提醒时才调 AI 并推微信
    if not fresh_resume:
        print("[3/3] 今日早盘暂无「恢复申购」头口肉公告，静默结束不打扰。")
        return

    benchmarks = fetch_global_benchmarks()
    brief_lines = [f"【{run_time} 早盘 08:50 恢复申购抢先预警】"]
    b_parts = [f"{benchmarks[k]['label']} {benchmarks[k]['chg_pct']:+.2f}%" for k in ("gb_ndx", "gb_inx", "hf_CL", "hf_GC", "hf_SI") if k in benchmarks]
    if b_parts:
        brief_lines.append("昨晚外盘：" + " | ".join(b_parts))
    brief_lines.append("新捕捉到的「恢复申购」官方公告：")
    for a in fresh_resume:
        brief_lines.append(f"- {a['date']} {a['code']} {a['name']}：{a['title']}")
    if fresh_alerts:
        brief_lines.append("同日其他重要预警公告：")
        for a in fresh_alerts[:4]:
            brief_lines.append(f"- {a['date']} {a['code']} {a['name']} | {a['tag']}：{a['title']}")

    ai_res = run_two_stage_ai_review(env, "\n".join(brief_lines), mode="morning")
    print(f"[3/3] AI 早盘研判完成 ({ai_res['provider']}/{ai_res['model']}, {ai_res['sec']}s)")
    if ai_res["ok"]:
        print(ai_res["text"])

    if not no_push:
        md = [f"### 🌅 早盘抢先预警：发现 {len(fresh_resume)} 只高溢价 LOF 恢复申购！"]
        for a in fresh_resume:
            md.append(f"- **{a['code']} {a['name']}**（{a['date']}）：[{a['title']}]({a['url']})")
        if ai_res["ok"]:
            md.append(f"\n---\n**🧠 {ai_res['provider']} 独立研判：**\n{ai_res['text']}")
        ok, msg = push_wxpusher(env, f"LOF早盘预警：{len(fresh_resume)}只高溢价恢复申购！", "\n".join(md))
        print(f"微信推送: ok={ok} ({msg})")


# ==============================================================================
# 10. 专业 HTML 日报渲染（含顶部 AI 独立研判卡片 + 历史连涨天数）
# ==============================================================================
def render_html(
    run_time: str,
    total_scanned: int,
    benchmarks: dict[str, dict],
    jsl_logged_in: bool,
    jsl_hit_count: int,
    actionable: list[dict],
    watch_paused: list[dict],
    top_all: list[dict],
    all_anns: list[dict],
    cbs: list[dict],
    repos: list[dict],
    ai_res: dict,
    history_days_count: int,
    min_premium: float,
    capital_cap: float,
    sell_rate_pct: float,
    sell_min_fee: float,
) -> str:
    board_keys = [
        "gb_ndx", "gb_inx", "gb_xlk", "gb_xop", "gb_kweb",
        "hf_NQ", "hf_ES", "hf_CL", "hf_GC", "hf_SI",
        "nf_AG0", "nf_AU0", "rt_hkHSTECH", "sh000300", "fx_susdcnh",
    ]
    board_cards = []
    for k in board_keys:
        b = benchmarks.get(k)
        if not b:
            continue
        cls = "up" if b["chg_pct"] > 0 else ("down" if b["chg_pct"] < 0 else "flat")
        board_cards.append(
            f'<div class="bcard {cls}"><div class="blbl">{html_lib.escape(b["label"])}</div>'
            f'<div class="bval">{b["chg_pct"]:+.2f}%</div>'
            f'<div class="bsub">{b["price"]:.3g} · {html_lib.escape(b["date"])}</div></div>'
        )
    board_html = "\n".join(board_cards) or '<div class="subtxt">暂无外盘数据</div>'

    if ai_res and ai_res.get("ok"):
        bill = ai_res.get("token_bill") or {}
        draft = ai_res.get("draft") or {}
        draft_details = ""
        if draft.get("ok"):
            ds_note = f" ｜ DeepSeek 状态: {bill.get('ds_status', '-')}" if bill else ""
            bill_str = (
                f"第1棒初审({bill.get('draft_model','-')}): 输入 {bill.get('draft_in',0)} + 输出 {bill.get('draft_out',0)} = {bill.get('draft_total',0)} tokens"
                f"（按 DeepSeek 费率估算 ≈ ¥{bill.get('est_ds_per_run_cny',0):.4f}/次，约 ¥{bill.get('est_ds_per_month_cny',0):.2f}/月）"
                f"<br>第2棒终审({bill.get('final_model','-')}): 输入 {bill.get('final_in',0)} + 输出 {bill.get('final_out',0)} + 思考 {bill.get('final_thought',0)} = {bill.get('final_total',0)} tokens{ds_note}"
            )
            draft_details = f"""
            <details style="margin-top:12px;border-top:1px solid rgba(56,189,248,0.2);padding-top:8px;">
              <summary style="cursor:pointer;font-size:12px;color:#94a3b8;">🔍 展开查看：第 1 棒初审草稿 & 本次双审精确 Token 账单</summary>
              <div style="margin-top:8px;font-size:12px;color:#cbd5e1;background:rgba(15,23,42,0.6);padding:10px 12px;border-radius:8px;line-height:1.65;">
                <div style="color:#7dd3fc;margin-bottom:6px;">{bill_str}</div>
                <div style="border-top:1px dashed #334155;padding-top:6px;">{_md_to_simple_html(draft.get('text',''))}</div>
              </div>
            </details>
            """
        ai_card_html = f"""
        <div class="ai-box">
          <div class="ai-head">
            <span>🧠 双阶段终审风控总监 · 最终拍板方案</span>
            <span class="ai-meta">初审 {html_lib.escape(bill.get('draft_model','-'))} ➔ 终审 {html_lib.escape(bill.get('final_model', ai_res['model']))} · 总耗时 {ai_res['sec']}s · 总计 {ai_res['tokens']} tokens</span>
          </div>
          <div class="ai-body">{_md_to_simple_html(ai_res['text'])}</div>
          {draft_details}
        </div>
        """
    else:
        ai_card_html = '<div class="tip">⚠️ 本次未启用或未连上 AI 研判大脑（可使用 --no-ai 跳过，或检查 .env 中的 GEMINI_API_KEY / DEEPSEEK_API_KEY）。</div>'

    def row_html(it: dict) -> str:
        ex_cls = "sz" if it["exchange"] == "深市" else "sh"
        ex_badge = f'<span class="tag {ex_cls}">{it["exchange"]}</span>'
        settle_badge = f'<span class="tag qdii">{it["settle_days"]}</span>' if it["is_qdii"] else '<span class="tag t2">T+2</span>'

        # 连续高溢价天数与状态突变标签
        streak = it.get("streak_days", 0)
        if streak == 1:
            streak_html = '<span class="tag s-new">第1天新冒头</span>'
        elif streak >= 3:
            streak_html = f'<span class="tag s-hot">连续第{streak}天(防砸盘)</span>'
        elif streak == 2:
            streak_html = '<span class="tag s-mid">连续第2天</span>'
        else:
            streak_html = '<span class="subtxt">-</span>'

        chg_badge = f'<br><span class="tag s-new">{html_lib.escape(it["status_changed"])}</span>' if it.get("status_changed") else ""

        if not it["can_subscribe"]:
            st_cls = "paused"
            verdict = f"⏸ {it['limit_desc']}"
        elif it["net_pct_mian5"] >= min_premium and it["liquidity"] != "偏低":
            st_cls = "ok"
            verdict = f"🟢 可重点评估 ({it['limit_desc']})"
        elif it["net_pct_mian5"] >= 1.5:
            st_cls = "mid"
            verdict = f"🟡 观望/复核 ({it['limit_desc']})"
        else:
            st_cls = "low"
            verdict = f"⚪ 无厚肉 ({it['limit_desc']})"

        ann_html = '<span class="subtxt">近12日无异动</span>'
        if it["announcements"]:
            a0 = it["announcements"][0]
            a_link = f'<a href="{html_lib.escape(a0["url"])}" target="_blank" class="annlink">{html_lib.escape(a0["tag"])}</a>' if a0["url"] else html_lib.escape(a0["tag"])
            ann_html = f'{a_link}<br><span class="subtxt">{html_lib.escape(a0["date"])}</span>'

        cal_badge = '<span class="tag cal">已校准</span>' if it["is_calibrated"] else '<span class="tag raw">未校准</span>'
        prem_cls = "prem-hi" if it["est_premium_pct"] >= min_premium else ("prem-mid" if it["est_premium_pct"] > 0 else "prem-neg")

        if it["can_subscribe"]:
            profit_html = (
                f'<strong>{it["net_pct_mian5"]:+.2f}%</strong><br>'
                f'<span class="subtxt">投¥{it["invest_amt"]:g}: 免5 <b>¥{it["net_profit_mian5"]:+.1f}</b> / 不免5 ¥{it["net_profit_no_mian5"]:+.1f}</span>'
            )
        else:
            profit_html = f'<span class="subtxt">暂停申购</span><br><span class="subtxt">1折费 {it["fee_1zhe"]:.2f}%</span>'

        return f"""
        <tr class="{st_cls}">
          <td>
            <strong>{it['code']}</strong> {ex_badge} {settle_badge}<br>
            <span class="subname">{html_lib.escape(it['name'])}</span>{chg_badge}
          </td>
          <td>¥{it['price']:.3f}<br><span class="subtxt">今涨跌 {it['chg_pct']:+.2f}%</span></td>
          <td>
            ¥{it['est_nav']:.4f} {cal_badge}<br>
            <span class="subtxt">披露 {it['nav']:.4f} ({html_lib.escape(it['nav_date'])})</span><br>
            <span class="calnote">{html_lib.escape(it['cal_note'])}</span>
          </td>
          <td class="{prem_cls}">
            {it['est_premium_pct']:+.2f}%<br>
            <span class="subtxt">表观 {it['raw_premium_pct']:+.2f}%</span>
          </td>
          <td>{streak_html}<br><span class="subtxt">{html_lib.escape(it.get('prem_trend', ''))}</span></td>
          <td><span class="badge {st_cls}">{html_lib.escape(verdict)}</span></td>
          <td>{profit_html}</td>
          <td>{it['turnover']/10000:.0f}万<br><span class="subtxt">流动性:{it['liquidity']}</span></td>
          <td>{ann_html}</td>
        </tr>
        """

    action_rows = "\n".join(row_html(x) for x in actionable) or (
        f'<tr><td colspan="9" class="empty">今日暂无【开放申购且校准扣费净溢价 ≥ {min_premium:.1f}%】的厚肉标的，单户严守纪律空仓观望！</td></tr>'
    )
    paused_rows = "\n".join(row_html(x) for x in watch_paused[:12]) or (
        '<tr><td colspan="9" class="empty">暂无高溢价暂停申购标的。</td></tr>'
    )
    top_rows = "\n".join(row_html(x) for x in top_all[:20])

    ann_rows = "\n".join(
        f"""
        <tr>
          <td><strong>{html_lib.escape(a['code'])}</strong> {html_lib.escape(a['name'])}</td>
          <td>{html_lib.escape(a['date'])}</td>
          <td><strong>{html_lib.escape(a['tag'])}</strong></td>
          <td><a href="{html_lib.escape(a['url'])}" target="_blank" class="annlink">{html_lib.escape(a['title'])}</a></td>
        </tr>
        """
        for a in all_anns[:15]
    ) or '<tr><td colspan="4" class="empty">近 12 日重点 LOF 暂无溢价停牌或限购变动公告。</td></tr>'

    cb_rows = "\n".join(
        f"""
        <tr>
          <td><strong>{c['code']}</strong> {html_lib.escape(c['name'])}</td>
          <td>{html_lib.escape(c['pub_date'])}</td>
          <td>{html_lib.escape(c['list_date'])}</td>
          <td>{html_lib.escape(str(c['rating']))} / {html_lib.escape(str(c['scale']))}</td>
          <td><strong>{html_lib.escape(c['status'])}</strong></td>
        </tr>
        """
        for c in cbs
    )
    repo_str = " ｜ ".join(f"{r['name']}: <strong>{r['rate']}</strong>" for r in repos) or "非交易时段/暂无"
    jsl_badge = f"已登录全量 ({jsl_hit_count}只)" if jsl_logged_in else f"公开免登 ({jsl_hit_count}只)"

    return f"""<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>A股 LOF 智能体套利雷达 v3.0（华宝单户版） - {run_time}</title>
<style>
  body {{ font-family: -apple-system, BlinkMacSystemFont, "PingFang SC", sans-serif; background: #0b1220; color: #e2e8f0; margin: 0; padding: 20px; }}
  .wrap {{ max-width: 1320px; margin: 0 auto; }}
  h1 {{ margin: 0 0 6px; font-size: 22px; color: #38bdf8; }}
  h2 {{ margin: 24px 0 10px; font-size: 16px; color: #f8fafc; border-left: 4px solid #38bdf8; padding-left: 10px; }}
  .sub {{ color: #94a3b8; font-size: 13px; margin-bottom: 14px; line-height: 1.6; }}
  .ai-box {{ background: linear-gradient(135deg, #132238 0%, #172036 100%); border: 1px solid #38bdf8; border-radius: 12px; padding: 16px 18px; margin-bottom: 16px; box-shadow: 0 8px 24px rgba(14,165,233,0.12); }}
  .ai-head {{ display: flex; justify-content: space-between; align-items: center; flex-wrap: wrap; gap: 8px; font-size: 15px; font-weight: 700; color: #7dd3fc; border-bottom: 1px solid rgba(56,189,248,0.22); padding-bottom: 10px; margin-bottom: 12px; }}
  .ai-meta {{ font-size: 11.5px; color: #94a3b8; font-weight: 500; }}
  .ai-body {{ font-size: 13.5px; line-height: 1.75; color: #f1f5f9; }}
  .ai-p {{ margin-bottom: 4px; }}
  .ai-li {{ padding-left: 12px; margin-bottom: 4px; color: #e2e8f0; }}
  .stats {{ display: grid; grid-template-columns: repeat(auto-fit, minmax(190px, 1fr)); gap: 10px; margin-bottom: 14px; }}
  .stat {{ background: #151f32; border: 1px solid #26354d; border-radius: 10px; padding: 12px 14px; }}
  .stat .num {{ font-size: 20px; font-weight: 700; color: #f8fafc; }}
  .stat .lbl {{ font-size: 12px; color: #94a3b8; margin-top: 4px; }}
  .board {{ display: grid; grid-template-columns: repeat(auto-fill, minmax(150px, 1fr)); gap: 8px; margin-bottom: 16px; }}
  .bcard {{ background: #131c2e; border: 1px solid #24324a; border-radius: 8px; padding: 8px 10px; }}
  .bcard.up {{ border-left: 3px solid #ef4444; }}
  .bcard.down {{ border-left: 3px solid #22c55e; }}
  .blbl {{ font-size: 11px; color: #94a3b8; }}
  .bval {{ font-size: 16px; font-weight: 700; margin: 2px 0; }}
  .bcard.up .bval {{ color: #f87171; }}
  .bcard.down .bval {{ color: #4ade80; }}
  .bsub {{ font-size: 10px; color: #64748b; }}
  .tip {{ background: #1e293b; border-left: 4px solid #f59e0b; border-radius: 8px; padding: 10px 14px; font-size: 13px; color: #fde68a; margin-bottom: 14px; line-height: 1.65; }}
  .repo {{ background: #151f32; border: 1px solid #26354d; border-radius: 8px; padding: 10px 14px; font-size: 13px; margin-bottom: 14px; }}
  table {{ width: 100%; border-collapse: collapse; background: #151f32; border-radius: 10px; overflow: hidden; font-size: 12.5px; }}
  th {{ background: #1e293b; color: #94a3b8; text-align: left; padding: 10px 8px; font-weight: 600; border-bottom: 1px solid #334155; white-space: nowrap; }}
  td {{ padding: 9px 8px; border-bottom: 1px solid #223047; vertical-align: middle; }}
  tr.ok {{ background: rgba(34, 197, 94, 0.10); }}
  tr.paused {{ opacity: 0.85; }}
  .subname {{ color: #e2e8f0; font-size: 12px; }}
  .subtxt {{ color: #94a3b8; font-size: 11px; }}
  .calnote {{ color: #7dd3fc; font-size: 10.5px; }}
  .prem-hi {{ font-weight: 700; font-size: 15px; color: #4ade80; }}
  .prem-mid {{ font-weight: 700; font-size: 14px; color: #fbbf24; }}
  .prem-neg {{ font-weight: 600; font-size: 13px; color: #94a3b8; }}
  .badge {{ display: inline-block; padding: 3px 8px; border-radius: 999px; font-size: 11.5px; font-weight: 600; }}
  .badge.ok {{ background: #15803d; color: #fff; }}
  .badge.mid {{ background: #92400e; color: #fef3c7; }}
  .badge.low {{ background: #334155; color: #cbd5e1; }}
  .badge.paused {{ background: #475569; color: #e2e8f0; }}
  .tag {{ display: inline-block; font-size: 10px; padding: 1px 5px; border-radius: 4px; margin-left: 3px; font-weight: 600; }}
  .tag.sz {{ background: #1e3a8a; color: #bfdbfe; }}
  .tag.sh {{ background: #3b0764; color: #e9d5ff; }}
  .tag.qdii {{ background: #7c2d12; color: #fed7aa; }}
  .tag.t2 {{ background: #1e293b; color: #94a3b8; border: 1px solid #334155; }}
  .tag.cal {{ background: #064e3b; color: #6ee7b7; }}
  .tag.raw {{ background: #334155; color: #cbd5e1; }}
  .tag.s-new {{ background: #14532d; color: #86efac; }}
  .tag.s-mid {{ background: #78350f; color: #fde68a; }}
  .tag.s-hot {{ background: #7f1d1d; color: #fca5a5; }}
  .annlink {{ color: #38bdf8; text-decoration: none; font-weight: 600; }}
  .annlink:hover {{ text-decoration: underline; }}
  .empty {{ text-align: center; color: #94a3b8; padding: 24px; }}
</style>
</head>
<body>
<div class="wrap">
  <h1>A股 LOF 智能体套利雷达 v3.0（华宝单户版）</h1>
  <div class="sub">
    扫描时间：{run_time} ｜ 数据源：新浪全市场 + 23 项外盘实时校准 + 东财官方公告 + 集思录（{jsl_badge}）+ 历史记忆库（已累计 {history_days_count} 天）<br>
    单户核算：场内 1 折 + 卖出万 {sell_rate_pct*100:.1f}（免5最低 ¥{sell_min_fee:g} vs 不免5 ¥5）｜ LOF 专池 ¥{capital_cap:g} ｜ 同步导出 latest.json
  </div>

  {ai_card_html}

  <div class="stats">
    <div class="stat"><div class="num">{total_scanned}</div><div class="lbl">全市场扫描 LOF</div></div>
    <div class="stat"><div class="num" style="color:#4ade80">{len(actionable)}</div><div class="lbl">可申购且校准净溢价 ≥ {min_premium:.1f}%</div></div>
    <div class="stat"><div class="num" style="color:#fbbf24">{len(watch_paused)}</div><div class="lbl">暂停申购高溢价监控池</div></div>
    <div class="stat"><div class="num" style="color:#38bdf8">{len(all_anns)}</div><div class="lbl">近12日官方停牌/限购公告</div></div>
  </div>

  <h2>🌐 全球外盘、商品期货与汇率实时校准看板</h2>
  <div class="board">{board_html}</div>

  <div class="repo">💰 <strong>空仓闲钱去处 · 国债逆回购 1 天期实时年化（¥1,000起）：</strong> {repo_str}</div>

  <h2>1. 🟢 华宝单户重点候选：开放/限额申购 且 校准扣费净溢价 ≥ {min_premium:.1f}%</h2>
  <table>
    <thead><tr><th>代码 / 交易所 / 周期</th><th>场内现价</th><th>校准实时估值 & 依据</th><th>校准溢价率</th><th>连涨天数 / 走势</th><th>实操状态</th><th>单户实赚(免5 vs 不免5)</th><th>成交/流动性</th><th>最新官方公告</th></tr></thead>
    <tbody>{action_rows}</tbody>
  </table>

  <h2>2. 🟡 高溢价但【暂停申购】监控池（早盘 08:50 自动盯紧是否恢复申购）</h2>
  <table>
    <thead><tr><th>代码 / 交易所 / 周期</th><th>场内现价</th><th>校准实时估值 & 依据</th><th>校准溢价率</th><th>连涨天数 / 走势</th><th>实操状态</th><th>申购费率</th><th>成交/流动性</th><th>最新官方公告</th></tr></thead>
    <tbody>{paused_rows}</tbody>
  </table>

  <h2>3. 📢 全市场重点 LOF 近 12 日官方原发公告速览</h2>
  <table>
    <thead><tr><th>标的</th><th>公告日期</th><th>类型</th><th>官方公告原文（点击直达）</th></tr></thead>
    <tbody>{ann_rows}</tbody>
  </table>

  <h2>4. 📅 近期可转债打新与上市日历</h2>
  <table>
    <thead><tr><th>代码 / 名称</th><th>申购日期</th><th>上市日期</th><th>评级 / 规模</th><th>状态</th></tr></thead>
    <tbody>{cb_rows}</tbody>
  </table>

  <h2>5. 📊 全市场活跃 LOF 校准溢价 TOP 20 完整榜单</h2>
  <table>
    <thead><tr><th>代码 / 交易所 / 周期</th><th>场内现价</th><th>校准实时估值 & 依据</th><th>校准溢价率</th><th>连涨天数 / 走势</th><th>实操状态</th><th>单户实赚(免5 vs 不免5)</th><th>成交/流动性</th><th>最新官方公告</th></tr></thead>
    <tbody>{top_rows}</tbody>
  </table>
</div>
</body>
</html>
"""


def main():
    parser = argparse.ArgumentParser(description="A股 LOF 智能体套利雷达 v3.0（华宝单户版）")
    parser.add_argument("--mode", choices=["afternoon", "morning"], default="afternoon", help="运行模式：afternoon 尾盘全扫 / morning 早盘08:50恢复申购公告巡检")
    parser.add_argument("--min-premium", type=float, default=3.0, help="高亮/推送的最低校准净溢价率（默认 3.0%%）")
    parser.add_argument("--min-turnover", type=float, default=50000.0, help="最低日成交额（默认 5 万）")
    parser.add_argument("--capital", type=float, default=500.0, help="单户单只本金上限（默认 ¥500）")
    parser.add_argument("--sell-rate", type=float, default=0.01, help="卖出佣金百分比（万1=0.01）")
    parser.add_argument("--sell-min-fee", type=float, default=0.2, help="免5后卖出最低佣金元（默认 ¥0.2）")
    parser.add_argument("--no-ai", action="store_true", help="跳过 AI 独立研判大脑")
    parser.add_argument("--no-push", action="store_true", help="仅出本地日报不推微信")
    parser.add_argument("--force", action="store_true", help="强制运行（忽略周末与 A 股法定节假日跳过规则）")
    args = parser.parse_args()

    today_date = datetime.date.today()
    if not args.force and not is_a_share_trading_day(today_date):
        print(f"=== {today_date.isoformat()} 为 A 股非交易日（周末/法定休市），自动跳过不消耗 API（如需强制测试请加 --force）===")
        return

    env = load_env(ENV_PATH)
    if args.mode == "morning":
        run_morning_announcement_patrol(env, no_push=args.no_push)
        return

    jsl_cookie = env.get("JISILU_COOKIE", "").strip()
    if env.get("HUABAO_SELL_RATE_PCT"):
        args.sell_rate = _safe_float(env["HUABAO_SELL_RATE_PCT"], args.sell_rate)
    if env.get("HUABAO_SELL_MIN_FEE"):
        args.sell_min_fee = _safe_float(env["HUABAO_SELL_MIN_FEE"], args.sell_min_fee)

    DATA_DIR.mkdir(parents=True, exist_ok=True)
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    now = datetime.datetime.now()
    run_time = now.strftime("%Y-%m-%d %H:%M:%S")
    today_str = now.date().isoformat()
    print(f"=== A股 LOF 智能体套利雷达 v3.0 启动 ({run_time}) ===")

    print("[1/6] 拉取全球外盘/期货/汇率基准 & 集思录叠加 & 活跃 LOF...")
    with concurrent.futures.ThreadPoolExecutor(max_workers=3) as ex:
        f_bench = ex.submit(fetch_global_benchmarks)
        f_jsl = ex.submit(fetch_jisilu_overlay, jsl_cookie)
        f_lofs = ex.submit(fetch_all_active_lofs, args.min_turnover)
        benchmarks = f_bench.result()
        jsl_map, jsl_logged_in = f_jsl.result()
        lofs = f_lofs.result()

    print(f"  外盘基准: {len(benchmarks)} 项 | 集思录叠加: {len(jsl_map)} 只 | 活跃 LOF: {len(lofs)} 只")

    print("[2/6] 并发拉取基金基础信息并执行跨市场净值校准...")
    enriched: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=14) as ex:
        futs = [
            ex.submit(
                fetch_fund_detail,
                lof,
                benchmarks,
                jsl_map,
                today_str,
                args.sell_rate,
                args.sell_min_fee,
                args.capital,
            )
            for lof in lofs
        ]
        for f in concurrent.futures.as_completed(futs):
            res = f.result()
            if res:
                enriched.append(res)

    enriched.sort(key=lambda x: -x["est_premium_pct"])
    jsl_hit_count = sum(1 for x in enriched if x["code"] in jsl_map)

    print("[3/6] 更新每日历史记忆库（计算连续高溢价天数与状态突变）...")
    hist = apply_and_save_history(enriched, today_str)
    history_days_count = len(hist.get("days") or {})

    top_for_ann = enriched[:25]
    print(f"[4/6] 并发扫描 TOP {len(top_for_ann)} 重点 LOF 的基金公司官方公告...")
    all_anns: list[dict] = []
    with concurrent.futures.ThreadPoolExecutor(max_workers=10) as ex:
        ann_map = {ex.submit(fetch_fund_announcements, it["code"]): it for it in top_for_ann}
        for fut, it in ann_map.items():
            anns = fut.result()
            it["announcements"] = anns
            for a in anns:
                all_anns.append({**a, "name": it["name"]})
    all_anns.sort(key=lambda x: (x["date"], x.get("priority", 0)), reverse=True)
    # 同一基金同一标题的重复公告只保留最新一条
    _seen_ann: set = set()
    _dedup_anns: list[dict] = []
    for a in all_anns:
        k = (a["code"], a["title"])
        if k in _seen_ann:
            continue
        _seen_ann.add(k)
        _dedup_anns.append(a)
    all_anns = _dedup_anns

    actionable = [
        x for x in enriched
        if x["can_subscribe"] and x["net_pct_mian5"] >= args.min_premium and x["liquidity"] != "偏低"
    ]
    watch_paused = [x for x in enriched if (not x["can_subscribe"]) and x["est_premium_pct"] >= args.min_premium]
    cbs = fetch_cb_calendar()
    repos = fetch_repo_rates()

    ai_res = {"ok": False, "provider": "Skipped", "model": "-", "sec": 0, "tokens": 0, "text": ""}
    news_items: list[dict] = []
    if not args.no_ai:
        print("[5/6] 博查快搜当日财经异动新闻 + 启动双阶段 AI 审核（初审 DeepSeek/Flash ➔ 终审 Gemini 旗舰）...")
        news_items = fetch_market_news_context(env, benchmarks, actionable)
        print(f"  博查财经新闻: {len(news_items)} 条")
        brief = build_ai_market_brief(run_time, benchmarks, actionable, enriched, all_anns, repos, news_items, args.min_premium, args.capital)
        ai_res = run_two_stage_ai_review(env, brief, mode="afternoon")
        if ai_res["ok"]:
            b = ai_res.get("token_bill") or {}
            print(
                f"  🧠 双阶段终审完成！初审 {b.get('draft_model')} ({b.get('draft_in')}+{b.get('draft_out')}={b.get('draft_total')} tok) "
                f"➔ 终审 {b.get('final_model')} ({b.get('final_in')}+{b.get('final_out')}+思{b.get('final_thought')}={b.get('final_total')} tok) "
                f"| 总耗时 {ai_res['sec']}s | DeepSeek 初审参考费 ≈ ¥{b.get('est_ds_per_run_cny',0):.4f}/次"
            )
        else:
            print("  [WARN] AI 研判暂不可用，继续输出纯数据日报。")
    else:
        print("[5/6] 已跳过 AI 研判 (--no-ai)")

    # 导出标准结构化 JSON（供后续云端托管 & PWA 手机轻应用直接消费）
    latest_payload = {
        "version": "3.2",
        "run_time": run_time,
        "run_ts": int(now.timestamp()),
        "date": today_str,
        "capital_cap": args.capital,
        "min_premium": args.min_premium,
        "total_scanned": len(enriched),
        "history_days": history_days_count,
        "benchmarks": benchmarks,
        "news": news_items,
        "repos": repos,
        "ai_advisor": ai_res,
        "actionable": actionable[:15],
        "watch_paused": watch_paused[:15],
        "top20": enriched[:20],
        "universe": [{k: it.get(k) for k in PWA_UNIVERSE_FIELDS} for it in enriched],
        "announcements": all_anns[:20],
        "cb_calendar": cbs,
    }
    latest_json_str = json.dumps(latest_payload, ensure_ascii=False, indent=2)
    LATEST_JSON_PATH.write_text(latest_json_str, encoding="utf-8")
    # 同步刷新 PWA 轻应用数据（含 latest.js 供双击本地 file:// 无跨域直开）
    PWA_DATA_DIR.mkdir(parents=True, exist_ok=True)
    (PWA_DATA_DIR / "latest.json").write_text(latest_json_str, encoding="utf-8")
    (PWA_DATA_DIR / "latest.js").write_text(f"window.__LOF_LATEST__ = {latest_json_str};\n", encoding="utf-8")
    if HISTORY_PATH.exists():
        (PWA_DATA_DIR / "lof_history.json").write_text(HISTORY_PATH.read_text(encoding="utf-8"), encoding="utf-8")

    html_str = render_html(
        run_time=run_time,
        total_scanned=len(enriched),
        benchmarks=benchmarks,
        jsl_logged_in=jsl_logged_in,
        jsl_hit_count=jsl_hit_count,
        actionable=actionable,
        watch_paused=watch_paused,
        top_all=enriched,
        all_anns=all_anns,
        cbs=cbs,
        repos=repos,
        ai_res=ai_res,
        history_days_count=history_days_count,
        min_premium=args.min_premium,
        capital_cap=args.capital,
        sell_rate_pct=args.sell_rate,
        sell_min_fee=args.sell_min_fee,
    )
    ts_name = now.strftime("%Y%m%d_%H%M%S")
    (REPORTS_DIR / f"lof_{ts_name}.html").write_text(html_str, encoding="utf-8")
    if PUBLIC_REPORT_PATH.parent.exists():
        PUBLIC_REPORT_PATH.write_text(html_str, encoding="utf-8")
    print(f"[6/6] 完成！日报: {PUBLIC_REPORT_PATH} | PWA 数据: {PWA_DATA_DIR / 'latest.json'}")

    today_cbs = [c for c in cbs if "今日可申购" in c["status"]]
    if not args.no_push and (actionable or today_cbs):
        lines = [f"### LOF 智能体套利雷达 v3.0（{run_time}）"]
        if actionable:
            lines.append(f"发现 **{len(actionable)}** 只可申购高溢价（校准净溢价≥{args.min_premium}%）：")
            for it in actionable[:5]:
                lines.append(
                    f"- **{it['code']} {it['name']}**（{it['exchange']} / 连续第{it['streak_days']}天）："
                    f"校准溢价 **{it['est_premium_pct']:+.2f}%** | {it['limit_desc']} | 投¥{it['invest_amt']:g}免5净赚约 **¥{it['net_profit_mian5']:+.1f}**"
                )
        if today_cbs:
            lines.append("\n**今日可转债打新：**")
            for c in today_cbs:
                lines.append(f"- **{c['code']} {c['name']}**（评级 {c['rating']}，规模 {c['scale']}）")
        if ai_res.get("ok"):
            lines.append(f"\n---\n**🧠 {ai_res['provider']} ({ai_res['model']}) 独立研判：**\n{ai_res['text']}")
        ok, msg = push_wxpusher(
            env,
            f"LOF智能雷达：{len(actionable)}只厚肉 / {len(today_cbs)}只打新",
            "\n".join(lines),
        )
        print(f"微信推送: ok={ok} ({msg})")


if __name__ == "__main__":
    main()

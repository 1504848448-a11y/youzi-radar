import os
import re
import json
import time
import random
import hmac
import hashlib
import base64
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent.parent
FULL_CFG_PATH = ROOT / "config" / "review_config.json"
BREAK_CFG_PATH = ROOT / "config" / "breakout_config.json"

EM_HOSTS = [
    "https://push2.eastmoney.com",
    "https://82.push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
]
UT = "b2884a393a59ad64002292a3e90d46a5"
KLINE_UT = "fa5fd1943c7b386f172d6893dbfba10b"

DEFAULT_FULL = {
    "float_cap_range": [20, 500],
    "pct_chg_range": [-3, 10],
    "turnover_range": [1, 25],
    "min_volume_ratio": 0.5,
    "require_ma_bullish": False,
    "min_board_net_inflow": 10000000,
    "top_boards": 5,
    "max_candidates": 25,
    "watchlist_size": 8,
    "ai_style": "稳健复盘，只基于给定数据分析，禁止编造；不依赖龙虎榜",
}

DEFAULT_BREAK = {
    "float_cap_range": [20, 500],
    "pct_chg_range": [1.0, 9.5],
    "turnover_range": [1.0, 25],
    "min_volume_ratio": 0.7,
    "main_net_min": 5000000,
    "main_ratio_min": 1.0,
    "flat_days": 12,
    "flat_amp_max": 0.15,
    "prior_rise_min": 0.08,
    "prior_drop_min": 0.05,
    "breakout_ratio": 0.99,
    "vol_expand_min": 1.1,
    "top_boards": 5,
    "max_kline_check": 120,
    "max_candidates": 20,
    "watchlist_size": 8,
    "ai_style": "稳健复盘，只基于给定数据分析，禁止编造；重点解释前期涨跌、横盘整理、放量突破和主力净流入，不依赖龙虎榜",
}

KLINE_CACHE = {}


def sf(v, default=0.0):
    try:
        if v is None or v == "-" or v == "":
            return default
        return float(v)
    except Exception:
        return default


def fmt(val):
    if val is None:
        return "—"
    if abs(val) >= 1e8:
        return f"{val / 1e8:+.2f}亿"
    if abs(val) >= 1e4:
        return f"{val / 1e4:+.0f}万"
    return f"{val:+.0f}"


def http_get_text(url, encoding="utf-8", timeout=10, referer="https://quote.eastmoney.com/"):
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": referer,
        "Connection": "close",
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode(encoding, errors="ignore")


def http_get_json(url, timeout=10, referer="https://quote.eastmoney.com/"):
    return json.loads(http_get_text(url, "utf-8", timeout, referer))


def parse_sina_js(text):
    if not text:
        return []
    s = text.strip()
    try:
        obj = json.loads(s)
        return obj if isinstance(obj, list) else []
    except Exception:
        pass
    fixed = re.sub(r'([{,])\s*([a-zA-Z_][a-zA-Z0-9_]*)\s*:', r'\1"\2":', s)
    fixed = re.sub(r":\s*'([^']*)'", r': "\1"', fixed)
    try:
        obj = json.loads(fixed)
        return obj if isinstance(obj, list) else []
    except Exception:
        return []


def fetch_em_clist(params):
    for host in EM_HOSTS:
        try:
            url = host + "/api/qt/clist/get?" + urllib.parse.urlencode(params)
            data = http_get_json(url, timeout=8)
            diff = (data.get("data") or {}).get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            if diff:
                return diff
        except Exception as e:
            print(f"东财失败 {host}: {e}")
    return []


def load_cfg(path, default):
    cfg = dict(default)
    if path.exists():
        try:
            loaded = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as e:
            print("配置读取失败:", e)
    return cfg


# ===================== 板块 =====================

def fetch_boards_em(top_n, min_net):
    rows = []
    for stype, fs in (("行业", "m:90+t:2"), ("概念", "m:90+t:3")):
        params = {
            "pn": 1, "pz": 40, "po": 1, "np": 1, "fltt": 2, "invt": 2,
            "ut": UT, "fid": "f62", "fs": fs, "fields": "f12,f14,f3,f62,f128",
        }
        for x in fetch_em_clist(params):
            net = sf(x.get("f62"))
            if net < min_net:
                continue
            rows.append({
                "name": str(x.get("f14") or ""),
                "pct": sf(x.get("f3")),
                "net": net,
                "leader": str(x.get("f128") or ""),
                "type": stype,
            })
    rows.sort(key=lambda x: x["net"], reverse=True)
    return rows[:top_n]


def fetch_boards_sina(top_n, min_net):
    rows = []
    urls = [
        ("行业", "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk?page=1&num=30&sort=netamount&asc=0&fenlei=0"),
        ("概念", "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk?page=1&num=30&sort=netamount&asc=0&fenlei=1"),
    ]
    for stype, url in urls:
        try:
            arr = parse_sina_js(http_get_text(url, "gbk", 10, "https://finance.sina.com.cn/"))
            for x in arr:
                if not isinstance(x, dict):
                    continue
                net = sf(x.get("netamount"))
                if abs(net) < 1e6:
                    net *= 10000
                if net < min_net:
                    continue
                chg = sf(x.get("avg_changeratio"))
                rows.append({
                    "name": str(x.get("name") or ""),
                    "pct": chg * 100 if abs(chg) <= 1 else chg,
                    "net": net,
                    "leader": "",
                    "type": stype,
                })
        except Exception as e:
            print(f"新浪板块[{stype}]失败:", e)
    rows.sort(key=lambda x: x["net"], reverse=True)
    return rows[:top_n]


def fetch_boards(top_n, min_net):
    rows = fetch_boards_em(top_n, min_net)
    if rows:
        print(f"板块：东财获取 {len(rows)} 个")
        return rows
    print("板块：切换新浪兜底")
    rows = fetch_boards_sina(top_n, min_net)
    print(f"板块：新浪获取 {len(rows)} 个")
    return rows


# ===================== 个股 =====================

def tencent_prefix(code):
    if code.startswith(("6", "9", "5")):
        return "sh" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sz" + code


def fetch_stocks_em():
    pool = {}
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    fields = "f12,f14,f2,f3,f6,f8,f10,f20,f21,f62,f100,f184"
    for pn in range(1, 4):
        params = {
            "pn": pn, "pz": 200, "po": 1, "np": 1, "fltt": 2, "invt": 2,
            "ut": UT, "fid": "f6", "fs": fs, "fields": fields,
        }
        for x in fetch_em_clist(params):
            code = str(x.get("f12") or "").strip()
            if code:
                pool[code] = x
    params = {
        "pn": 1, "pz": 200, "po": 1, "np": 1, "fltt": 2, "invt": 2,
        "ut": UT, "fid": "f8", "fs": fs, "fields": fields,
    }
    for x in fetch_em_clist(params):
        code = str(x.get("f12") or "").strip()
        if code and code not in pool:
            pool[code] = x

    res = []
    for x in pool.values():
        code = str(x.get("f12") or "").strip()
        name = str(x.get("f14") or "").strip()
        if not code or not name or "ST" in name.upper():
            continue
        res.append({
            "code": code,
            "name": name,
            "pct": sf(x.get("f3")),
            "amount": sf(x.get("f6")),
            "turnover": sf(x.get("f8")),
            "vr": sf(x.get("f10")),
            "float_cap": sf(x.get("f21")) / 1e8,
            "main_net": sf(x.get("f62")),
            "main_ratio": sf(x.get("f184")),
            "industry": str(x.get("f100") or ""),
        })
    return res


def fetch_sina_flow_map():
    mp = {}
    for page in range(1, 6):
        url = (
            "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"MoneyFlow.ssl_bkzj_ssggzj?page={page}&num=80&sort=netamount&asc=0"
        )
        try:
            arr = parse_sina_js(http_get_text(url, "gbk", 10, "https://finance.sina.com.cn/"))
            if not arr:
                break
            for x in arr:
                if not isinstance(x, dict):
                    continue
                sym = str(x.get("symbol") or "")
                code = sym[-6:] if len(sym) >= 6 else str(x.get("code") or "")
                if not code:
                    continue
                net_wan = sf(x.get("r0_net"))
                if net_wan == 0:
                    net_wan = sf(x.get("netamount"))
                ratio = sf(x.get("r0_ratio"))
                mp[code] = {
                    "main_net": net_wan * 10000,
                    "main_ratio": ratio,
                }
        except Exception as e:
            print(f"新浪个股资金流第{page}页失败:", e)
            break
    print(f"新浪个股资金流映射 {len(mp)} 只")
    return mp


def fetch_stocks_sina_tencent():
    raw = {}
    for page in range(1, 6):
        url = (
            "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"Market_Center.getHQNodeData?page={page}&num=80&sort=amount&asc=0&node=hs_a"
        )
        try:
            arr = parse_sina_js(http_get_text(url, "gbk", 10, "https://finance.sina.com.cn/"))
            if not arr:
                break
            for x in arr:
                if not isinstance(x, dict):
                    continue
                code = str(x.get("code") or "").strip()
                name = str(x.get("name") or "").strip()
                if not code or not name or "ST" in name.upper():
                    continue
                raw[code] = {
                    "code": code,
                    "name": name,
                    "pct": sf(x.get("changepercent")),
                    "amount": sf(x.get("amount")),
                    "turnover": sf(x.get("turnoverratio")),
                    "vr": 1.0,
                    "float_cap": sf(x.get("nmc")) / 1e4,
                    "main_net": 0.0,
                    "main_ratio": 0.0,
                    "industry": "",
                }
        except Exception as e:
            print(f"新浪第{page}页失败:", e)
            break

    if not raw:
        return []

    flow_map = fetch_sina_flow_map()
    for code, item in raw.items():
        if code in flow_map:
            item["main_net"] = flow_map[code]["main_net"]
            item["main_ratio"] = flow_map[code]["main_ratio"]

    codes = list(raw.keys())
    for i in range(0, len(codes), 60):
        batch = codes[i:i + 60]
        q = ",".join(tencent_prefix(c) for c in batch)
        try:
            txt = http_get_text(f"https://qt.gtimg.cn/q={q}", "gbk", 10, "https://gu.qq.com/")
            for line in txt.split(";"):
                if '="' not in line:
                    continue
                parts = line.split('="', 1)[1].rstrip('"').split("~")
                if len(parts) < 50:
                    continue
                code = parts[2]
                if code in raw:
                    if sf(parts[38]) > 0:
                        raw[code]["turnover"] = sf(parts[38])
                    if sf(parts[49]) > 0:
                        raw[code]["vr"] = sf(parts[49])
                    if abs(sf(parts[32])) > 0:
                        raw[code]["pct"] = sf(parts[32])
                    if sf(parts[37]) > 0:
                        raw[code]["amount"] = sf(parts[37]) * 10000
        except Exception as e:
            print("腾讯行情失败:", e)

    for item in raw.values():
        if item["main_ratio"] == 0 and item["amount"] > 0 and item["main_net"] != 0:
            item["main_ratio"] = item["main_net"] / item["amount"] * 100

    return list(raw.values())


def fetch_stocks():
    stocks = fetch_stocks_em()
    valid_flow = sum(1 for x in stocks if abs(x["main_net"]) > 0)
    if stocks and valid_flow > 10:
        print(f"个股：东财获取 {len(stocks)} 只，主力非零 {valid_flow} 只")
        return stocks
    print("个股：东财异常，切新浪+腾讯兜底")
    stocks = fetch_stocks_sina_tencent()
    valid_flow = sum(1 for x in stocks if abs(x["main_net"]) > 0)
    print(f"个股：新浪+腾讯获取 {len(stocks)} 只，主力非零 {valid_flow} 只")
    return stocks


# ===================== K线 =====================

def secid_of(code):
    return ("1." if code.startswith(("6", "9", "5")) else "0.") + code


def fetch_kline_em(code, days=75):
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
        f"secid={secid_of(code)}&klt=101&fqt=1&lmt={days}&end=20500101&ut={KLINE_UT}"
        "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
    )
    try:
        data = http_get_json(url, timeout=8)
        rows = []
        for k in (data.get("data") or {}).get("klines") or []:
            p = str(k).split(",")
            if len(p) >= 7:
                rows.append({
                    "open": sf(p[1]), "close": sf(p[2]),
                    "high": sf(p[3]), "low": sf(p[4]),
                    "vol": sf(p[5]),
                })
        return rows
    except Exception:
        return []


def fetch_kline_tx(code, days=75):
    symbol = tencent_prefix(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={symbol},day,,,{days},qfq"
    try:
        data = http_get_json(url, timeout=8, referer="https://gu.qq.com/")
        node = (data.get("data") or {}).get(symbol) or {}
        arr = node.get("qfqday") or node.get("day") or []
        rows = []
        for p in arr:
            if len(p) >= 6:
                rows.append({
                    "open": sf(p[1]), "close": sf(p[2]),
                    "high": sf(p[3]), "low": sf(p[4]),
                    "vol": sf(p[5]),
                })
        return rows
    except Exception:
        return []


def fetch_kline(code, days=75):
    if code in KLINE_CACHE:
        return KLINE_CACHE[code]
    rows = fetch_kline_em(code, days)
    if len(rows) < 30:
        rows = fetch_kline_tx(code, days)
    KLINE_CACHE[code] = rows
    time.sleep(0.05)
    return rows


# ===================== 形态 =====================

def check_ma(klines):
    closes = [x["close"] for x in klines]
    if len(closes) < 20:
        return False
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    ma20 = sum(closes[-20:]) / 20
    return ma5 >= ma10 >= ma20 and closes[-1] >= ma20


def check_breakout(klines, cfg):
    flat_days = int(cfg.get("flat_days", 12))
    if len(klines) < 45:
        return False, None
    today, prev = klines[-1], klines[-2]
    flat = klines[-(flat_days + 1):-1]
    hist = klines[-60:-(flat_days + 1)]
    if len(flat) < 8 or len(hist) < 12:
        return False, None

    flat_high = max(x["high"] for x in flat)
    flat_low = min(x["low"] for x in flat)
    flat_close_max = max(x["close"] for x in flat)
    flat_avg_vol = sum(x["vol"] for x in flat) / len(flat)
    if flat_low <= 0:
        return False, None
    flat_amp = (flat_high - flat_low) / flat_low
    if flat_amp > float(cfg.get("flat_amp_max", 0.15)):
        return False, None

    peak = max(x["high"] for x in hist)
    peak_idx = max(range(len(hist)), key=lambda i: hist[i]["high"])
    early_low = min(x["low"] for x in hist[:peak_idx + 1]) if peak_idx >= 0 else peak
    rise = (peak - early_low) / early_low if early_low > 0 else 0
    drop = (peak - flat_low) / peak if peak > 0 else 0
    if rise < float(cfg.get("prior_rise_min", 0.08)):
        return False, None
    if drop < float(cfg.get("prior_drop_min", 0.05)):
        return False, None

    closes = [x["close"] for x in klines]
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    ma20 = sum(closes[-20:]) / 20
    ma5_prev = sum(closes[-6:-1]) / 5
    pct = (today["close"] - prev["close"]) / prev["close"] * 100 if prev["close"] else 0
    pmin, pmax = cfg.get("pct_chg_range", [1.0, 9.5])

    if not (pmin <= pct <= pmax):
        return False, None
    if today["close"] <= today["open"] or today["close"] < ma20:
        return False, None
    if ma5 < ma10 * 0.995 or ma5 < ma5_prev:
        return False, None
    if today["close"] < flat_close_max * float(cfg.get("breakout_ratio", 0.99)):
        return False, None
    if today["vol"] < flat_avg_vol * float(cfg.get("vol_expand_min", 1.1)):
        return False, None
    if today["close"] > flat_high * 1.10:
        return False, None

    return True, {
        "flat_days": flat_days, "flat_amp": flat_amp,
        "rise": rise, "drop": drop,
        "vol_expand": today["vol"] / flat_avg_vol if flat_avg_vol > 0 else 0,
    }


# ===================== AI 与飞书 =====================

def call_ai(api_key, prompt, style):
    url = "https://api.deepseek.com/chat/completions"
    payload = {
        "model": "deepseek-chat",
        "temperature": 0.2,
        "max_tokens": 2400,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是A股盘后复盘助手。只能基于用户提供的数据分析，严禁编造数据、金额、席位或股票。"
                    "不要主动引用龙虎榜。"
                    f"风格：{style}。使用简体中文，分段清楚。"
                ),
            },
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"DeepSeek 返回异常: {data}")
    return str((choices[0].get("message") or {}).get("content") or "").strip()


def send_feishu(webhook, secret, title, text, template="indigo"):
    chunks, buf, cur = [], [], 0
    for line in text.splitlines():
        if cur + len(line) + 1 > 1200 and buf:
            chunks.append("\n".join(buf))
            buf = [line]
            cur = len(line)
        else:
            buf.append(line)
            cur += len(line) + 1
    if buf:
        chunks.append("\n".join(buf))

    elements = [{"tag": "markdown", "content": c} for c in chunks[:10]]
    elements.append({"tag": "markdown", "content": "规则初筛+AI整理，仅作复盘参考，不构成投资建议。"})
    card = {
        "config": {"wide_screen_mode": True},
        "header": {"template": template, "title": {"tag": "plain_text", "content": title}},
        "elements": elements,
    }
    payload = {"msg_type": "interactive", "card": card}
    if secret:
        ts = str(int(time.time()))
        code = hmac.new(f"{ts}\n{secret}".encode("utf-8"), digestmod=hashlib.sha256).digest()
        payload["timestamp"] = ts
        payload["sign"] = base64.b64encode(code).decode("utf-8")

    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        print("飞书发送:", resp.status, resp.read().decode("utf-8", errors="ignore"))


# ===================== 主流程 =====================

def main():
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("缺少 DEEPSEEK_API_KEY")

    webhook_full = os.getenv("FEISHU_WEBHOOK_REVIEW", "").strip() or os.getenv("FEISHU_WEBHOOK_7D", "").strip()
    secret_full = os.getenv("FEISHU_SECRET_REVIEW", "").strip() or os.getenv("FEISHU_SECRET_7D", "").strip()
    webhook_break = os.getenv("FEISHU_WEBHOOK_BREAKOUT", "").strip() or webhook_full
    secret_break = os.getenv("FEISHU_SECRET_BREAKOUT", "").strip() or secret_full

    if not webhook_full:
        raise SystemExit("缺少 FEISHU_WEBHOOK_REVIEW")

    cfg_full = load_cfg(FULL_CFG_PATH, DEFAULT_FULL)
    cfg_break = load_cfg(BREAK_CFG_PATH, DEFAULT_BREAK)

    top_n = max(int(cfg_full.get("top_boards", 5)), int(cfg_break.get("top_boards", 5)))
    min_board_net = min(float(cfg_full.get("min_board_net_inflow", 10000000)), 10000000.0)
    boards = fetch_boards(top_n, min_board_net)
    hot_names = {b["name"] for b in boards}
    board_lines = [
        f"{i}. [{b['type']}] {b['name']} 涨{b['pct']:+.2f}% 主力{fmt(b['net'])} 领涨:{b['leader'] or '—'}"
        for i, b in enumerate(boards, 1)
    ]

    stocks = fetch_stocks()
    if not stocks:
        raise SystemExit("所有数据源均未拿到个股数据")

    f_cap_min, f_cap_max = cfg_full.get("float_cap_range") or cfg_full.get("market_cap_range", [20, 500])
    f_pmin, f_pmax = cfg_full.get("pct_chg_range", [-3, 10])
    f_tmin, f_tmax = cfg_full.get("turnover_range", [1, 25])
    f_vr = float(cfg_full.get("min_volume_ratio", 0.5))

    full_cands = []
    for s in stocks:
        if s["float_cap"] > 0 and not (f_cap_min <= s["float_cap"] <= f_cap_max):
            continue
        if not (f_pmin <= s["pct"] <= f_pmax):
            continue
        if not (f_tmin <= s["turnover"] <= f_tmax):
            continue
        if s["vr"] < f_vr:
            continue
        if s["main_net"] <= 0:
            continue
        full_cands.append(s)
    full_cands.sort(key=lambda x: (x["main_ratio"], x["main_net"]), reverse=True)
    full_cands = full_cands[:int(cfg_full.get("max_candidates", 25))]

    if cfg_full.get("require_ma_bullish") and full_cands:
        passed = []
        for c in full_cands[:25]:
            if check_ma(fetch_kline(c["code"])):
                passed.append(c)
        if passed:
            full_cands = passed

    full_lines = [
        f"{i}. {c['name']}({c['code']}) 涨{c['pct']:+.2f}% 换手{c['turnover']:.1f}% 量比{c['vr']:.2f} "
        f"流通{c['float_cap']:.0f}亿 主力{fmt(c['main_net'])}({c['main_ratio']:+.2f}%) "
        f"成交{fmt(c['amount']).lstrip('+')} 板块:{c['industry'] or '—'}"
        + ("(主线参考)" if c["industry"] in hot_names else "")
        for i, c in enumerate(full_cands, 1)
    ]
    print(f"全市场初筛 {len(full_cands)} 只")

    b_cap_min, b_cap_max = cfg_break.get("float_cap_range", [20, 500])
    b_pmin, b_pmax = cfg_break.get("pct_chg_range", [1.0, 9.5])
    b_tmin, b_tmax = cfg_break.get("turnover_range", [1.0, 25])
    b_vr = float(cfg_break.get("min_volume_ratio", 0.7))
    b_net = float(cfg_break.get("main_net_min", 5000000))
    b_ratio = float(cfg_break.get("main_ratio_min", 1.0))

    prelim = []
    for s in stocks:
        if s["float_cap"] > 0 and not (b_cap_min <= s["float_cap"] <= b_cap_max):
            continue
        if not (b_pmin <= s["pct"] <= b_pmax):
            continue
        if not (b_tmin <= s["turnover"] <= b_tmax):
            continue
        if s["vr"] < b_vr:
            continue
        if s["main_net"] < b_net or s["main_ratio"] < b_ratio:
            continue
        prelim.append(s)
    prelim.sort(key=lambda x: (x["main_ratio"], x["main_net"]), reverse=True)
    print(f"横盘资金初筛 {len(prelim)} 只")

    max_check = int(cfg_break.get("max_kline_check", 120))
    break_cands = []
    for item in prelim[:max_check]:
        ok, info = check_breakout(fetch_kline(item["code"]), cfg_break)
        if not ok:
            continue
        item["pattern"] = info
        item["sector_ref"] = "主线参考" if item["industry"] in hot_names else "非主线"
        break_cands.append(item)

    break_cands.sort(key=lambda x: (x["main_ratio"], x["pattern"]["vol_expand"], x["main_net"]), reverse=True)
    break_cands = break_cands[:int(cfg_break.get("max_candidates", 20))]
    print(f"横盘形态通过 {len(break_cands)} 只")

    break_lines = []
    for i, c in enumerate(break_cands, 1):
        p = c["pattern"]
        break_lines.append(
            f"{i}. {c['name']}({c['code']}) 涨{c['pct']:+.2f}% 换手{c['turnover']:.1f}% 量比{c['vr']:.2f} "
            f"流通{c['float_cap']:.0f}亿 主力{fmt(c['main_net'])}(占比{c['main_ratio']:+.2f}%) "
            f"板块:{c['industry'] or '—'}({c['sector_ref']}) | "
            f"形态:前期涨{p['rise']*100:.0f}%→回撤{p['drop']*100:.0f}%→横盘{p['flat_days']}天振幅{p['flat_amp']*100:.1f}%→"
            f"今日放量{p['vol_expand']:.2f}倍突破上沿"
        )

    bj_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")

    prompt_full = (
        "【全市场资金复盘任务】请只根据下面提供的活跃股和板块资金数据做盘后复盘。\n\n"
        f"【一、主力净流入板块 TOP{len(boards)}】\n"
        + ("\n".join(board_lines) if board_lines else "板块资金数据暂缺") + "\n\n"
        f"【二、规则初筛个股（共{len(full_cands)}只）】\n"
        + ("\n".join(full_lines) if full_lines else "无") + "\n\n"
        "【输出要求】\n"
        "1. 用3-5句总结今日资金主线和短线情绪。\n"
        "2. 列出今天最强参考板块（最多3个）及理由；若板块数据暂缺要如实说明。\n"
        f"3. 给出次日观察池（最多{cfg_full.get('watchlist_size', 8)}只，只能从上面候选里选），"
        "每只写：名称代码、板块、主力净流入/占比、量价特征、次日观察要点、风险提示。\n"
        "4. 不要提龙虎榜、游资席位、连板；候选少就如实说明。"
    )
    try:
        full_analysis = call_ai(api_key, prompt_full, cfg_full.get("ai_style", DEFAULT_FULL["ai_style"]))
    except Exception as e:
        print("全市场 DeepSeek 失败:", e)
        full_analysis = "AI调用失败，规则摘要：\n" + "\n".join(full_lines[:10])
    send_feishu(webhook_full, secret_full, f"🧭 全市场复盘与次日观察池 · {bj_now}", full_analysis, template="indigo")

    prompt_break = (
        "【横盘启动复盘任务】以下是硬筛出的“上涨→回落→横盘→今日启动+主力净流入”候选股。\n"
        "板块只作参考，不是硬性条件。\n\n"
        f"【一、今日主力净流入板块（仅参考）】\n"
        + ("\n".join(board_lines) if board_lines else "板块资金数据暂缺") + "\n\n"
        f"【二、横盘启动候选（共{len(break_cands)}只）】\n"
        + ("\n".join(break_lines) if break_lines else "今日无符合形态的股票") + "\n\n"
        "【输出要求】\n"
        "1. 用3-5句总结候选股整体特征（资金强度、启动质量）。\n"
        "2. 列出参考板块（最多3个）；若板块暂缺要如实说明。\n"
        f"3. 给出次日观察池（最多{cfg_break.get('watchlist_size', 8)}只，只能从候选里选），"
        "每只写：名称代码、板块、主力净流入/占比、横盘/回撤/放量突破特征、次日观察要点、风险提示。\n"
        "4. 不要提龙虎榜、游资席位、连板；候选为0就如实说明。"
    )
    try:
        break_analysis = call_ai(api_key, prompt_break, cfg_break.get("ai_style", DEFAULT_BREAK["ai_style"]))
    except Exception as e:
        print("横盘 DeepSeek 失败:", e)
        break_analysis = "AI调用失败，规则摘要：\n" + "\n".join(break_lines[:10])
    send_feishu(webhook_break, secret_break, f"🧭 横盘启动+资金流入复盘 · {bj_now}", break_analysis, template="turquoise")


if __name__ == "__main__":
    main()

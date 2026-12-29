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
FULL_CFG = ROOT / "config" / "review_config.json"
FUNNEL_CFG = ROOT / "config" / "funnel_config.json"
STATE_FILE = ROOT / "state" / "funnel_pool.json"

EM_HOSTS = [
    "https://push2.eastmoney.com",
    "https://82.push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
]
UT = "b2884a393a59ad64002292a3e90d46a5"
KLINE_UT = "fa5fd1943c7b386f172d6893dbfba10b"

FULL_DEFAULT = {
    "float_cap_range": [20, 500],
    "pct_chg_range": [-3, 10],
    "turnover_range": [1, 25],
    "min_volume_ratio": 0.5,
    "min_board_net_inflow": 10000000,
    "top_boards": 5,
    "max_candidates": 25,
    "watchlist_size": 8,
    "ai_style": "稳健复盘，只基于给定数据分析，禁止编造；不依赖龙虎榜",
}

FUNNEL_DEFAULT = {
    "float_cap_range": [20, 500],
    "prior_rise_min": 0.10,
    "prior_drop_ratio_max": 0.55,
    "flat_days_default": 15,
    "flat_amp_max": 0.15,
    "vol_shrink_ratio_max": 0.60,
    "ma_spread_max": 0.05,
    "bias_ma60_max": 0.28,
    "a_pct_range": [-2.0, 5.0],
    "a_turnover_range": [1.5, 15.0],
    "a_vr_range": [0.7, 2.0],
    "a_main_ratio_min": 1.0,
    "b_breakout_lookback_days": 5,
    "b_support_tolerance": 0.97,
    "b_pullback_vol_ratio": 0.85,
    "max_a_days": 15,
    "max_b_days": 8,
    "max_kline_check": 80,
    "a_list_size": 12,
    "b_list_size": 8,
    "removed_list_size": 8,
}

KLINE_CACHE = {}


def sf(v, default=0.0):
    try:
        if v is None or v == "-" or v == "":
            return default
        return float(v)
    except Exception:
        return default


def fmt(v):
    if v is None:
        return "—"
    if abs(v) >= 1e8:
        return f"{v / 1e8:+.2f}亿"
    if abs(v) >= 1e4:
        return f"{v / 1e4:+.0f}万"
    return f"{v:+.0f}"


def http_text(url, enc="utf-8", timeout=10, ref="https://quote.eastmoney.com/"):
    headers = {
        "User-Agent": "Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36",
        "Accept": "*/*",
        "Referer": ref,
        "Connection": "close",
    }
    req = urllib.request.Request(url, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return resp.read().decode(enc, errors="ignore")


def http_json(url, timeout=10, ref="https://quote.eastmoney.com/"):
    return json.loads(http_text(url, "utf-8", timeout, ref))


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


def em_clist(params):
    for host in EM_HOSTS:
        try:
            url = host + "/api/qt/clist/get?" + urllib.parse.urlencode(params)
            data = http_json(url, timeout=8)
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
            obj = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                cfg.update(obj)
        except Exception as e:
            print("配置读取失败:", e)
    return cfg


def tencent_prefix(code):
    if code.startswith(("6", "9", "5")):
        return "sh" + code
    if code.startswith(("4", "8")):
        return "bj" + code
    return "sz" + code


def secid(code):
    return ("1." if code.startswith(("6", "9", "5")) else "0.") + code


# ================= 板块 =================

def boards_em(top_n, min_net):
    rows = []
    for stype, fs in (("行业", "m:90+t:2"), ("概念", "m:90+t:3")):
        params = {
            "pn": 1, "pz": 40, "po": 1, "np": 1, "fltt": 2, "invt": 2,
            "ut": UT, "fid": "f62", "fs": fs,
            "fields": "f12,f14,f3,f62,f128",
        }
        for x in em_clist(params):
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


def boards_sina(top_n, min_net):
    rows = []
    urls = [
        ("行业", "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk?page=1&num=30&sort=netamount&asc=0&fenlei=0"),
        ("概念", "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/MoneyFlow.ssl_bkzj_bk?page=1&num=30&sort=netamount&asc=0&fenlei=1"),
    ]
    for stype, url in urls:
        try:
            arr = parse_sina_js(http_text(url, "gbk", 10, "https://finance.sina.com.cn/"))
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
    rows = boards_em(top_n, min_net)
    if rows:
        print(f"板块：东财 {len(rows)} 个")
        return rows
    print("板块：切新浪兜底")
    rows = boards_sina(top_n, min_net)
    print(f"板块：新浪 {len(rows)} 个")
    return rows


# ================= 个股 =================

def stocks_em():
    pool = {}
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    fields = "f12,f14,f2,f3,f6,f8,f10,f20,f21,f62,f100,f184"
    for pn in range(1, 4):
        params = {
            "pn": pn, "pz": 200, "po": 1, "np": 1, "fltt": 2, "invt": 2,
            "ut": UT, "fid": "f6", "fs": fs, "fields": fields,
        }
        for x in em_clist(params):
            code = str(x.get("f12") or "").strip()
            if code:
                pool[code] = x
    params = {
        "pn": 1, "pz": 200, "po": 1, "np": 1, "fltt": 2, "invt": 2,
        "ut": UT, "fid": "f8", "fs": fs, "fields": fields,
    }
    for x in em_clist(params):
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
            "code": code, "name": name,
            "pct": sf(x.get("f3")), "amount": sf(x.get("f6")),
            "turnover": sf(x.get("f8")), "vr": sf(x.get("f10")),
            "float_cap": sf(x.get("f21")) / 1e8,
            "main_net": sf(x.get("f62")), "main_ratio": sf(x.get("f184")),
            "industry": str(x.get("f100") or ""),
        })
    return res


def sina_flow_map():
    mp = {}
    for page in range(1, 6):
        url = (
            "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"MoneyFlow.ssl_bkzj_ssggzj?page={page}&num=80&sort=netamount&asc=0"
        )
        try:
            arr = parse_sina_js(http_text(url, "gbk", 10, "https://finance.sina.com.cn/"))
            if not arr:
                break
            for x in arr:
                if not isinstance(x, dict):
                    continue
                sym = str(x.get("symbol") or "")
                code = sym[-6:] if len(sym) >= 6 else str(x.get("code") or "")
                if not code:
                    continue
                net = sf(x.get("r0_net")) or sf(x.get("netamount"))
                if abs(net) < 1e6:
                    net *= 10000
                ratio = sf(x.get("r0_ratio"))
                mp[code] = {"main_net": net, "main_ratio": ratio}
        except Exception as e:
            print(f"新浪资金流{page}失败:", e)
            break
    print(f"新浪资金流映射 {len(mp)} 只")
    return mp


def stocks_sina_tencent():
    raw = {}
    for page in range(1, 6):
        url = (
            "http://vip.stock.finance.sina.com.cn/quotes_service/api/json_v2.php/"
            f"Market_Center.getHQNodeData?page={page}&num=80&sort=amount&asc=0&node=hs_a"
        )
        try:
            arr = parse_sina_js(http_text(url, "gbk", 10, "https://finance.sina.com.cn/"))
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
                    "code": code, "name": name,
                    "pct": sf(x.get("changepercent")),
                    "amount": sf(x.get("amount")),
                    "turnover": sf(x.get("turnoverratio")),
                    "vr": 1.0,
                    "float_cap": sf(x.get("nmc")) / 1e4,
                    "main_net": 0.0, "main_ratio": 0.0, "industry": "",
                }
        except Exception as e:
            print(f"新浪{page}页失败:", e)
            break
    if not raw:
        return []
    flow = sina_flow_map()
    for code, item in raw.items():
        if code in flow:
            item["main_net"] = flow[code]["main_net"]
            item["main_ratio"] = flow[code]["main_ratio"]
    codes = list(raw.keys())
    for i in range(0, len(codes), 60):
        batch = codes[i:i + 60]
        q = ",".join(tencent_prefix(c) for c in batch)
        try:
            txt = http_text(f"https://qt.gtimg.cn/q={q}", "gbk", 10, "https://gu.qq.com/")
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
    res = stocks_em()
    valid = sum(1 for x in res if abs(x["main_net"]) > 0)
    if res and valid > 10:
        print(f"个股：东财 {len(res)} 只，主力非零 {valid} 只")
        return res
    print("个股：切新浪+腾讯兜底")
    res = stocks_sina_tencent()
    valid = sum(1 for x in res if abs(x["main_net"]) > 0)
    print(f"个股：新浪+腾讯 {len(res)} 只，主力非零 {valid} 只")
    return res


# ================= K线 =================

def kline_em(code, days=130):
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
        f"secid={secid(code)}&klt=101&fqt=1&lmt={days}&end=20500101&ut={KLINE_UT}"
        "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
    )
    try:
        data = http_json(url, timeout=8)
        rows = []
        for k in (data.get("data") or {}).get("klines") or []:
            p = str(k).split(",")
            if len(p) >= 7:
                rows.append({
                    "open": sf(p[1]), "close": sf(p[2]),
                    "high": sf(p[3]), "low": sf(p[4]), "vol": sf(p[5]),
                })
        return rows
    except Exception:
        return []


def kline_tx(code, days=130):
    sym = tencent_prefix(code)
    url = f"https://web.ifzq.gtimg.cn/appstock/app/fqkline/get?param={sym},day,,,{days},qfq"
    try:
        data = http_json(url, timeout=8, ref="https://gu.qq.com/")
        node = (data.get("data") or {}).get(sym) or {}
        arr = node.get("qfqday") or node.get("day") or []
        rows = []
        for p in arr:
            if len(p) >= 6:
                rows.append({
                    "open": sf(p[1]), "close": sf(p[2]),
                    "high": sf(p[3]), "low": sf(p[4]), "vol": sf(p[5]),
                })
        return rows
    except Exception:
        return []


def fetch_kline(code):
    if code in KLINE_CACHE:
        return KLINE_CACHE[code]
    rows = kline_em(code)
    if len(rows) < 80:
        rows = kline_tx(code)
    KLINE_CACHE[code] = rows
    time.sleep(0.08)
    return rows


# ================= 漏斗形态 =================

def analyze_funnel(klines, cfg):
    if len(klines) < 80:
        return False, False, {}
    today, prev = klines[-1], klines[-2]
    flat_days = int(cfg.get("flat_days_default", 15))
    flat = klines[-(flat_days + 1):-1]
    hist = klines[-80:-(flat_days + 1)]
    if len(flat) < 5 or len(hist) < 12:
        return False, False, {}

    flat_high = max(x["high"] for x in flat)
    flat_low = min(x["low"] for x in flat)
    flat_avg_vol = sum(x["vol"] for x in flat) / len(flat)
    flat_amp = (flat_high - flat_low) / flat_low if flat_low > 0 else 9.9

    peak = max(x["high"] for x in hist)
    peak_idx = max(range(len(hist)), key=lambda i: hist[i]["high"])
    early_low = min(x["low"] for x in hist[:peak_idx + 1]) if peak_idx >= 0 else peak
    rise = (peak - early_low) / early_low if early_low > 0 else 0
    drop = (peak - flat_low) / peak if peak > 0 else 0
    drop_ratio = drop / rise if rise > 0 else 9.9

    closes = [x["close"] for x in klines]
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    ma20 = sum(closes[-20:]) / 20
    ma20_prev = sum(closes[-25:-5]) / 20
    ma60 = sum(closes[-60:]) / 60 if len(closes) >= 60 else closes[-1]
    ma_spread = (max(ma5, ma10, ma20) - min(ma5, ma10, ma20)) / ma20 if ma20 > 0 else 9.9
    bias60 = today["close"] / ma60 - 1 if ma60 > 0 else 9.9

    rng = today["high"] - today["low"]
    close_pos = (today["close"] - today["low"]) / rng if rng > 0 else 0.5
    pct = (today["close"] - prev["close"]) / prev["close"] * 100 if prev["close"] else 0

    peak_vol = max([x["vol"] for x in hist] + [x["vol"] for x in flat])
    shrink_ok = flat_avg_vol <= peak_vol * float(cfg.get("vol_shrink_ratio_max", 0.60))
    base_ok = (
        rise >= float(cfg.get("prior_rise_min", 0.10))
        and drop_ratio <= float(cfg.get("prior_drop_ratio_max", 0.55))
        and flat_low >= early_low * 0.97
        and flat_amp <= float(cfg.get("flat_amp_max", 0.15))
        and today["close"] >= ma20
        and ma20 >= ma20_prev * 0.995
        and close_pos >= 0.55
        and bias60 <= float(cfg.get("bias_ma60_max", 0.28))
    )

    info = {
        "flat_high": flat_high, "flat_low": flat_low,
        "flat_amp": flat_amp, "rise": rise, "drop": drop,
        "ma10": ma10, "ma20": ma20, "ma60": ma60,
        "pct": pct, "close_pos": close_pos,
        "breakout_vol_ratio": today["vol"] / flat_avg_vol if flat_avg_vol > 0 else 0,
    }

    if not base_ok:
        return False, False, info

    a_ok = (
        shrink_ok
        and ma_spread <= float(cfg.get("ma_spread_max", 0.05))
        and cfg.get("a_pct_range", [-2.0, 5.0])[0] <= pct <= cfg.get("a_pct_range", [-2.0, 5.0])[1]
        and flat_high * 0.94 <= today["close"] <= flat_high * 1.04
    )

    b_ok = False
    lookback = int(cfg.get("b_breakout_lookback_days", 5))
    recent = klines[-(lookback + 1):-1]
    breakout_idx = None
    for i, k in enumerate(recent):
        if k["high"] > flat_high * 1.02 and k["vol"] > flat_avg_vol * 1.15:
            breakout_idx = i
    if breakout_idx is not None:
        support = max(flat_high * float(cfg.get("b_support_tolerance", 0.97)), ma10)
        after = recent[breakout_idx + 1:]
        if all(k["low"] >= support for k in after) and today["low"] >= support * 0.98:
            if today["close"] > today["open"] and today["vol"] < recent[breakout_idx]["vol"] * float(cfg.get("b_pullback_vol_ratio", 0.85)):
                b_ok = True
                info["support"] = round(support, 2)
                info["mode"] = "突破后缩量回踩确认"

    if a_ok:
        info["support"] = round(max(flat_low * 0.97, ma20 * 0.98), 2)
        info["mode"] = "洗盘末端"
    return a_ok, b_ok, info


def load_state():
    if STATE_FILE.exists():
        try:
            obj = json.loads(STATE_FILE.read_text(encoding="utf-8"))
            if isinstance(obj, dict):
                obj.setdefault("a_pool", {})
                obj.setdefault("b_pool", {})
                obj.setdefault("removed", [])
                return obj
        except Exception:
            pass
    return {"a_pool": {}, "b_pool": {}, "removed": []}


def save_state(state):
    STATE_FILE.parent.mkdir(parents=True, exist_ok=True)
    state["removed"] = state.get("removed", [])[-30:]
    STATE_FILE.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def update_funnel(stocks, cfg):
    today = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d")
    state = load_state()
    smap = {s["code"]: s for s in stocks}
    cap_min, cap_max = cfg.get("float_cap_range", [20, 500])
    pmin, pmax = cfg.get("a_pct_range", [-2.0, 5.0])
    tmin, tmax = cfg.get("a_turnover_range", [1.5, 15.0])
    vrmin, vrmax = cfg.get("a_vr_range", [0.7, 2.0])
    ratio_min = float(cfg.get("a_main_ratio_min", 1.0))

    # 初筛需要查K线的股票
    prelim = []
    for s in stocks:
        if s["float_cap"] > 0 and not (cap_min <= s["float_cap"] <= cap_max):
            continue
        if not (pmin <= s["pct"] <= pmax):
            continue
        if not (tmin <= s["turnover"] <= tmax):
            continue
        if not (vrmin <= s["vr"] <= vrmax):
            continue
        if s["main_ratio"] < ratio_min:
            continue
        prelim.append(s)

    # 池子里的老股票也一起检查
    pool_codes = set(state["a_pool"].keys()) | set(state["b_pool"].keys())
    check_codes = [s["code"] for s in prelim[:int(cfg.get("max_kline_check", 80))]]
    for c in pool_codes:
        if c not in check_codes:
            check_codes.append(c)

    analyses = {}
    for code in check_codes:
        s = smap.get(code)
        if not s:
            # 不在今日活跃池，仍用K线检查支撑
            s = {"code": code, "name": state["a_pool"].get(code, state["b_pool"].get(code, {})).get("name", code), "pct": 0, "turnover": 0, "vr": 0, "main_ratio": 0, "industry": ""}
        klines = fetch_kline(code)
        a_ok, b_ok, info = analyze_funnel(klines, cfg)
        analyses[code] = (a_ok, b_ok, info, s)

    removed = []
    new_a = {}
    new_b = {}

    # 处理已有A池
    for code, rec in state["a_pool"].items():
        a_ok, b_ok, info, s = analyses.get(code, (False, False, {}, smap.get(code, {})))
        days = rec.get("days", 0) + 1
        support = rec.get("support", info.get("support", 0))
        close = fetch_kline(code)[-1]["close"] if fetch_kline(code) else 0
        weak = close < support * 0.98 if support else False
        if s and s.get("main_ratio", 0) < -2:
            weak = True
        if days > int(cfg.get("max_a_days", 15)) or weak:
            removed.append({"code": code, "name": rec.get("name", code), "from": "A池", "reason": "跌破支撑/资金流出/超期"})
            continue
        rec["days"] = days
        new_a[code] = rec

    # 处理已有B池
    for code, rec in state["b_pool"].items():
        a_ok, b_ok, info, s = analyses.get(code, (False, False, {}, smap.get(code, {})))
        days = rec.get("days", 0) + 1
        support = rec.get("support", info.get("support", 0))
        close = fetch_kline(code)[-1]["close"] if fetch_kline(code) else 0
        weak = close < support * 0.98 if support else False
        if days > int(cfg.get("max_b_days", 8)) or weak:
            removed.append({"code": code, "name": rec.get("name", code), "from": "B池", "reason": "跌破支撑/超期"})
            continue
        rec["days"] = days
        new_b[code] = rec

    # 新增/升级
    for code, (a_ok, b_ok, info, s) in analyses.items():
        if b_ok:
            new_a.pop(code, None)
            if code not in new_b:
                new_b[code] = {
                    "name": s.get("name", code), "days": 1,
                    "support": info.get("support", 0),
                    "mode": info.get("mode", ""), "entry_date": today,
                }
        elif a_ok and code not in new_b:
            if code not in new_a:
                new_a[code] = {
                    "name": s.get("name", code), "days": 1,
                    "support": info.get("support", 0),
                    "mode": info.get("mode", ""), "entry_date": today,
                }

    state["a_pool"] = new_a
    state["b_pool"] = new_b
    state["removed"] = (state.get("removed", []) + removed)[-30:]
    save_state(state)
    print(f"漏斗：A池 {len(new_a)} 只，B池 {len(new_b)} 只，移出 {len(removed)} 只")
    return state, removed


# ================= AI/飞书 =================

def call_ai(api_key, prompt, style):
    url = "https://api.deepseek.com/chat/completions"
    payload = {
        "model": "deepseek-chat",
        "temperature": 0.2,
        "max_tokens": 2000,
        "messages": [
            {"role": "system", "content": f"你是A股盘后复盘助手。只能基于给定数据分析，严禁编造。风格：{style}。"},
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
        raise RuntimeError(f"DeepSeek 异常: {data}")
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
        print("飞书:", resp.status, resp.read().decode("utf-8", errors="ignore"))


def main():
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("缺少 DEEPSEEK_API_KEY")
    webhook_full = os.getenv("FEISHU_WEBHOOK_REVIEW", "").strip() or os.getenv("FEISHU_WEBHOOK_7D", "").strip()
    secret_full = os.getenv("FEISHU_SECRET_REVIEW", "").strip() or os.getenv("FEISHU_SECRET_7D", "").strip()
    webhook_funnel = os.getenv("FEISHU_WEBHOOK_BREAKOUT", "").strip() or webhook_full
    secret_funnel = os.getenv("FEISHU_SECRET_BREAKOUT", "").strip() or secret_full
    if not webhook_full:
        raise SystemExit("缺少 FEISHU_WEBHOOK_REVIEW")

    cfg_full = load_cfg(FULL_CFG, FULL_DEFAULT)
    cfg_funnel = load_cfg(FUNNEL_CFG, FUNNEL_DEFAULT)

    top_n = int(cfg_full.get("top_boards", 5))
    boards = fetch_boards(top_n, float(cfg_full.get("min_board_net_inflow", 10000000)))
    hot_names = {b["name"] for b in boards}
    board_lines = [
        f"{i}. [{b['type']}] {b['name']} 涨{b['pct']:+.2f}% 主力{fmt(b['net'])} 领涨:{b['leader'] or '—'}"
        for i, b in enumerate(boards, 1)
    ]

    stocks = fetch_stocks()
    if not stocks:
        raise SystemExit("未获取到个股数据")

    # 第3个：全市场复盘
    cap_min, cap_max = cfg_full.get("float_cap_range", [20, 500])
    pmin, pmax = cfg_full.get("pct_chg_range", [-3, 10])
    tmin, tmax = cfg_full.get("turnover_range", [1, 25])
    vr_min = float(cfg_full.get("min_volume_ratio", 0.5))
    full_cands = [
        s for s in stocks
        if (s["float_cap"] <= 0 or cap_min <= s["float_cap"] <= cap_max)
        and pmin <= s["pct"] <= pmax
        and tmin <= s["turnover"] <= tmax
        and s["vr"] >= vr_min
        and s["main_net"] > 0
    ]
    full_cands.sort(key=lambda x: (x["main_ratio"], x["main_net"]), reverse=True)
    full_cands = full_cands[:int(cfg_full.get("max_candidates", 25))]
    full_lines = [
        f"{i}. {c['name']}({c['code']}) 涨{c['pct']:+.2f}% 换手{c['turnover']:.1f}% 量比{c['vr']:.2f} "
        f"流通{c['float_cap']:.0f}亿 主力{fmt(c['main_net'])}({c['main_ratio']:+.2f}%) 板块:{c['industry'] or '—'}"
        + ("(主线)" if c["industry"] in hot_names else "")
        for i, c in enumerate(full_cands, 1)
    ]
    print(f"全市场初筛 {len(full_cands)} 只")

    prompt_full = (
        "【全市场资金复盘】只根据下面数据分析。\n\n"
        f"【板块TOP{len(boards)}】\n" + ("\n".join(board_lines) if board_lines else "暂缺") + "\n\n"
        f"【个股初筛{len(full_cands)}只】\n" + ("\n".join(full_lines) if full_lines else "无") + "\n\n"
        "输出：1)3-5句资金主线与情绪；2)最多3个参考板块；3)次日观察池最多8只(只能从候选选)，"
        "每只写名称代码、板块、主力净流入/占比、量价特征、观察要点、风险。不要提龙虎榜/游资席位/连板；候选少如实说。"
    )
    try:
        full_text = call_ai(api_key, prompt_full, cfg_full.get("ai_style", FULL_DEFAULT["ai_style"]))
    except Exception as e:
        print("DeepSeek全市场失败:", e)
        full_text = "AI失败，规则摘要：\n" + "\n".join(full_lines[:10])
    bj_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    send_feishu(webhook_full, secret_full, f"🧭 全市场复盘与次日观察池 · {bj_now}", full_text, "indigo")

    # 第4个：漏斗跟踪
    state, removed = update_funnel(stocks, cfg_funnel)
    a_pool, b_pool = state["a_pool"], state["b_pool"]
    smap = {s["code"]: s for s in stocks}

    def render_pool(pool, limit, title, mode_label):
        if not pool:
            return f"**{title}**\n今日无"
        items = sorted(pool.items(), key=lambda kv: (-kv[1].get("days", 0), kv[0]))[:limit]
        lines = [f"**{title}（{len(pool)}只）**"]
        for code, rec in items:
            s = smap.get(code, {})
            lines.append(
                f"- {rec.get('name', code)}({code})｜入池{rec.get('days', 1)}天｜"
                f"今日{s.get('pct', 0):+.2f}% 换手{s.get('turnover', 0):.1f}% 量比{s.get('vr', 0):.2f} "
                f"主力占比{s.get('main_ratio', 0):+.2f}%｜支撑{rec.get('support', 0)}｜{rec.get('mode', mode_label)}"
            )
        return "\n".join(lines)

    funnel_text = (
        f"**统计日期**：{datetime.now(timezone(timedelta(hours=8))).strftime('%Y-%m-%d')}\n"
        "说明：A池=洗盘末端观察；B池=突破后回踩确认；跌破支撑/资金流出/超期自动移出。\n\n"
        + render_pool(a_pool, int(cfg_funnel.get("a_list_size", 12)), "🟡 A池·洗盘末端观察", "洗盘末端")
        + "\n\n"
        + render_pool(b_pool, int(cfg_funnel.get("b_list_size", 8)), "🟢 B池·强势回踩确认", "回踩确认")
        + "\n\n"
    )
    if removed:
        funnel_text += "**🔴 今日移出**\n" + "\n".join(
            f"- {r['name']}({r['code']})｜{r['from']}｜{r['reason']}" for r in removed[:int(cfg_funnel.get("removed_list_size", 8))]
        )
    else:
        funnel_text += "**🔴 今日移出**\n无"

    send_feishu(webhook_funnel, secret_funnel, f"🧭 洗盘末端→回踩确认漏斗 · {bj_now}", funnel_text, "turquoise")


if __name__ == "__main__":
    main()

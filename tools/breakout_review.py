import os
import json
import time
import hmac
import hashlib
import base64
import urllib.request
import urllib.parse
from pathlib import Path
from datetime import datetime, timezone, timedelta

ROOT = Path(__file__).resolve().parent.parent
CONFIG_PATH = ROOT / "config" / "breakout_config.json"

DEFAULT_CONFIG = {
    "float_cap_range": [20, 500],
    "pct_chg_range": [1.5, 8.5],
    "turnover_range": [1.5, 20],
    "min_volume_ratio": 0.8,
    "main_net_min": 10000000,
    "main_ratio_min": 2.0,
    "flat_days": 15,
    "flat_amp_max": 0.12,
    "prior_rise_min": 0.12,
    "prior_drop_min": 0.08,
    "breakout_ratio": 0.995,
    "vol_expand_min": 1.2,
    "top_boards": 5,
    "max_kline_check": 60,
    "max_candidates": 20,
    "watchlist_size": 8,
    "ai_style": "稳健复盘，只基于给定数据分析，禁止编造；重点解释前期涨跌、横盘整理、放量突破和主力净流入，不依赖龙虎榜",
}

HOSTS = [
    "https://push2.eastmoney.com",
    "https://82.push2.eastmoney.com",
    "https://push2delay.eastmoney.com",
]
UT = "fa5fd1943c7b386f172d6893dbfba10b"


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


def http_get_json(url, timeout=15):
    req = urllib.request.Request(
        url,
        headers={
            "User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X)",
            "Referer": "https://quote.eastmoney.com/",
        },
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        return json.loads(resp.read().decode("utf-8", errors="ignore"))


def eastmoney_clist(params):
    for host in HOSTS:
        try:
            url = host + "/api/qt/clist/get?" + urllib.parse.urlencode(params)
            data = http_get_json(url)
            diff = (data.get("data") or {}).get("diff") or []
            if isinstance(diff, dict):
                diff = list(diff.values())
            if diff:
                return diff
        except Exception as e:
            print("东财接口失败:", host, e)
            time.sleep(0.3)
    return []


def load_config():
    cfg = dict(DEFAULT_CONFIG)
    if CONFIG_PATH.exists():
        try:
            loaded = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(loaded, dict):
                cfg.update(loaded)
        except Exception as e:
            print("配置读取失败，使用默认配置:", e)
    return cfg


def fetch_boards(sector_type, top_n):
    fs = "m:90+t:2" if sector_type == "industry" else "m:90+t:3"
    params = {
        "pn": 1,
        "pz": 30,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "ut": UT,
        "fid": "f62",
        "fs": fs,
        "fields": "f12,f14,f3,f62,f128",
    }
    diff = eastmoney_clist(params)
    rows = []
    for x in diff:
        net = sf(x.get("f62"))
        if net <= 0:
            continue
        rows.append({
            "name": str(x.get("f14") or ""),
            "code": str(x.get("f12") or ""),
            "pct": sf(x.get("f3")),
            "net": net,
            "leader": str(x.get("f128") or ""),
            "type": "行业" if sector_type == "industry" else "概念",
        })
    rows.sort(key=lambda x: x["net"], reverse=True)
    return rows[:top_n]


def fetch_stock_pool(pages=3, page_size=300):
    pool = {}
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    fields = "f12,f14,f3,f6,f8,f10,f20,f21,f100"
    for fid in ("f62", "f6"):
        for pn in range(1, pages + 1):
            params = {
                "pn": pn,
                "pz": page_size,
                "po": 1,
                "np": 1,
                "fltt": 2,
                "invt": 2,
                "ut": UT,
                "fid": fid,
                "fs": fs,
                "fields": fields,
            }
            diff = eastmoney_clist(params)
            if not diff:
                break
            for x in diff:
                code = str(x.get("f12") or "").strip()
                if not code:
                    continue
                pool[code] = x
            time.sleep(0.15)
    return list(pool.values())


def fetch_moneyflow_map(pages=4, page_size=300):
    mp = {}
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    fields = "f12,f62,f184"
    for pn in range(1, pages + 1):
        params = {
            "pn": pn,
            "pz": page_size,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "ut": UT,
            "fid": "f62",
            "fs": fs,
            "fields": fields,
        }
        diff = eastmoney_clist(params)
        if not diff:
            break
        for x in diff:
            code = str(x.get("f12") or "").strip()
            if code:
                mp[code] = {
                    "net": sf(x.get("f62")),
                    "ratio": sf(x.get("f184")),
                }
        time.sleep(0.15)
    return mp


def secid_of(code):
    if code.startswith(("6", "9", "5")):
        return f"1.{code}"
    return f"0.{code}"


def fetch_kline(code, days=75):
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
        f"secid={secid_of(code)}&klt=101&fqt=1&lmt={days}&end=20500101&ut={UT}"
        "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
    )
    try:
        data = http_get_json(url, timeout=12)
        klines = (data.get("data") or {}).get("klines") or []
        rows = []
        for k in klines:
            p = str(k).split(",")
            if len(p) < 7:
                continue
            rows.append({
                "date": p[0],
                "open": sf(p[1]),
                "close": sf(p[2]),
                "high": sf(p[3]),
                "low": sf(p[4]),
                "vol": sf(p[5]),
                "amount": sf(p[6]),
            })
        return rows
    except Exception:
        return []


def check_pattern(klines, cfg):
    flat_days = int(cfg.get("flat_days", 15))
    if len(klines) < 45:
        return False, "K线不足"

    today = klines[-1]
    prev = klines[-2]
    flat = klines[-(flat_days + 1):-1]
    hist = klines[-60:-(flat_days + 1)]

    if len(flat) < 8 or len(hist) < 12:
        return False, "窗口不足"

    flat_high = max(x["high"] for x in flat)
    flat_low = min(x["low"] for x in flat)
    flat_close_max = max(x["close"] for x in flat)
    flat_avg_vol = sum(x["vol"] for x in flat) / len(flat)

    flat_amp = (flat_high - flat_low) / flat_low if flat_low > 0 else 9.9
    if flat_amp > float(cfg.get("flat_amp_max", 0.12)):
        return False, f"横盘振幅过大{flat_amp:.2%}"

    peak = max(x["high"] for x in hist)
    peak_idx = max(range(len(hist)), key=lambda i: hist[i]["high"])
    early_slice = hist[:peak_idx + 1]
    early_low = min(x["low"] for x in early_slice) if early_slice else peak

    rise = (peak - early_low) / early_low if early_low > 0 else 0
    drop = (peak - flat_low) / peak if peak > 0 else 0

    if rise < float(cfg.get("prior_rise_min", 0.12)):
        return False, f"前期涨幅不足{rise:.1%}"
    if drop < float(cfg.get("prior_drop_min", 0.08)):
        return False, f"回撤不足{drop:.1%}"

    closes = [x["close"] for x in klines]
    ma5 = sum(closes[-5:]) / 5
    ma10 = sum(closes[-10:]) / 10
    ma20 = sum(closes[-20:]) / 20
    ma5_prev = sum(closes[-6:-1]) / 5

    breakout = today["close"] >= flat_close_max * float(cfg.get("breakout_ratio", 0.995))
    is_yang = today["close"] > today["open"]
    above_ma20 = today["close"] >= ma20
    ma_turn = ma5 >= ma10 * 0.995 and ma5 >= ma5_prev
    vol_expand = today["vol"] >= flat_avg_vol * float(cfg.get("vol_expand_min", 1.2))
    pct = (today["close"] - prev["close"]) / prev["close"] * 100 if prev["close"] else 0

    pct_min, pct_max = cfg.get("pct_chg_range", [1.5, 8.5])
    if not (pct_min <= pct <= pct_max):
        return False, f"今日涨幅{pct:.2f}%不在启动区间"
    if not is_yang:
        return False, "今日非阳线"
    if not above_ma20:
        return False, "未站上MA20"
    if not ma_turn:
        return False, "MA5未拐头向上"
    if not breakout:
        return False, "未突破横盘上沿"
    if not vol_expand:
        return False, "量能未放大"
    if today["close"] > flat_high * 1.10:
        return False, "涨幅偏离横盘上沿过大"

    return True, {
        "flat_days": flat_days,
        "flat_amp": flat_amp,
        "rise": rise,
        "drop": drop,
        "vol_expand": (today["vol"] / flat_avg_vol) if flat_avg_vol > 0 else 0,
        "ma5": ma5,
        "ma10": ma10,
        "ma20": ma20,
        "flat_high": flat_high,
        "flat_close_max": flat_close_max,
    }


def call_deepseek(api_key, prompt, style):
    url = "https://api.deepseek.com/chat/completions"
    payload = {
        "model": "deepseek-chat",
        "temperature": 0.2,
        "max_tokens": 2400,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是A股盘后复盘助手。只能基于用户提供的数据分析，"
                    "严禁编造数据、金额、席位或股票。不要主动引用龙虎榜。"
                    f"风格：{style}。使用简体中文，分段清楚。"
                ),
            },
            {"role": "user", "content": prompt},
        ],
    }
    req = urllib.request.Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={
            "Content-Type": "application/json",
            "Authorization": f"Bearer {api_key}",
        },
    )
    with urllib.request.urlopen(req, timeout=60) as resp:
        data = json.loads(resp.read().decode("utf-8", errors="ignore"))
    choices = data.get("choices") or []
    if not choices:
        raise RuntimeError(f"DeepSeek 返回异常: {data}")
    return str((choices[0].get("message") or {}).get("content") or "").strip()


def send_feishu(webhook, secret, title, text):
    chunks = []
    buf = []
    cur = 0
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
    elements.append({
        "tag": "markdown",
        "content": "规则初筛+AI整理，仅作复盘参考，不构成投资建议。",
    })

    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "turquoise",
            "title": {"tag": "plain_text", "content": title},
        },
        "elements": elements,
    }
    payload = {"msg_type": "interactive", "card": card}
    if secret:
        ts = str(int(time.time()))
        string_to_sign = f"{ts}\n{secret}"
        code = hmac.new(string_to_sign.encode("utf-8"), digestmod=hashlib.sha256).digest()
        payload["timestamp"] = ts
        payload["sign"] = base64.b64encode(code).decode("utf-8")

    req = urllib.request.Request(
        webhook,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Content-Type": "application/json; charset=utf-8"},
    )
    with urllib.request.urlopen(req, timeout=20) as resp:
        print("飞书发送:", resp.status, resp.read().decode("utf-8", errors="ignore"))


def main():
    cfg = load_config()
    api_key = os.getenv("DEEPSEEK_API_KEY", "").strip()
    if not api_key:
        raise SystemExit("缺少 DEEPSEEK_API_KEY")

    webhook = (
        os.getenv("FEISHU_WEBHOOK_BREAKOUT", "").strip()
        or os.getenv("FEISHU_WEBHOOK_REVIEW", "").strip()
        or os.getenv("FEISHU_WEBHOOK_7D", "").strip()
    )
    secret = (
        os.getenv("FEISHU_SECRET_BREAKOUT", "").strip()
        or os.getenv("FEISHU_SECRET_REVIEW", "").strip()
        or os.getenv("FEISHU_SECRET_7D", "").strip()
    )
    if not webhook:
        raise SystemExit("缺少 FEISHU_WEBHOOK_BREAKOUT")

    top_n = int(cfg.get("top_boards", 5))
    industry_boards = fetch_boards("industry", top_n)
    concept_boards = fetch_boards("concept", top_n)
    all_boards = sorted(industry_boards + concept_boards, key=lambda x: x["net"], reverse=True)[:top_n]
    hot_board_names = {b["name"] for b in all_boards}

    stocks_raw = fetch_stock_pool(pages=3, page_size=300)
    flow_map = fetch_moneyflow_map(pages=4, page_size=300)
    print(f"行情池{len(stocks_raw)}只，资金流{len(flow_map)}只")

    cap_min, cap_max = cfg.get("float_cap_range", [20, 500])
    pct_min, pct_max = cfg.get("pct_chg_range", [1.5, 8.5])
    to_min, to_max = cfg.get("turnover_range", [1.5, 20])
    min_vr = float(cfg.get("min_volume_ratio", 0.8))
    main_net_min = float(cfg.get("main_net_min", 10000000))
    main_ratio_min = float(cfg.get("main_ratio_min", 2.0))

    prelim = []
    for x in stocks_raw:
        code = str(x.get("f12") or "").strip()
        name = str(x.get("f14") or "").strip()
        if not code or not name or "ST" in name.upper():
            continue
        pct = sf(x.get("f3"))
        turnover = sf(x.get("f8"))
        vr = sf(x.get("f10"))
        float_cap = sf(x.get("f21")) / 1e8
        amount = sf(x.get("f6"))
        industry = str(x.get("f100") or "")
        flow = flow_map.get(code)
        if not flow:
            continue
        main_net = sf(flow.get("net"))
        main_ratio = sf(flow.get("ratio"))

        if float_cap > 0 and not (cap_min <= float_cap <= cap_max):
            continue
        if not (pct_min <= pct <= pct_max):
            continue
        if not (to_min <= turnover <= to_max):
            continue
        if vr < min_vr:
            continue
        if main_net < main_net_min or main_ratio < main_ratio_min:
            continue

        prelim.append({
            "code": code,
            "name": name,
            "pct": pct,
            "turnover": turnover,
            "vr": vr,
            "float_cap": float_cap,
            "amount": amount,
            "industry": industry,
            "main_net": main_net,
            "main_ratio": main_ratio,
        })

    prelim.sort(key=lambda x: (x["main_ratio"], x["main_net"]), reverse=True)
    print(f"资金/量价初筛 {len(prelim)} 只")

    max_check = int(cfg.get("max_kline_check", 60))
    candidates = []
    for item in prelim[:max_check]:
        klines = fetch_kline(item["code"])
        ok, info = check_pattern(klines, cfg)
        if not ok:
            continue
        item["pattern"] = info
        item["sector_ref"] = "主线参考" if item["industry"] in hot_board_names else "非主线"
        candidates.append(item)
        time.sleep(0.1)

    candidates.sort(key=lambda x: (x["main_ratio"], x["pattern"]["vol_expand"], x["main_net"]), reverse=True)
    candidates = candidates[:int(cfg.get("max_candidates", 20))]
    print(f"横盘启动形态通过 {len(candidates)} 只")

    board_lines = [
        f"{i}. [{b['type']}] {b['name']} 涨{b['pct']:+.2f}% 主力{fmt(b['net'])} 领涨:{b['leader'] or '—'}"
        for i, b in enumerate(all_boards, 1)
    ]

    cand_lines = []
    for i, c in enumerate(candidates, 1):
        p = c["pattern"]
        cand_lines.append(
            f"{i}. {c['name']}({c['code']}) 涨{c['pct']:+.2f}% 换手{c['turnover']:.1f}% 量比{c['vr']:.2f} "
            f"流通{c['float_cap']:.0f}亿 主力{fmt(c['main_net'])}(占比{c['main_ratio']:+.2f}%) "
            f"板块:{c['industry'] or '—'}({c['sector_ref']}) | "
            f"形态:前期涨{p['rise']*100:.0f}%→回撤{p['drop']*100:.0f}%→横盘{p['flat_days']}天振幅{p['flat_amp']*100:.1f}%→"
            f"今日放量{p['vol_expand']:.2f}倍突破横盘上沿"
        )

    prompt = (
        "【复盘任务】请根据以下硬筛选出的“上涨→回落→横盘→今日启动+主力资金净流入”候选股做复盘。\n"
        "板块只作为参考加分项，不是硬性条件，禁止因为不在主线就否定个股。\n\n"
        f"【一、今日资金净流入靠前板块（仅参考）】\n"
        + ("\n".join(board_lines) if board_lines else "无") + "\n\n"
        f"【二、横盘启动+资金净流入候选（共{len(candidates)}只）】\n"
        + ("\n".join(cand_lines) if cand_lines else "今日无符合形态的股票") + "\n\n"
        "【输出要求】\n"
        "1. 先用3-5句总结今天候选股的整体特征：主力资金强度、所属板块是否集中、启动质量。\n"
        "2. 列出今日资金关注度较高的参考板块（最多3个），只作背景。\n"
        f"3. 给出次日观察池（最多{cfg.get('watchlist_size', 8)}只，只能从上面候选股里选，不要新增），"
        "每只写：名称代码、板块及是否主线参考、主力净流入和净占比、前期涨跌/回撤/横盘/放量突破特征、"
        "次日观察要点（比如是否守住突破位/横盘上沿）、风险提示。\n"
        "4. 不要提龙虎榜、游资席位、连板。\n"
        "5. 如果候选很少或为0，要如实说明，不要硬凑。"
    )

    try:
        analysis = call_deepseek(api_key, prompt, cfg.get("ai_style", DEFAULT_CONFIG["ai_style"]))
    except Exception as e:
        print("DeepSeek 调用失败，降级为规则摘要:", e)
        analysis = "（AI 调用失败，以下为规则摘要）\n\n**参考板块**\n" + "\n".join(board_lines[:5]) + "\n\n**横盘启动候选**\n" + "\n".join(cand_lines[:10])

    bj_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    send_feishu(webhook, secret, f"🧭 横盘启动+资金流入复盘 · {bj_now}", analysis)


if __name__ == "__main__":
    main()

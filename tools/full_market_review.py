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
CONFIG_PATH = ROOT / "config" / "review_config.json"
HISTORY_DIR = ROOT / "history"

DEFAULT_CONFIG = {
    "market_cap_range": [20, 500],
    "pct_chg_range": [-3, 10],
    "turnover_range": [1, 25],
    "min_volume_ratio": 0.5,
    "require_ma_bullish": False,
    "min_board_net_inflow": 10000000,
    "top_boards": 5,
    "max_candidates": 25,
    "watchlist_size": 8,
    "ai_style": "稳健复盘，只基于给定数据分析，禁止编造数据；输出简洁，适合手机阅读",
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
    last_err = None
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
            last_err = e
            time.sleep(0.3)
    if last_err:
        print("东财接口失败:", last_err)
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


def fetch_boards(sector_type, min_net, top_n):
    fs = "m:90+t:2" if sector_type == "industry" else "m:90+t:3"
    params = {
        "pn": 1,
        "pz": 50,
        "po": 1,
        "np": 1,
        "fltt": 2,
        "invt": 2,
        "ut": UT,
        "fid": "f62",
        "fs": fs,
        "fields": "f12,f14,f3,f62,f184,f128,f136",
    }
    diff = eastmoney_clist(params)
    result = []
    for x in diff:
        net = sf(x.get("f62"))
        if net < min_net:
            continue
        result.append({
            "name": str(x.get("f14") or ""),
            "code": str(x.get("f12") or ""),
            "pct": sf(x.get("f3")),
            "net": net,
            "leader": str(x.get("f128") or ""),
            "type": "行业" if sector_type == "industry" else "概念",
        })
    result.sort(key=lambda x: x["net"], reverse=True)
    print(f"板块[{sector_type}] 原始{len(diff)} 达标{len(result)}")
    return result[:top_n]


def fetch_active_stocks(pages=3, page_size=300):
    all_items = []
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    fields = "f12,f14,f2,f3,f6,f8,f10,f20,f21,f100"
    for pn in range(1, pages + 1):
        params = {
            "pn": pn,
            "pz": page_size,
            "po": 1,
            "np": 1,
            "fltt": 2,
            "invt": 2,
            "ut": UT,
            "fid": "f6",
            "fs": fs,
            "fields": fields,
        }
        diff = eastmoney_clist(params)
        if not diff:
            break
        all_items.extend(diff)
        time.sleep(0.2)
    print(f"个股行情原始抓取 {len(all_items)} 只")
    return all_items


def fetch_moneyflow_map(pages=3, page_size=300):
    mp = {}
    fs = "m:0+t:6,m:0+t:80,m:1+t:2,m:1+t:23"
    fields = "f12,f14,f62,f184"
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
            if not code:
                continue
            mp[code] = {
                "net": sf(x.get("f62")),
                "ratio": sf(x.get("f184")),
            }
        time.sleep(0.2)
    print(f"资金流映射抓取 {len(mp)} 只")
    return mp


def secid_of(code):
    if code.startswith(("6", "9", "5")):
        return f"1.{code}"
    return f"0.{code}"


def check_ma_bullish(code):
    url = (
        "https://push2his.eastmoney.com/api/qt/stock/kline/get?"
        f"secid={secid_of(code)}&klt=101&fqt=1&lmt=30&end=20500101&ut={UT}"
        "&fields1=f1,f2,f3,f4,f5,f6&fields2=f51,f52,f53,f54,f55,f56,f57"
    )
    try:
        data = http_get_json(url, timeout=12)
        klines = (data.get("data") or {}).get("klines") or []
        closes = []
        for k in klines:
            parts = str(k).split(",")
            if len(parts) >= 3:
                closes.append(sf(parts[2]))
        if len(closes) < 20:
            return False, None
        ma5 = sum(closes[-5:]) / 5
        ma10 = sum(closes[-10:]) / 10
        ma20 = sum(closes[-20:]) / 20
        ok = (ma5 >= ma10 >= ma20) and (closes[-1] >= ma20)
        return ok, {"ma5": ma5, "ma10": ma10, "ma20": ma20}
    except Exception:
        return False, None


def load_lhb_context():
    files = sorted(HISTORY_DIR.glob("*.json"))
    if not files:
        return {}, None
    context = {}
    latest_date = None
    for f in files[-7:]:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
            if not latest_date:
                latest_date = obj.get("trade_date") or f.stem
            for k, v in obj.items():
                if isinstance(v, list):
                    items = [x for x in v if isinstance(x, dict) and ("code" in x or "name" in x) and "net" in x]
                    if items:
                        for x in items:
                            code = str(x.get("code") or "").strip()
                            name = str(x.get("name") or "").strip()
                            net = sf(x.get("net"))
                            key = code or name
                            if not key:
                                continue
                            rec = context.setdefault(key, {"name": name, "nets": []})
                            if name:
                                rec["name"] = name
                            rec["nets"].append(net)
                        break
        except Exception:
            pass
    for rec in context.values():
        nets = rec["nets"]
        rec["total"] = sum(nets)
        rec["in_days"] = sum(1 for n in nets if n > 0)
        rec["out_days"] = sum(1 for n in nets if n < 0)
    return context, latest_date


def call_deepseek(api_key, prompt, style):
    url = "https://api.deepseek.com/chat/completions"
    payload = {
        "model": "deepseek-chat",
        "temperature": 0.2,
        "max_tokens": 1400,
        "messages": [
            {
                "role": "system",
                "content": (
                    "你是A股盘后复盘助手。只能基于用户提供的数据进行分析，"
                    "严禁编造不存在的数据、金额、席位或股票。"
                    f"风格要求：{style}。使用简体中文，分段清楚。"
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
    lines = text.splitlines()
    buf = []
    cur_len = 0
    for line in lines:
        if cur_len + len(line) + 1 > 1200 and buf:
            chunks.append("\n".join(buf))
            buf = [line]
            cur_len = len(line)
        else:
            buf.append(line)
            cur_len += len(line) + 1
    if buf:
        chunks.append("\n".join(buf))

    elements = [{"tag": "markdown", "content": c} for c in chunks[:8]]
    elements.append({
        "tag": "markdown",
        "content": "数据来自公开接口与规则初筛，AI 研判仅供复盘参考，不构成投资建议。",
    })

    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "indigo",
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
        os.getenv("FEISHU_WEBHOOK_REVIEW", "").strip()
        or os.getenv("FEISHU_WEBHOOK_7D", "").strip()
    )
    secret = (
        os.getenv("FEISHU_SECRET_REVIEW", "").strip()
        or os.getenv("FEISHU_SECRET_7D", "").strip()
    )
    if not webhook:
        raise SystemExit("缺少 FEISHU_WEBHOOK_REVIEW（或 FEISHU_WEBHOOK_7D）")

    top_n = int(cfg.get("top_boards", 5))
    min_board_net = float(cfg.get("min_board_net_inflow", 10000000))

    industry_boards = fetch_boards("industry", min_board_net, top_n)
    concept_boards = fetch_boards("concept", min_board_net, top_n)
    all_boards = sorted(industry_boards + concept_boards, key=lambda x: x["net"], reverse=True)[:top_n]

    stocks_raw = fetch_active_stocks(pages=3, page_size=300)
    flow_map = fetch_moneyflow_map(pages=3, page_size=300)

    cap_min, cap_max = cfg.get("market_cap_range", [20, 500])
    pct_min, pct_max = cfg.get("pct_chg_range", [-3, 10])
    to_min, to_max = cfg.get("turnover_range", [1, 25])
    min_vr = float(cfg.get("min_volume_ratio", 0.5))
    require_ma = bool(cfg.get("require_ma_bullish", False))

    candidates = []
    for x in stocks_raw:
        code = str(x.get("f12") or "").strip()
        name = str(x.get("f14") or "").strip()
        if not code or not name:
            continue
        pct = sf(x.get("f3"))
        turnover = sf(x.get("f8"))
        vr = sf(x.get("f10"))
        float_cap = sf(x.get("f21")) / 1e8
        amount = sf(x.get("f6"))
        flow = flow_map.get(code, {})
        main_net = sf(flow.get("net"))

        if float_cap > 0 and not (cap_min <= float_cap <= cap_max):
            continue
        if not (pct_min <= pct <= pct_max):
            continue
        if not (to_min <= turnover <= to_max):
            continue
        if vr < min_vr:
            continue

        candidates.append({
            "code": code,
            "name": name,
            "pct": pct,
            "turnover": turnover,
            "vr": vr,
            "float_cap": float_cap,
            "main_net": main_net,
            "amount": amount,
            "industry": str(x.get("f100") or ""),
        })

    if any(abs(c["main_net"]) > 0 for c in candidates):
        candidates = [c for c in candidates if c["main_net"] > 0]

    candidates.sort(key=lambda x: (x["main_net"], x["amount"]), reverse=True)
    max_cand = int(cfg.get("max_candidates", 25))
    candidates = candidates[:max_cand]
    print(f"规则初筛候选 {len(candidates)} 只")

    if require_ma and candidates:
        passed = []
        for item in candidates[:25]:
            ok, ma_info = check_ma_bullish(item["code"])
            if ok:
                item["ma"] = ma_info
                passed.append(item)
            time.sleep(0.08)
        if passed:
            candidates = passed

    lhb_ctx, lhb_date = load_lhb_context()
    for item in candidates:
        rec = lhb_ctx.get(item["code"]) or lhb_ctx.get(item["name"])
        if rec:
            item["lhb_total"] = rec.get("total", 0)
            item["lhb_in"] = rec.get("in_days", 0)
            item["lhb_out"] = rec.get("out_days", 0)

    board_lines = []
    for i, b in enumerate(all_boards, 1):
        board_lines.append(
            f"{i}. [{b['type']}] {b['name']} 涨{b['pct']:+.2f}% 主力{fmt(b['net'])} 领涨:{b['leader'] or '—'}"
        )

    cand_lines = []
    for i, c in enumerate(candidates, 1):
        lhb_txt = ""
        if "lhb_total" in c:
            lhb_txt = f"｜龙虎榜7日{fmt(c['lhb_total'])}({c['lhb_in']}入{c['lhb_out']}出)"
        cand_lines.append(
            f"{i}. {c['name']}({c['code']}) 涨{c['pct']:+.2f}% 换手{c['turnover']:.1f}% "
            f"量比{c['vr']:.2f} 流通{c['float_cap']:.0f}亿 主力{fmt(c['main_net'])} "
            f"成交{fmt(c['amount']).lstrip('+')} 板块:{c['industry'] or '—'}{lhb_txt}"
        )

    prompt = (
        f"【复盘任务】请基于以下真实数据做盘后复盘，给出次日观察池。\n"
        f"【龙虎榜日期参考】{lhb_date or '无'}\n\n"
        f"【一、活跃/主力净流入板块 TOP{len(all_boards)}】\n"
        + ("\n".join(board_lines) if board_lines else "无符合条件板块") + "\n\n"
        f"【二、规则初筛候选个股（共{len(candidates)}只）】\n"
        + ("\n".join(cand_lines) if cand_lines else "无符合条件个股") + "\n\n"
        f"【输出要求】\n"
        f"1. 先用3-5句话总结今日资金主线与短线情绪（只能基于上面数据）。\n"
        f"2. 列出今天最强主线板块（最多3个）及理由。\n"
        f"3. 给出次日观察池（最多{cfg.get('watchlist_size', 8)}只，只能从上面候选个股里选，不能新增股票），"
        f"每只写：名称代码、所属板块、为什么进观察池、量能/图形/龙虎榜特征、次日观察要点、风险提示。\n"
        f"4. 如果候选股很少或数据不足，要明确说明，不要硬凑。"
    )

    try:
        analysis = call_deepseek(api_key, prompt, cfg.get("ai_style", DEFAULT_CONFIG["ai_style"]))
    except Exception as e:
        print("DeepSeek 调用失败，降级为规则摘要:", e)
        analysis = "（AI 调用失败，以下为规则初筛摘要）\n\n**主线板块**\n" + "\n".join(board_lines[:5]) + "\n\n**候选个股**\n" + "\n".join(cand_lines[:10])

    bj_now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    title = f"🧭 全市场复盘与次日观察池 · {bj_now}"
    send_feishu(webhook, secret, title, analysis)


if __name__ == "__main__":
    main()

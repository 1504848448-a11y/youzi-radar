import os
import json
import hmac
import hashlib
import base64
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
HISTORY_DIR = ROOT / "history"

BLOCKS = ["▁", "▂", "▃", "▄", "▅", "▆", "▇", "█"]


def fmt(val):
    if val is None:
        return "—"
    if val == 0:
        return "0"
    if abs(val) >= 1e8:
        return f"{val / 1e8:+.2f}亿"
    if abs(val) >= 1e4:
        return f"{val / 1e4:+.0f}万"
    return f"{val:+.0f}"


def load_history(days=7):
    files = sorted(HISTORY_DIR.glob("*.json"))
    result = []
    for f in files[-days:]:
        try:
            obj = json.loads(f.read_text(encoding="utf-8"))
            obj["_file"] = f.name
            result.append(obj)
        except Exception:
            pass
    return result


def extract_stocks(obj):
    candidates = []
    for k, v in obj.items():
        if isinstance(v, list):
            items = []
            for x in v:
                if isinstance(x, dict) and ("code" in x or "name" in x) and "net" in x:
                    try:
                        net_val = float(x.get("net") or 0)
                    except Exception:
                        net_val = 0.0
                    items.append((x, net_val))
            if items:
                score = sum(abs(n) for _, n in items)
                if score > 0:
                    candidates.append((score, len(items), k, items))
    if not candidates:
        return {}
    candidates.sort(key=lambda x: (x[0], x[1]), reverse=True)
    res = {}
    for x, net_val in candidates[0][3]:
        code = str(x.get("code", "") or "").strip()
        name = str(x.get("name", "") or code).strip()
        key = code or name
        if not key:
            continue
        res[key] = {"name": name or key, "net": net_val}
    return res


def trend_tag(vals):
    last = vals[-1]
    streak = 0
    sign = 1 if last > 0 else (-1 if last < 0 else 0)
    if sign != 0:
        for v in reversed(vals):
            if (sign > 0 and v > 0) or (sign < 0 and v < 0):
                streak += 1
            else:
                break
    total = sum(vals)
    prev_total = sum(vals[:-1])
    if all(v > 0 for v in vals):
        return "7日全流入"
    if all(v < 0 for v in vals):
        return "7日全流出"
    if streak >= 3:
        return f"连续{streak}日" + ("流入" if sign > 0 else "流出")
    if prev_total > 0 and last < 0:
        return "累计流入·今日转流出"
    if prev_total < 0 and last > 0:
        return "累计流出·今日转流入"
    if total > 0 and last < 0:
        return "流入转分歧"
    if total < 0 and last > 0:
        return "流出转回流"
    return "多空震荡"


def mini_chart(vals):
    max_abs = max([abs(v) for v in vals if v is not None] + [1.0])
    parts = []
    for v in vals:
        if v is None:
            parts.append("⬜▁")
        elif v > 0:
            idx = min(7, max(0, int(round(abs(v) / max_abs * 7))))
            parts.append("🟥" + BLOCKS[idx])
        elif v < 0:
            idx = min(7, max(0, int(round(abs(v) / max_abs * 7))))
            parts.append("🟩" + BLOCKS[idx])
        else:
            parts.append("⬜▁")
    return " ".join(parts)


def render_stock(idx, item, dates):
    chart = mini_chart(item["vals_raw"])
    amounts = []
    for d, v in zip(dates, item["vals_raw"]):
        short_d = d[5:] if len(d) >= 5 else d
        if v is None:
            amounts.append(f"{short_d} —")
        else:
            amounts.append(f"{short_d} {fmt(v)}")
    return (
        f"**{idx}. {item['name']}**｜7日累计 {fmt(item['total'])}｜"
        f"{item['in_days']}入{item['out_days']}出｜{item['tag']}\n"
        f"图：{chart}\n"
        f"额：{' ｜ '.join(amounts)}"
    )


def send_feishu(webhook, secret, card):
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
        print(resp.status, resp.read().decode("utf-8"))


def main():
    webhook = os.getenv("FEISHU_WEBHOOK_7D", "").strip()
    secret = os.getenv("FEISHU_SECRET_7D", "").strip()
    if not webhook:
        raise SystemExit("缺少 FEISHU_WEBHOOK_7D")

    raw_days = load_history(7)
    if len(raw_days) < 2:
        raise SystemExit("history 中交易日不足")

    dates = [
        d.get("trade_date") or d.get("_file", "").replace(".json", "")
        for d in raw_days
    ]
    day_stocks = [extract_stocks(d) for d in raw_days]

    all_keys = set()
    for ds in day_stocks:
        all_keys.update(ds.keys())

    stock_data = []
    for key in all_keys:
        name = ""
        vals_raw = []
        appear_days = 0
        for ds in day_stocks:
            item = ds.get(key)
            if item:
                name = item["name"]
                vals_raw.append(item["net"])
                appear_days += 1
            else:
                vals_raw.append(None)
        vals = [0.0 if v is None else v for v in vals_raw]
        total_net = sum(vals)
        max_abs = max([abs(v) for v in vals] + [0.0])
        if abs(total_net) < 3e7 and max_abs < 8e7:
            continue
        if appear_days < 1:
            continue
        stock_data.append({
            "key": key,
            "name": name or key,
            "vals_raw": vals_raw,
            "vals": vals,
            "total": total_net,
            "in_days": sum(1 for v in vals if v > 0),
            "out_days": sum(1 for v in vals if v < 0),
            "tag": trend_tag(vals),
        })

    inflow = sorted(
        [x for x in stock_data if x["total"] > 0],
        key=lambda x: x["total"],
        reverse=True,
    )[:10]

    outflow = sorted(
        [x for x in stock_data if x["total"] < 0],
        key=lambda x: x["total"],
    )[:8]

    turn_out = [
        x for x in stock_data
        if x["total"] > 0 and x["vals"][-1] <= -3e7
    ]
    turn_out.sort(key=lambda x: x["vals"][-1])
    turn_out = turn_out[:4]

    turn_in = [
        x for x in stock_data
        if x["total"] < 0 and x["vals"][-1] >= 3e7
    ]
    turn_in.sort(key=lambda x: x["vals"][-1], reverse=True)
    turn_in = turn_in[:4]

    elements = []

    elements.append({
        "tag": "markdown",
        "content": (
            f"**统计区间**：{dates[0]} ~ {dates[-1]}（共{len(dates)}个交易日）\n"
            "图例：🟥净流入 / 🟩净流出，柱高=当日金额大小；⬜=未上榜。"
        ),
    })

    if inflow:
        blocks = ["**🔥 近7日净流入 TOP10（按累计净额）**"]
        for i, item in enumerate(inflow, 1):
            blocks.append(render_stock(i, item, dates))
        elements.append({"tag": "markdown", "content": "\n\n".join(blocks)})

    if outflow:
        blocks = ["**📉 近7日净流出 TOP8（按累计净额）**"]
        for i, item in enumerate(outflow, 1):
            blocks.append(render_stock(i, item, dates))
        elements.append({"tag": "markdown", "content": "\n\n".join(blocks)})

    if turn_out or turn_in:
        blocks = ["**🔄 今日转向提醒**"]
        if turn_out:
            blocks.append("**累计流入→今日转流出：**")
            for i, item in enumerate(turn_out, 1):
                blocks.append(render_stock(i, item, dates))
        if turn_in:
            blocks.append("**累计流出→今日转流入：**")
            for i, item in enumerate(turn_in, 1):
                blocks.append(render_stock(i, item, dates))
        elements.append({"tag": "markdown", "content": "\n\n".join(blocks)})

    elements.append({
        "tag": "markdown",
        "content": "数据来自龙虎榜盘后历史归档；席位别名为市场俗称，仅作复盘跟踪，不构成投资建议。",
    })

    card = {
        "config": {"wide_screen_mode": True},
        "header": {
            "template": "blue",
            "title": {
                "tag": "plain_text",
                "content": f"📊 个股近7日净流入/流出对照 · 截至 {dates[-1]}",
            },
        },
        "elements": elements,
    }

    send_feishu(webhook, secret, card)


if __name__ == "__main__":
    main()

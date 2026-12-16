import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://www.okx.com"
STATE_FILE = "bot_state.json"
MIN_TURNOVER_USDT = 5_000_000
MAX_EARLY_ALERTS = 5
MAX_CONFIRMED_ALERTS = 3
OI_HISTORY_CHECK_LIMIT = 20
STATE_TTL_HOURS = 36
UTC5 = timezone(timedelta(hours=5))


def api(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = BASE + path + ("?" + query if query else "")
    last_error = None
    for attempt in range(3):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "OKX-EarlyLong-Scanner/2.0"})
            with urllib.request.urlopen(req, timeout=20) as response:
                payload = json.loads(response.read().decode("utf-8"))
            if payload.get("code") != "0":
                raise RuntimeError("OKX " + str(payload.get("code")) + ": " + str(payload.get("msg")))
            return payload.get("data", [])
        except Exception as exc:
            last_error = exc
            time.sleep(1.0 + attempt)
    raise RuntimeError(str(last_error))


def send_message(message):
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("Telegram secrets topilmadi")
    url = "https://api.telegram.org/bot" + TOKEN + "/sendMessage"
    body = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": message}).encode()
    req = urllib.request.Request(url, data=body)
    with urllib.request.urlopen(req, timeout=20) as response:
        result = json.loads(response.read().decode())
    if not result.get("ok"):
        raise RuntimeError("Telegram xatosi: " + str(result))


def ema(values, period):
    if not values:
        return []
    alpha = 2.0 / (period + 1)
    out = [values[0]]
    for value in values[1:]:
        out.append(value * alpha + out[-1] * (1 - alpha))
    return out


def rsi(values, period=14):
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    if len(changes) < period:
        return 50.0
    gains = [max(x, 0) for x in changes]
    losses = [max(-x, 0) for x in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100 - 100 / (1 + rs)


def load_state():
    try:
        with open(STATE_FILE, "r", encoding="utf-8") as handle:
            state = json.load(handle)
        if not isinstance(state, dict):
            raise ValueError("state format")
    except Exception:
        state = {}
    state.setdefault("sent", {})
    state.setdefault("active", [])
    state.setdefault("stats", {"tp": 0, "sl": 0, "expired": 0})
    return state


def save_state(state):
    with open(STATE_FILE, "w", encoding="utf-8") as handle:
        json.dump(state, handle, ensure_ascii=False, indent=2)


def closed_candles(inst_id, bar, limit="220"):
    rows = api("/api/v5/market/candles", {"instId": inst_id, "bar": bar, "limit": limit})
    result = [row for row in rows if len(row) > 8 and row[8] == "1"]
    result.sort(key=lambda row: int(row[0]))
    return result


def market_universe():
    instruments = api("/api/v5/public/instruments", {"instType": "SWAP"})
    tickers = api("/api/v5/market/tickers", {"instType": "SWAP"})
    live = {
        x["instId"] for x in instruments
        if x.get("state") == "live" and x.get("settleCcy") == "USDT"
        and x.get("ctType") == "linear"
    }
    markets = []
    for item in tickers:
        inst = item.get("instId", "")
        if inst not in live:
            continue
        last = float(item.get("last") or 0)
        vol_ccy = float(item.get("volCcy24h") or 0)
        turnover = last * vol_ccy
        if last > 0 and turnover >= MIN_TURNOVER_USDT:
            markets.append((inst, last, turnover))
    markets.sort(key=lambda x: x[2], reverse=True)
    return markets


def btc_market_context():
    """BTC is context only; it must never veto an otherwise valid altcoin setup."""
    rows = closed_candles("BTC-USDT-SWAP", "1H")
    if len(rows) < 205:
        return "ANIQLANMADI"
    closes = [float(x[4]) for x in rows]
    e20, e50, e200 = ema(closes, 20), ema(closes, 50), ema(closes, 200)
    if closes[-1] > e200[-1] and e20[-1] > e50[-1]:
        return "LONG"
    if closes[-1] < e200[-1] and e20[-1] < e50[-1]:
        return "SHORT"
    return "NEUTRAL"


def inspect_price(inst, last, turnover):
    c15 = closed_candles(inst, "15m")
    c1h = closed_candles(inst, "1H")
    if len(c15) < 205 or len(c1h) < 205:
        return None
    closes = [float(x[4]) for x in c15]
    opens = [float(x[1]) for x in c15]
    highs = [float(x[2]) for x in c15]
    lows = [float(x[3]) for x in c15]
    vols = [float(x[5]) for x in c15]
    hcloses = [float(x[4]) for x in c1h]
    e20, e50 = ema(closes, 20), ema(closes, 50)
    h20, h50, h200 = ema(hcloses, 20), ema(hcloses, 50), ema(hcloses, 200)
    current = closes[-1]
    strength = rsi(closes)
    avg_volume = sum(vols[-21:-1]) / 20
    if avg_volume <= 0:
        return None
    volume_ratio = vols[-1] / avg_volume
    resistance = max(highs[-21:-1])
    dist_to_resistance = (resistance - current) / current
    trend_1h = h20[-1] > h50[-1] and hcloses[-1] > h200[-1]
    trend_15m = e20[-1] > e50[-1] and current > e20[-1]
    not_overextended = current <= e20[-1] * 1.018
    green = closes[-1] > opens[-1]
    near_resistance = -0.002 <= dist_to_resistance <= 0.012
    early = (
        trend_15m and trend_1h and green and not_overextended
        and 49 <= strength <= 66 and volume_ratio >= 1.25 and near_resistance
    )
    breakout = current > resistance * 1.001 and green and volume_ratio >= 1.6
    confirmed_setup = (
        trend_15m and trend_1h and breakout and 52 <= strength <= 69
        and not_overextended
    )
    return {
        "inst": inst, "last": last, "close": current, "turnover": turnover,
        "rsi": strength, "volume_ratio": volume_ratio, "resistance": resistance,
        "early": early, "confirmed_setup": confirmed_setup,
        "highs": highs, "lows": lows, "candle_times": [int(x[0]) for x in c15],
        "atr": sum(max(float(c15[i][2])-float(c15[i][3]),
                       abs(float(c15[i][2])-float(c15[i-1][4])),
                       abs(float(c15[i][3])-float(c15[i-1][4])))
                   for i in range(len(c15)-14, len(c15))) / 14
    }


def oi_increase(inst):
    rows = api("/api/v5/rubik/stat/contracts/open-interest-history",
               {"instId": inst, "period": "1H", "limit": "2"})
    if len(rows) < 2:
        return None
    rows.sort(key=lambda x: int(x.get("ts", "0")))
    old = float(rows[-2].get("oiUsd") or 0)
    new = float(rows[-1].get("oiUsd") or 0)
    if old <= 0:
        return None
    return (new / old - 1) * 100


def price_text(value):
    return format(value, ".8g")


def evaluate_active(state, current_prices):
    now = int(time.time() * 1000)
    keep = []
    for item in state["active"]:
        age = now - int(item["ts"])
        inst = item["inst"]
        if age > STATE_TTL_HOURS * 3600000:
            state["stats"]["expired"] += 1
            continue
        data = current_prices.get(inst)
        if not data:
            keep.append(item)
            continue
        since = [i for i, ts in enumerate(data["candle_times"]) if ts >= int(item["ts"])]
        if not since:
            keep.append(item)
            continue
        highs = data["highs"][since[0]:]
        lows = data["lows"][since[0]:]
        # Conservative ordering: if SL and TP are both touched in one candle, count SL first.
        hit_sl = any(x <= float(item["sl"]) for x in lows)
        hit_tp = any(x >= float(item["tp1"]) for x in highs)
        if hit_sl:
            state["stats"]["sl"] += 1
            send_message("🧾 SIGNAL NATIJASI: STOP-LOSS\n" + inst +
                         "\nEntry: " + price_text(item["entry"]) +
                         "\nSL: " + price_text(item["sl"]) +
                         "\nSignal: " + item["kind"])
        elif hit_tp:
            state["stats"]["tp"] += 1
            send_message("✅ SIGNAL NATIJASI: TP1\n" + inst +
                         "\nEntry: " + price_text(item["entry"]) +
                         "\nTP1: " + price_text(item["tp1"]) +
                         "\nSignal: " + item["kind"])
        else:
            keep.append(item)
    state["active"] = keep


def main():
    if not TOKEN or not CHAT_ID:
        raise RuntimeError("GitHub Secrets ichida TELEGRAM_BOT_TOKEN va TELEGRAM_CHAT_ID bo'lishi kerak")
    state = load_state()
    markets = market_universe()
    btc_context = btc_market_context()
    print("OKX liquid USDT swaps:", len(markets), "BTC 1H context:", btc_context)

    candidates = []
    errors = 0
    for inst, last, turnover in markets:
        try:
            info = inspect_price(inst, last, turnover)
            if info:
                candidates.append(info)
        except Exception as exc:
            errors += 1
            print("Market error", inst, str(exc))
        time.sleep(0.08)

    price_map = {x["inst"]: x for x in candidates}
    evaluate_active(state, price_map)

    # Check OI history only for the strongest early/breakout candidates to stay within OKX limits.
    ranked = [x for x in candidates if x["early"] or x["confirmed_setup"]]
    ranked.sort(key=lambda x: (x["confirmed_setup"], x["volume_ratio"], x["turnover"]), reverse=True)
    checked = set()
    for item in ranked[:OI_HISTORY_CHECK_LIMIT]:
        try:
            item["oi_change"] = oi_increase(item["inst"])
            checked.add(item["inst"])
        except Exception as exc:
            item["oi_change"] = None
            errors += 1
            print("OI history error", item["inst"], str(exc))
        time.sleep(0.22)

    early_sent = 0
    confirmed_sent = 0
    now_ms = int(time.time() * 1000)
    now_text = datetime.now(UTC5).strftime("%Y-%m-%d %H:%M")
    # Prefer strongest candidates; no signal is sent if OI history is missing or not rising.
    for item in ranked:
        inst = item["inst"]
        oi_change = item.get("oi_change")
        if oi_change is None or oi_change < 0.5:
            continue
        kind = "TASDIQLANGAN LONG" if item["confirmed_setup"] else "ERTA LONG"
        if kind == "ERTA LONG" and not item["early"]:
            continue
        if kind == "ERTA LONG" and early_sent >= MAX_EARLY_ALERTS:
            continue
        if kind == "TASDIQLANGAN LONG" and confirmed_sent >= MAX_CONFIRMED_ALERTS:
            continue
        key = inst + ":" + kind
        previous = int(state["sent"].get(key, 0))
        if now_ms - previous < 4 * 3600000:
            continue

        entry = item["close"]
        risk = max(item["atr"] * 1.5, entry * 0.004)
        sl = entry - risk
        tp1, tp2, tp3 = entry + risk, entry + 2 * risk, entry + 3 * risk
        message = (
            ("🟡 ERTA LONG — KUZATUV" if kind == "ERTA LONG" else "🟢 TASDIQLANGAN LONG") +
            "\n\nJuftlik: " + inst +
            "\nTimeframe: 15m + 1H" +
            "\nEntry: " + price_text(entry) +
            "\nStop Loss: " + price_text(sl) +
            "\nTP1: " + price_text(tp1) +
            "\nTP2: " + price_text(tp2) +
            "\nTP3: " + price_text(tp3) +
            "\nRSI: " + format(item["rsi"], ".1f") +
            "\nHajm / 20 sham o'rtachasi: " + format(item["volume_ratio"], ".2f") + "x" +
            "\nOI o'zgarishi (1H): +" + format(oi_change, ".2f") + "%" +
            "\n24h aylanma: " + format(item["turnover"], ",.0f") + " USDT" +
            "\nBTC 1H (faqat kontekst): " + btc_context +
            "\nVaqt (UTC+5): " + now_text +
            ("\n\n⚠️ Erta ogohlantirish: kirishdan oldin grafikni tekshiring." if kind == "ERTA LONG"
             else "\n\n⚠️ Tasdiq texnik filtrlar asosida; foyda kafolati emas.")
        )
        send_message(message)
        state["sent"][key] = now_ms
        state["active"].append({
            "inst": inst, "kind": kind, "ts": now_ms,
            "entry": entry, "sl": sl, "tp1": tp1
        })
        if kind == "ERTA LONG":
            early_sent += 1
        else:
            confirmed_sent += 1

    # Keep state bounded.
    cutoff = now_ms - 7 * 24 * 3600000
    state["sent"] = {k: v for k, v in state["sent"].items() if int(v) >= cutoff}
    state["active"] = state["active"][-100:]
    save_state(state)

    summary = (
        "🔎 OKX LONG SKANER ISHLADI" +
        "\nTekshirildi: " + str(len(markets)) + " ta likvid USDT perpetual" +
        "\nBTC 1H konteksti (filtr emas): " + btc_context +
        "\nErta LONG: " + str(early_sent) +
        "\nTasdiqlangan LONG: " + str(confirmed_sent) +
        "\nAPI xatolari: " + str(errors) +
        "\nNatijalar hisoboti: TP1 " + str(state["stats"]["tp"]) +
        " / SL " + str(state["stats"]["sl"]) +
        " / muddati tugagan " + str(state["stats"]["expired"]) +
        "\nVaqt (UTC+5): " + now_text
    )
    print(summary)
    if early_sent == 0 and confirmed_sent == 0:
        send_message(summary)


if __name__ == "__main__":
    main()

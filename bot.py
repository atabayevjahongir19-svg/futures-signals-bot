import json
import os
import time
import urllib.parse
import urllib.request
from datetime import datetime, timedelta, timezone

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://openapi.okx.com"
MIN_TURNOVER_USDT = 5_000_000
MAX_SYMBOLS = 100
MAX_SIGNALS_PER_RUN = 5


def api(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = BASE + path + ("?" + query if query else "")
    request = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0 futures-signals-bot"}
    )
    with urllib.request.urlopen(request, timeout=25) as response:
        payload = json.loads(response.read().decode("utf-8"))
    if payload.get("code") != "0":
        raise RuntimeError(f"OKX API error {payload.get('code')}: {payload.get('msg')}")
    return payload.get("data", [])


def send_message(message):
    if not TOKEN or not CHAT_ID:
        raise ValueError("Telegram sozlamalari topilmadi")
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({"chat_id": CHAT_ID, "text": message}).encode("utf-8")
    request = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(request, timeout=25) as response:
        result = json.loads(response.read().decode("utf-8"))
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API xatosi: {result}")


def ema(values, period):
    result = [values[0]]
    multiplier = 2 / (period + 1)
    for price in values[1:]:
        result.append(price * multiplier + result[-1] * (1 - multiplier))
    return result


def rsi(values, period=14):
    changes = [values[i] - values[i - 1] for i in range(1, len(values))]
    gains = [max(change, 0) for change in changes]
    losses = [max(-change, 0) for change in changes]
    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period
    for i in range(period, len(changes)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
    if avg_loss == 0:
        return 100.0
    return 100 - (100 / (1 + avg_gain / avg_loss))


def atr(candles, period=14):
    ranges = []
    for i in range(1, len(candles)):
        high = float(candles[i][2])
        low = float(candles[i][3])
        previous_close = float(candles[i - 1][4])
        ranges.append(max(high - low, abs(high - previous_close), abs(low - previous_close)))
    return sum(ranges[-period:]) / period


def get_closed_candles(inst_id, bar):
    rows = api("/api/v5/market/candles", {"instId": inst_id, "bar": bar, "limit": "220"})
    closed = [row for row in rows if len(row) > 8 and row[8] == "1"]
    closed.sort(key=lambda row: int(row[0]))
    return closed


def get_liquid_usdt_swaps():
    instruments = api("/api/v5/public/instruments", {"instType": "SWAP"})
    tickers = api("/api/v5/market/tickers", {"instType": "SWAP"})
    live = {
        item["instId"] for item in instruments
        if item.get("state") == "live"
        and item.get("settleCcy") == "USDT"
        and item.get("ctType") == "linear"
    }
    liquid = []
    for ticker in tickers:
        inst_id = ticker.get("instId", "")
        if inst_id not in live:
            continue
        last = float(ticker.get("last") or 0)
        base_volume = float(ticker.get("volCcy24h") or 0)
        turnover = last * base_volume
        if last > 0 and turnover >= MIN_TURNOVER_USDT:
            liquid.append((inst_id, turnover))
    liquid.sort(key=lambda item: item[1], reverse=True)
    return liquid[:MAX_SYMBOLS]


def analyze(inst_id):
    c15 = get_closed_candles(inst_id, "15m")
    c1h = get_closed_candles(inst_id, "1H")
    if len(c15) < 205 or len(c1h) < 205: return None
    close15 = [float(c[4]) for c in c15]
    close1h = [float(c[4]) for c in c1h]
    high15 = [float(c[2]) for c in c15]
    low15 = [float(c[3]) for c in c15]
    e20_15, e50_15, e200_15 = ema(close15, 20), ema(close15, 50), ema(close15, 200)
    e20_1h, e50_1h, e200_1h = ema(close1h, 20), ema(close1h, 50), ema(close1h, 200)
    current, previous, current1h = close15[-1], close15[-2], close1h[-1]
    rsi_value, previous_rsi = rsi(close15), rsi(close15[:-1])
    atr_value = atr(c15)
    volumes = [float(c[5]) for c in c15]
    avg_vol = sum(volumes[-21:-1]) / 20
    volume_ok, volume_surge = volumes[-1] > avg_vol, volumes[-1] > avg_vol * 1.2
    long_ok = (e20_1h[-1] > e50_1h[-1] and current1h > e200_1h[-1] and e20_15[-2] <= e50_15[-2] and e20_15[-1] > e50_15[-1] and current > e200_15[-1] and 52 <= rsi_value <= 68 and volume_ok)
    short_ok = (e20_1h[-1] < e50_1h[-1] and current1h < e200_1h[-1] and e20_15[-2] >= e50_15[-2] and e20_15[-1] < e50_15[-1] and current < e200_15[-1] and 32 <= rsi_value <= 48 and volume_ok)
    direction = "LONG" if long_ok else "SHORT" if short_ok else None
    signal_type = "TASDIQLANGAN"
    resistance, support = max(high15[-21:-1]), min(low15[-21:-1])
    ld = (resistance-current)/current if current > 0 else 999
    sd = (current-support)/current if current > 0 else 999
    pld = (resistance-previous)/previous if previous > 0 else 999
    psd = (previous-support)/previous if previous > 0 else 999
    early_long = (e20_1h[-1] > e50_1h[-1] and current1h > e200_1h[-1] and e20_15[-1] > e50_15[-1] and e20_15[-1] > e20_15[-2] and current > e20_15[-1] and 50 <= rsi_value <= 67 and rsi_value > previous_rsi and volume_surge and 0 <= ld <= 0.006 and pld > 0.006)
    early_short = (e20_1h[-1] < e50_1h[-1] and current1h < e200_1h[-1] and e20_15[-1] < e50_15[-1] and e20_15[-1] < e20_15[-2] and current < e20_15[-1] and 33 <= rsi_value <= 50 and rsi_value < previous_rsi and volume_surge and 0 <= sd <= 0.006 and psd > 0.006)
    if direction is None:
        if early_long: direction, signal_type = "LONG", "ERTA"
        elif early_short: direction, signal_type = "SHORT", "ERTA"
        else: return None
    risk = atr_value * 1.5
    if direction == "LONG": sl, tp1, tp2, tp3 = current-risk, current+risk, current+2*risk, current+3*risk
    else: sl, tp1, tp2, tp3 = current+risk, current-risk, current-2*risk, current-3*risk
    return {"instrument": inst_id, "direction": direction, "signal_type": signal_type, "entry": current, "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3, "rsi": rsi_value}

def main():
    print("OKX Futures skaneri ishga tushdi")
    if not TOKEN or not CHAT_ID:
        raise ValueError("GitHub Secrets ichida Telegram sozlamalari topilmadi")

    symbols = get_liquid_usdt_swaps()
    print(f"Tekshiriladigan OKX USDT perpetual juftliklar: {len(symbols)}")
    signals = []
    for inst_id, turnover in symbols:
        try:
            signal = analyze(inst_id)
            if signal:
                signal["turnover"] = turnover
                signals.append(signal)
                print(f"Signal: {inst_id} {signal['direction']}")
        except Exception as error:
            print(f"Xatolik {inst_id}: {error}")
        time.sleep(0.15)

    if not signals:
        print("Hozircha LONG yoki SHORT sharti bajarilmadi.")
        now = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d %H:%M")
        send_message(
            "🟢 SKANER ISHLADI\\n\\n"
            "Manba: OKX Futures\\n"
            "Tekshirildi: " + str(len(symbols)) + " ta USDT perpetual juftlik\\n"
            "Timeframe: 15m + 1H\\n"
            "Natija: hozircha LONG yoki SHORT signali yo'q.\\n"
            "Vaqt (UTC+5): " + now
        )
        print("Telegramga skaner holati yuborildi.")
        return

    now = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d %H:%M")
    for signal in signals[:MAX_SIGNALS_PER_RUN]:
        message = (
            "📊 OKX FUTURES SIGNAL\n\n"
            f"Juftlik: {signal['instrument']}\n"
            "Signal turi: " + signal["signal_type"] + "\n"
            f"Yo'nalish: {signal['direction']}\n"
            "Timeframe: 15m + 1H\nManba: OKX\n\n"
            f"Entry: {signal['entry']:.8g}\nStop Loss: {signal['sl']:.8g}\n"
            f"TP1: {signal['tp1']:.8g}\nTP2: {signal['tp2']:.8g}\nTP3: {signal['tp3']:.8g}\n\n"
            f"RSI: {signal['rsi']:.1f}\n"
            f"24h taxminiy aylanma: {signal['turnover']:,.0f} USDT\n"
            f"Vaqt (UTC+5): {now}\n\n"
            "⚠️ Avtomatik texnik tahlil, foyda kafolati emas. "
            "Binance'da order ochishdan oldin narxni tekshiring."
        )
        send_message(message)
        print(f"Telegramga yuborildi: {signal['instrument']}")


if __name__ == "__main__":
    main()

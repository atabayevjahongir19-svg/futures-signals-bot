
import os
import json
import time
import urllib.request
import urllib.parse
from datetime import datetime, timezone, timedelta

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")
BASE = "https://api-dev.pipai.org"


def api(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = BASE + path + ("?" + query if query else "")
    req = urllib.request.Request(
        url, headers={"User-Agent": "Mozilla/5.0"}
    )
    with urllib.request.urlopen(req, timeout=20) as r:
        return json.loads(r.read().decode())


def send_message(message):
    if not TOKEN or not CHAT_ID:
        raise ValueError("Telegram sozlamalari topilmadi")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    req = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(req, timeout=20) as r:
        print(r.read().decode())


def ema(values, period):
    result = [values[0]]
    k = 2 / (period + 1)
    for price in values[1:]:
        result.append(price * k + result[-1] * (1 - k))
    return result


def rsi(values, period=14):
    gains = []
    losses = []

    for i in range(1, len(values)):
        change = values[i] - values[i - 1]
        gains.append(max(change, 0))
        losses.append(max(-change, 0))

    avg_gain = sum(gains[:period]) / period
    avg_loss = sum(losses[:period]) / period

    for i in range(period, len(gains)):
        avg_gain = (
            avg_gain * (period - 1) + gains[i]
        ) / period
        avg_loss = (
            avg_loss * (period - 1) + losses[i]
        ) / period

    if avg_loss == 0:
        return 100

    return 100 - (100 / (1 + avg_gain / avg_loss))


def atr(candles, period=14):
    trs = []

    for i in range(1, len(candles)):
        high = float(candles[i][2])
        low = float(candles[i][3])
        previous_close = float(candles[i - 1][4])

        tr = max(
            high - low,
            abs(high - previous_close),
            abs(low - previous_close)
        )
        trs.append(tr)

    return sum(trs[-period:]) / period


def get_data(symbol, interval):
    candles = api("/fapi/v1/klines", {
        "symbol": symbol,
        "interval": interval,
        "limit": 220
    })

    # Охирги, ҳали ёпилмаган шамни чиқариб ташлаймиз
    return candles[:-1]


def analyze(symbol):
    c15 = get_data(symbol, "15m")
    c1h = get_data(symbol, "1h")

    if len(c15) < 205 or len(c1h) < 205:
        return None

    close15 = [float(c[4]) for c in c15]
    close1h = [float(c[4]) for c in c1h]

    e20_15 = ema(close15, 20)
    e50_15 = ema(close15, 50)
    e200_15 = ema(close15, 200)

    e20_1h = ema(close1h, 20)
    e50_1h = ema(close1h, 50)
    e200_1h = ema(close1h, 200)

    current = close15[-1]
    current_1h = close1h[-1]

    rsi_value = rsi(close15)
    atr_value = atr(c15)

    volumes = [float(c[5]) for c in c15]
    avg_volume = sum(volumes[-21:-1]) / 20
    volume_ok = volumes[-1] > avg_volume

    long_condition = (
        e20_1h[-1] > e50_1h[-1]
        and current_1h > e200_1h[-1]
        and e20_15[-1] > e50_15[-1]
        and current > e20_15[-1]
        and current > e200_15[-1]
        and 52 <= rsi_value <= 68
        and volume_ok
    )

    short_condition = (
        e20_1h[-1] < e50_1h[-1]
        and current_1h < e200_1h[-1]
        and e20_15[-1] < e50_15[-1]
        and current < e20_15[-1]
        and current < e200_15[-1]
        and 32 <= rsi_value <= 48
        and volume_ok
    )

    if not long_condition and not short_condition:
        return None

    direction = "LONG" if long_condition else "SHORT"
    entry = current
    risk = atr_value * 1.5

    if direction == "LONG":
        sl = entry - risk
        tp1 = entry + risk
        tp2 = entry + risk * 2
        tp3 = entry + risk * 3
    else:
        sl = entry + risk
        tp1 = entry - risk
        tp2 = entry - risk * 2
        tp3 = entry - risk * 3

    return {
        "symbol": symbol,
        "direction": direction,
        "entry": entry,
        "sl": sl,
        "tp1": tp1,
        "tp2": tp2,
        "tp3": tp3,
        "rsi": rsi_value
    }


def main():
    print("Futures skaneri ishga tushdi")

    info = api("/fapi/v1/exchangeInfo")

    valid_symbols = {
        s["symbol"] for s in info["symbols"]
        if s["quoteAsset"] == "USDT"
        and s["contractType"] == "PERPETUAL"
        and s["status"] == "TRADING"
    }

    tickers = api("/fapi/v1/ticker/24hr")

    liquid = [
        t for t in tickers
        if t["symbol"] in valid_symbols
        and float(t["quoteVolume"]) >= 5000000
    ]

    liquid.sort(
        key=lambda x: float(x["quoteVolume"]),
        reverse=True
    )

    print("Текшириладиган жуфтликлар:", min(50, len(liquid)))

    signals = []

    for ticker in liquid[:50]:
        symbol = ticker["symbol"]

        try:
            result = analyze(symbol)

            if result:
                signals.append(result)
                print("Signal:", symbol, result["direction"])

        except Exception as e:
            print("Xatolik:", symbol, str(e))

        # API'га ортиқча сўров юбормаслик учун
        time.sleep(0.2)

    if not signals:
        print("Hozircha signal topilmadi.")
        return

    now = datetime.now(
        timezone(timedelta(hours=5))
    ).strftime("%Y-%m-%d %H:%M")

    for s in signals:
        message = (
            f"🚨 BINANCE FUTURES SIGNAL\n\n"
            f"Coin: {s['symbol']}\n"
            f"Yo'nalish: {s['direction']}\n"
            f"Timeframe: 15m + 1H\n\n"
            f"Entry: {s['entry']:.8g}\n"
            f"Stop Loss: {s['sl']:.8g}\n"
            f"TP1: {s['tp1']:.8g}\n"
            f"TP2: {s['tp2']:.8g}\n"
            f"TP3: {s['tp3']:.8g}\n\n"
            f"RSI: {s['rsi']:.1f}\n"
            f"Vaqt (UTC+5): {now}\n\n"
            f"⚠️ Avtomatik tahlil. Kafolatlangan signal emas."
        )

        try:
            send_message(message)
        except Exception as e:
            print("Telegram xatosi:", str(e))


if __name__ == "__main__":
    main()

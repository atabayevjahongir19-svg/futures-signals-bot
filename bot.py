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
MAX_SIGNALS_PER_RUN = 3
MAX_FUNDING_ABS = 0.0005  # 0.05%
MIN_OI_USD = 100_000
VOLUME_MULTIPLIER = 1.5
BREAKOUT_BUFFER = 0.001  # 0.10% close beyond recent range


def api(path, params=None):
    query = urllib.parse.urlencode(params or {})
    url = BASE + path + ("?" + query if query else "")
    request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0 futures-signals-bot"})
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
    if avg_gain == 0:
        return 0.0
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
        if item.get("state") == "live" and item.get("settleCcy") == "USDT"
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


def get_market_metrics(inst_id, oi_map):
    oi = oi_map.get(inst_id)
    if not oi:
        return None
    oi_usd = float(oi.get("oiUsd") or 0)
    if oi_usd < MIN_OI_USD:
        return None
    funding_rows = api("/api/v5/public/funding-rate", {"instId": inst_id})
    if not funding_rows:
        return None
    funding = float(funding_rows[0].get("fundingRate") or 0)
    return {"oi_usd": oi_usd, "funding": funding}


def get_btc_trend():
    candles = get_closed_candles("BTC-USDT-SWAP", "1H")
    if len(candles) < 205:
        raise RuntimeError("BTC 1H candles yetarli emas")
    closes = [float(c[4]) for c in candles]
    e20, e50, e200 = ema(closes, 20), ema(closes, 50), ema(closes, 200)
    if closes[-1] > e200[-1] and e20[-1] > e50[-1]:
        return "LONG"
    if closes[-1] < e200[-1] and e20[-1] < e50[-1]:
        return "SHORT"
    return "NEUTRAL"


def analyze(inst_id, turnover, oi_map, btc_trend):
    c15 = get_closed_candles(inst_id, "15m")
    c1h = get_closed_candles(inst_id, "1H")
    if len(c15) < 205 or len(c1h) < 205:
        return None

    metrics = get_market_metrics(inst_id, oi_map)
    if not metrics:
        return None

    close15 = [float(c[4]) for c in c15]
    close1h = [float(c[4]) for c in c1h]
    high15 = [float(c[2]) for c in c15]
    low15 = [float(c[3]) for c in c15]
    open15 = [float(c[1]) for c in c15]
    volumes = [float(c[5]) for c in c15]

    e20_15, e50_15 = ema(close15, 20), ema(close15, 50)
    e20_1h, e50_1h, e200_1h = ema(close1h, 20), ema(close1h, 50), ema(close1h, 200)
    current = close15[-1]
    current1h = close1h[-1]
    rsi_value = rsi(close15)
    atr_value = atr(c15)
    avg_vol = sum(volumes[-21:-1]) / 20
    if avg_vol <= 0 or atr_value <= 0:
        return None

    # Use the previous 20 fully closed candles as the breakout range.
    resistance = max(high15[-21:-1])
    support = min(low15[-21:-1])
    volume_surge = volumes[-1] >= avg_vol * VOLUME_MULTIPLIER
    green_candle = close15[-1] > open15[-1]
    red_candle = close15[-1] < open15[-1]

    bullish_trend = (
        e20_1h[-1] > e50_1h[-1] and current1h > e200_1h[-1]
        and e20_15[-1] > e50_15[-1] and current > e20_15[-1]
    )
    bearish_trend = (
        e20_1h[-1] < e50_1h[-1] and current1h < e200_1h[-1]
        and e20_15[-1] < e50_15[-1] and current < e20_15[-1]
    )

    long_breakout = current > resistance * (1 + BREAKOUT_BUFFER)
    short_breakout = current < support * (1 - BREAKOUT_BUFFER)

    direction = None
    if (btc_trend == "LONG" and bullish_trend and long_breakout and green_candle
            and volume_surge and 52 <= rsi_value <= 68
            and metrics["funding"] <= MAX_FUNDING_ABS):
        direction = "LONG"
    elif (btc_trend == "SHORT" and bearish_trend and short_breakout and red_candle
            and volume_surge and 32 <= rsi_value <= 48
            and metrics["funding"] >= -MAX_FUNDING_ABS):
        direction = "SHORT"

    if not direction:
        return None

    # Avoid chasing a move that is already too far from its short-term EMA.
    distance_from_ema = abs(current - e20_15[-1]) / current
    if distance_from_ema > 0.015:
        return None

    risk = atr_value * 1.5
    if direction == "LONG":
        sl, tp1, tp2, tp3 = current - risk, current + risk, current + 2 * risk, current + 3 * risk
    else:
        sl, tp1, tp2, tp3 = current + risk, current - risk, current - 2 * risk, current - 3 * risk

    return {
        "instrument": inst_id, "direction": direction, "signal_type": "BREAKOUT TASDIQLANGAN",
        "entry": current, "sl": sl, "tp1": tp1, "tp2": tp2, "tp3": tp3,
        "rsi": rsi_value, "turnover": turnover, "oi_usd": metrics["oi_usd"],
        "funding": metrics["funding"],
    }


def main():
    print("OKX Futures skaneri ishga tushdi")
    if not TOKEN or not CHAT_ID:
        raise ValueError("GitHub Secrets ichida Telegram sozlamalari topilmadi")

    symbols = get_liquid_usdt_swaps()
    print(f"Tekshiriladigan OKX USDT perpetual juftliklar: {len(symbols)}")

    # One bulk OI request for all OKX swaps; OI is used as a minimum liquidity check.
    oi_rows = api("/api/v5/public/open-interest", {"instType": "SWAP"})
    oi_map = {row.get("instId"): row for row in oi_rows if row.get("instId")}
    btc_trend = get_btc_trend()
    print(f"BTC 1H trend filtri: {btc_trend}")

    signals = []
    errors = 0
    for inst_id, turnover in symbols:
        try:
            signal = analyze(inst_id, turnover, oi_map, btc_trend)
            if signal:
                signals.append(signal)
                print(f"Signal: {inst_id} {signal['direction']}")
        except Exception as error:
            errors += 1
            print(f"Xatolik {inst_id}: {error}")
        time.sleep(0.25)

    now = datetime.now(timezone(timedelta(hours=5))).strftime("%Y-%m-%d %H:%M")
    if not signals:
        send_message(
            "🟢 SKANER ISHLADI\n\n"
            "Manba: OKX Futures\n"
            f"Tekshirildi: {len(symbols)} ta USDT perpetual juftlik\n"
            f"BTC 1H trend: {btc_trend}\n"
            "Filtrlar: 15m breakout + 1H trend + volume + RSI + OI + Funding\n"
            "Natija: tasdiqlangan signal yo'q.\n"
            f"API xatolari: {errors}\n"
            f"Vaqt (UTC+5): {now}"
        )
        print("Telegramga skaner holati yuborildi.")
        return

    for signal in signals[:MAX_SIGNALS_PER_RUN]:
        message = (
            "📊 OKX FUTURES SIGNAL\n\n"
            f"Juftlik: {signal['instrument']}\n"
            f"Signal turi: {signal['signal_type']}\n"
            f"Yo'nalish: {signal['direction']}\n"
            "Timeframe: 15m + 1H\nManba: OKX\n\n"
            f"Entry: {signal['entry']:.8g}\nStop Loss: {signal['sl']:.8g}\n"
            f"TP1: {signal['tp1']:.8g}\nTP2: {signal['tp2']:.8g}\nTP3: {signal['tp3']:.8g}\n\n"
            f"RSI: {signal['rsi']:.1f}\n"
            f"OI (joriy): {signal['oi_usd']:,.0f} USD\n"
            f"Funding: {signal['funding'] * 100:.4f}%\n"
            f"24h taxminiy aylanma: {signal['turnover']:,.0f} USDT\n"
            f"BTC 1H trend: {btc_trend}\n"
            f"Vaqt (UTC+5): {now}\n\n"
            "⚠️ Texnik signal, foyda kafolati emas. Binance narxini alohida tekshiring."
        )
        send_message(message)
        print(f"Telegramga yuborildi: {signal['instrument']}")


if __name__ == "__main__":
    main()


import os
import json
import urllib.request
import urllib.parse

TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.getenv("TELEGRAM_CHAT_ID")

def send_message(message):
    if not TOKEN or not CHAT_ID:
        raise ValueError("Telegram token yoki chat ID topilmadi")

    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"
    data = urllib.parse.urlencode({
        "chat_id": CHAT_ID,
        "text": message
    }).encode()

    request = urllib.request.Request(url, data=data)
    with urllib.request.urlopen(request, timeout=20) as response:
        print(response.read().decode())

if __name__ == "__main__":
    send_message("✅ Binance Futures Telegram bot ishga tushdi!")

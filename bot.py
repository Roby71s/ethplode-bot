
import os
import requests
import time

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHANNEL = "@ETHplode"

def get_eth_price():
    url = "https://api.binance.com/api/v3/ticker/price?symbol=ETHUSDT"
    response = requests.get(url, timeout=10)
    return float(response.json()["price"])

def send_message(message):
    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    data = {
        "chat_id": CHANNEL,
        "text": message,
        "parse_mode": "HTML"
    }
    requests.post(url, data=data, timeout=10)

def main():
    print("ETHplode Bot started!")

    while True:
        try:
            price = get_eth_price()
            message = (
                "🚀 <b>ETHplode Crypto Update</b>\n\n"
                f"💎 Ethereum: ${price:,.2f}\n\n"
                "📊 Live market update"
            )
            send_message(message)
            print("Update sent:", price)

        except Exception as error:
            print("Error:", error)

        time.sleep(3600)

if __name__ == "__main__":
    main()

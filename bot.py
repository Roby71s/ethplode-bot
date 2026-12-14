
import os
import requests
import time

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
CHANNEL = "@ETHplode"

import os
import requests
import feedparser
import json
import base64
import hashlib
from html import escape

TOKEN = os.getenv("TELEGRAM_TOKEN")
CHANNEL = "@ETHplode"
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
REPOSITORY = os.getenv("GITHUB_REPOSITORY")

API = "https://api.coingecko.com/api/v3/coins/markets"
RSS_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss"
]

def get_prices():
    response = requests.get(
        API,
        params={
            "vs_currency": "usd",
            "order": "market_cap_desc",
            "per_page": 20,
            "page": 1,
            "sparkline": "false",
            "price_change_percentage": "24h"
        },
        timeout=30
    )
    response.raise_for_status()
    return response.json()

def get_seen_news():
    if not GITHUB_TOKEN or not REPOSITORY:
        return [], None

    url = f"https://api.github.com/repos/{REPOSITORY}/contents/seen_news.json"
    headers = {"Authorization": f"Bearer {GITHUB_TOKEN}"}
    response = requests.get(url, headers=headers)

    if response.status_code == 404:
        return [], None

    response.raise_for_status()
    data = response.json()
    content = base64.b64decode(data["content"]).decode()
    return json.loads(content), data["sha"]

def save_seen_news(links, sha):
    url = f"https://api.github.com/repos/{REPOSITORY}/contents/seen_news.json"
    headers = {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json"
    }

    content = base64.b64encode(
        json.dumps(links[-200:]).encode()
    ).decode()

    data = {
        "message": "Update published crypto news",
        "content": content
    }

    if sha:
        data["sha"] = sha

    response = requests.put(url, headers=headers, json=data)
    response.raise_for_status()

def get_news(seen):
    articles = []

    for feed_url in RSS_FEEDS:
        feed = feedparser.parse(feed_url)

        for item in feed.entries[:10]:
            link = item.get("link", "")
            title = item.get("title", "")

            if link and title:
                news_id = hashlib.sha256(
                    link.encode()
                ).hexdigest()

                if news_id not in seen:
                    articles.append({
                        "id": news_id,
                        "title": title,
                        "link": link
                    })

    return articles[:5]

def send_message(message):
    url = f"https://api.telegram.org/bot{TOKEN}/sendMessage"

    response = requests.post(
        url,
        data={
            "chat_id": CHANNEL,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True
        },
        timeout=30
    )
    response.raise_for_status()

def main():
    if not TOKEN:
        raise ValueError("Telegram token missing")

    prices = get_prices()
    seen, sha = get_seen_news()
    news = get_news(seen)

    message = "🚀 <b>ETHplode Daily Crypto Report</b>\n"
    message += "━━━━━━━━━━━━━━━━━━\n\n"
    message += "📊 <b>TOP 20 CRYPTOCURRENCIES</b>\n\n"

    for coin in prices:
        change = coin.get("price_change_percentage_24h") or 0
        symbol = escape(coin["symbol"].upper())
        name = escape(coin["name"])
        price = coin.get("current_price") or 0
        emoji = "🟢" if change >= 0 else "🔴"

        message += (
            f"{emoji} <b>{name} ({symbol})</b>: "
            f"${price:,.4f} ({change:+.2f}%)\n"
        )

    message += "\n━━━━━━━━━━━━━━━━━━\n"
    message += "📰 <b>CRYPTO NEWS</b>\n\n"

    if news:
        for article in news:
            message += (
                f"• <a href=\"{escape(article['link'], quote=True)}\">"
                f"{escape(article['title'])}</a>\n\n"
            )
    else:
        message += "No new articles found.\n"

    message += "\n📡 ETHplode | Market updates"

    send_message(message)

    updated = seen + [article["id"] for article in news]
    save_seen_news(updated, sha)

    print("ETHplode report successfully published.")

if __name__ == "__main__":
    main()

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

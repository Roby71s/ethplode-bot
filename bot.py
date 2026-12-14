import os
import json
import base64
import hashlib
from html import escape

import feedparser
import requests

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHANNEL = "@ETHplode"
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY")

COINGECKO_URL = "https://api.coingecko.com/api/v3/coins/markets"
RSS_FEEDS = [
    "https://www.coindesk.com/arc/outboundfeeds/rss/",
    "https://cointelegraph.com/rss",
]
GITHUB_API = "https://api.github.com"


def get_prices():
    response = requests.get(
        COINGECKO_URL,
        params={
            "vs_currency": "usd",
            "order": "market_cap_desc",
            "per_page": 20,
            "page": 1,
            "sparkline": "false",
            "price_change_percentage": "24h",
        },
        timeout=30,
    )
    response.raise_for_status()
    return response.json()


def github_headers():
    return {
        "Authorization": f"Bearer {GITHUB_TOKEN}",
        "Accept": "application/vnd.github+json",
        "X-GitHub-Api-Version": "2022-11-28",
    }


def get_seen_news():
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        return [], None

    url = f"{GITHUB_API}/repos/{GITHUB_REPOSITORY}/contents/seen_news.json"
    response = requests.get(url, headers=github_headers(), timeout=20)

    if response.status_code == 404:
        return [], None

    response.raise_for_status()
    file_data = response.json()
    content = base64.b64decode(file_data["content"]).decode("utf-8")
    return json.loads(content), file_data["sha"]


def save_seen_news(links, sha):
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("GitHub token or repository missing; news history was not saved.")
        return

    url = f"{GITHUB_API}/repos/{GITHUB_REPOSITORY}/contents/seen_news.json"
    content = base64.b64encode(
        json.dumps(links[-200:]).encode("utf-8")
    ).decode("ascii")

    payload = {
        "message": "Update published crypto news history",
        "content": content,
    }
    if sha:
        payload["sha"] = sha

    response = requests.put(
        url, headers=github_headers(), json=payload, timeout=20
    )
    response.raise_for_status()


def get_news(seen):
    articles = []

    for feed_url in RSS_FEEDS:
        try:
            response = requests.get(
                feed_url,
                headers={"User-Agent": "ETHplodeCryptoBot/1.0"},
                timeout=20,
            )
            response.raise_for_status()
            feed = feedparser.parse(response.content)

            for item in feed.entries[:15]:
                link = item.get("link", "").strip()
                title = item.get("title", "").strip()

                if not link or not title:
                    continue

                news_id = hashlib.sha256(link.encode("utf-8")).hexdigest()
                if news_id not in seen and all(a["id"] != news_id for a in articles):
                    articles.append(
                        {"id": news_id, "title": title, "link": link}
                    )
        except requests.RequestException as error:
            print(f"Could not read RSS feed {feed_url}: {error}")

    return articles[:5]


def send_message(message):
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_TOKEN is missing.")

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendMessage"
    response = requests.post(
        url,
        data={
            "chat_id": TELEGRAM_CHANNEL,
            "text": message,
            "parse_mode": "HTML",
            "disable_web_page_preview": True,
        },
        timeout=30,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"Telegram API error: {result}")


def build_report(prices, news):
    message = "<b>ETHplode Daily Crypto Report</b>\n"
    message += "━━━━━━━━━━━━━━━━━━\n\n"
    message += "<b>TOP 20 CRYPTOCURRENCIES</b>\n\n"

    for coin in prices:
        change = coin.get("price_change_percentage_24h") or 0
        symbol = escape(coin.get("symbol", "").upper())
        name = escape(coin.get("name", "Unknown"))
        price = coin.get("current_price") or 0
        marker = "🟢" if change >= 0 else "🔴"
        message += (
            f"{marker} <b>{name} ({symbol})</b>: "
            f"${price:,.4f} ({change:+.2f}%)\n"
        )

    message += "\n━━━━━━━━━━━━━━━━━━\n"
    message += "<b>CRYPTO NEWS</b>\n\n"

    if news:
        for article in news:
            safe_link = escape(article["link"], quote=True)
            safe_title = escape(article["title"])
            message += f'• <a href="{safe_link}">{safe_title}</a>\n\n'
    else:
        message += "No new articles found.\n"

    message += "\nETHplode | Market updates"
    return message


def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_TOKEN is missing.")

    print("Getting cryptocurrency prices...")
    prices = get_prices()

    print("Checking crypto news...")
    seen, sha = get_seen_news()
    news = get_news(set(seen))

    report = build_report(prices, news)
    send_message(report)
    print("ETHplode report successfully published.")

    if news:
        updated = seen + [article["id"] for article in news]
        save_seen_news(updated, sha)


if __name__ == "__main__":
    main()

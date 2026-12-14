import os
import json
import base64
import hashlib
from html import escape, unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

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
MAX_NEWS_IMAGES = 3


class ImageParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.image_url = None

    def handle_starttag(self, tag, attrs):
        if tag.lower() == "img" and not self.image_url:
            attributes = dict(attrs)
            self.image_url = attributes.get("src") or attributes.get("data-src")


def find_article_image(item, article_url):
    """Return a public image URL supplied by the RSS item, if available."""
    candidates = []

    for field in ("media_content", "media_thumbnail"):
        for media in item.get(field, []) or []:
            if isinstance(media, dict) and media.get("url"):
                candidates.append(media["url"])

    for enclosure in item.get("enclosures", []) or []:
        if isinstance(enclosure, dict):
            media_type = enclosure.get("type", "")
            if media_type.startswith("image/") and enclosure.get("href"):
                candidates.append(enclosure["href"])
            elif media_type.startswith("image/") and enclosure.get("url"):
                candidates.append(enclosure["url"])

    image = item.get("image")
    if isinstance(image, dict):
        candidates.extend([image.get("href"), image.get("url")])

    for field in ("summary", "description"):
        html = item.get(field, "")
        if html:
            parser = ImageParser()
            try:
                parser.feed(html)
                if parser.image_url:
                    candidates.append(parser.image_url)
            except Exception:
                pass

    for candidate in candidates:
        if not candidate:
            continue
        image_url = urljoin(article_url, unescape(candidate.strip()))
        parsed = urlparse(image_url)
        if parsed.scheme in ("http", "https") and parsed.netloc:
            return image_url

    return None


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
                    articles.append({
                        "id": news_id,
                        "title": title,
                        "link": link,
                        "image": find_article_image(item, link),
                    })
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


def send_news_photos(news):
    """Send up to three article photos as separate Telegram posts."""
    sent = 0
    for article in news:
        image_url = article.get("image")
        if not image_url or sent >= MAX_NEWS_IMAGES:
            continue

        safe_link = escape(article["link"], quote=True)
        safe_title = escape(article["title"])
        caption = f'📰 <a href="{safe_link}">{safe_title}</a>'

        try:
            url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
            response = requests.post(
                url,
                data={
                    "chat_id": TELEGRAM_CHANNEL,
                    "photo": image_url,
                    "caption": caption[:1024],
                    "parse_mode": "HTML",
                },
                timeout=45,
            )
            response.raise_for_status()
            result = response.json()
            if result.get("ok"):
                sent += 1
                print(f"Article image published: {article['title']}")
            else:
                print(f"Telegram could not publish image: {result}")
        except requests.RequestException as error:
            print(f"Could not publish article image: {error}")

    print(f"Published {sent} article image(s).")


def format_price(value):
    """Format prices without unnecessary decimal places."""
    if value >= 1000:
        return f"{value:,.2f}"
    if value >= 1:
        return f"{value:,.3f}".rstrip("0").rstrip(".")
    if value >= 0.01:
        return f"{value:.4f}".rstrip("0").rstrip(".")
    return f"{value:.8f}".rstrip("0").rstrip(".")


def build_report(prices, news):
    message = "<b>🚀 ETHplode | DAILY MARKET REPORT</b>\n"
    message += "━━━━━━━━━━━━━━━━━━━━━━━━\n"
    message += "<b>📊 TOP 20 CRYPTOCURRENCIES</b>\n"
    message += "<i>Ranked by market capitalization · USD</i>\n\n"

    rows = []
    for index, coin in enumerate(prices, start=1):
        change = coin.get("price_change_percentage_24h") or 0
        symbol = (coin.get("symbol") or "").upper()[:7]
        price = coin.get("current_price") or 0
        marker = "🟢" if change >= 0 else "🔴"
        arrow = "▲" if change >= 0 else "▼"
        rows.append(
            f"{index:02d}  {symbol:<7}  {format_price(price):>13}  "
            f"{marker} {arrow} {change:+.2f}%"
        )

    message += "<pre>" + escape("\n\n".join(rows)) + "</pre>"
    message += "\n━━━━━━━━━━━━━━━━━━━━━━━━\n"
    message += "<b>📰 LATEST CRYPTO NEWS</b>\n\n"

    if news:
        for article in news:
            safe_link = escape(article["link"], quote=True)
            safe_title = escape(article["title"])
            photo_note = " 📷" if article.get("image") else ""
            message += f'• <a href="{safe_link}">{safe_title}</a>{photo_note}\n\n'
    else:
        message += "No new articles found.\n"

    message += "\n<i>ETHplode | Crypto market updates</i>"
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
        send_news_photos(news)
        updated = seen + [article["id"] for article in news]
        save_seen_news(updated, sha)


if __name__ == "__main__":
    main()

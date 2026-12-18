import os
import json
import base64
import hashlib
import time
import io
from html import escape, unescape
from html.parser import HTMLParser
from urllib.parse import urljoin, urlparse

import feedparser
import requests
from PIL import Image, ImageDraw, ImageFont

TELEGRAM_TOKEN = os.getenv("TELEGRAM_TOKEN")
TELEGRAM_CHANNEL = "@ETHplode"
GITHUB_TOKEN = os.getenv("GITHUB_TOKEN")
GITHUB_REPOSITORY = os.getenv("GITHUB_REPOSITORY")

COINGECKO_URL = "https://api.coingecko.com/api/v3/coins/markets"
RSS_FEEDS = [
    ("CoinDesk", "https://www.coindesk.com/arc/outboundfeeds/rss/"),
    ("Cointelegraph", "https://cointelegraph.com/rss"),
    ("Decrypt", "https://decrypt.co/feed"),
    ("The Block", "https://www.theblock.co/rss.xml"),
    ("Bitcoin Magazine", "https://bitcoinmagazine.com/feed"),
    ("CryptoSlate", "https://cryptoslate.com/feed/"),
    ("The Defiant", "https://thedefiant.io/feed"),
    ("Unchained", "https://unchainedcrypto.com/feed"),
    ("NewsBTC", "https://www.newsbtc.com/feed/"),
    ("CryptoPotato", "https://cryptopotato.com/feed/"),
    ("Bitcoin.com News", "https://news.bitcoin.com/feed/"),
    ("Ethereum Foundation", "https://blog.ethereum.org/feed.xml"),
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


def get_market_overview():
    """Fetch global crypto market statistics; keep the report running if unavailable."""
    try:
        response = requests.get("https://api.coingecko.com/api/v3/global", timeout=20)
        response.raise_for_status()
        data = response.json().get("data", {})
        return {
            "market_cap": (data.get("total_market_cap") or {}).get("usd"),
            "volume": (data.get("total_volume") or {}).get("usd"),
            "change_24h": data.get("market_cap_change_percentage_24h_usd"),
            "btc_dominance": (data.get("market_cap_percentage") or {}).get("btc"),
            "eth_dominance": (data.get("market_cap_percentage") or {}).get("eth"),
        }
    except Exception as error:
        print(f"Global market overview unavailable: {error}")
        return None


def format_compact_usd(value):
    """Format large market values in a compact, readable USD format."""
    if value is None:
        return "N/A"
    value = float(value)
    for threshold, suffix in ((1_000_000_000_000, "T"), (1_000_000_000, "B"), (1_000_000, "M")):
        if abs(value) >= threshold:
            return f"${value / threshold:,.2f}{suffix}"
    return f"${value:,.0f}"


def score_news(article):
    """Rank headlines using editorial signals, not price predictions."""
    title = article.get("title", "").lower()
    score = 0
    high_impact = (
        "breaking", "hack", "hacked", "exploit", "security breach", "lawsuit",
        "sec", "etf", "approval", "approved", "rejected", "ban", "banned",
        "regulation", "court",
    )
    market_moving = (
        "bitcoin", "ethereum", "fed", "rate", "institution", "blackrock",
        "coinbase", "binance", "stablecoin", "solana", "market",
    )
    if any(term in title for term in high_impact):
        score += 5
    if any(term in title for term in market_moving):
        score += 2
    if classify_news(article) == "🚨 BREAKING NEWS":
        score += 3
    if article.get("source", "").lower() in ("the block", "coindesk", "cointelegraph", "decrypt"):
        score += 1
    score += min(article.get("sort_time", 0) / 10**12, 1)
    return score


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
    """Save published article IDs without failing an already-sent Telegram post."""
    if not GITHUB_TOKEN or not GITHUB_REPOSITORY:
        print("GitHub token or repository missing; news history was not saved.")
        return False

    url = f"{GITHUB_API}/repos/{GITHUB_REPOSITORY}/contents/seen_news.json"
    headers = github_headers()

    # Reload the latest file before each write. This also recovers cleanly if
    # GitHub accepted a previous PUT but returned a temporary 500 response.
    for attempt in range(1, 5):
        try:
            latest_response = requests.get(url, headers=headers, timeout=20)

            if latest_response.status_code == 404:
                latest_links = []
                latest_sha = None
            else:
                latest_response.raise_for_status()
                latest_file = latest_response.json()
                latest_content = base64.b64decode(
                    latest_file["content"]
                ).decode("utf-8")
                latest_links = json.loads(latest_content)
                latest_sha = latest_file["sha"]

            merged_links = list(dict.fromkeys(latest_links + links))[-200:]
            content = base64.b64encode(
                json.dumps(merged_links).encode("utf-8")
            ).decode("ascii")

            payload = {
                "message": "Update published crypto news history",
                "content": content,
            }
            if latest_sha:
                payload["sha"] = latest_sha

            response = requests.put(
                url, headers=headers, json=payload, timeout=20
            )

            # A concurrent workflow may have updated the file. Reload and retry.
            if response.status_code == 409:
                print(
                    f"News history changed concurrently; retrying "
                    f"(attempt {attempt}/4)."
                )
                if attempt < 4:
                    time.sleep(2 * attempt)
                    continue
                print("News history was not saved after concurrent updates.")
                return False

            # GitHub occasionally returns transient server/rate-limit errors.
            if response.status_code == 429 or response.status_code >= 500:
                print(
                    f"Temporary GitHub error {response.status_code} while "
                    f"saving news history (attempt {attempt}/4)."
                )
                if attempt < 4:
                    time.sleep(2 * attempt)
                    continue
                print("News history could not be saved after 4 attempts.")
                return False

            response.raise_for_status()
            print("Published news history saved successfully.")
            return True

        except (requests.RequestException, ValueError, KeyError) as exc:
            print(
                f"Could not save news history (attempt {attempt}/4): "
                f"{type(exc).__name__}: {exc}"
            )
            if attempt < 4:
                time.sleep(2 * attempt)

    # History persistence is secondary: Telegram publication already succeeded.
    print("WARNING: Telegram posts were published, but news history was not saved.")
    return False

def get_news(seen):
    articles = []
    collected_ids = set()

    for source_name, feed_url in RSS_FEEDS:
        try:
            response = requests.get(
                feed_url,
                headers={"User-Agent": "ETHplodeCryptoBot/1.0"},
                timeout=20,
            )
            response.raise_for_status()
            feed = feedparser.parse(response.content)
            source_count = 0

            for item in feed.entries[:20]:
                link = item.get("link", "").strip()
                title = item.get("title", "").strip()

                if not link or not title:
                    continue

                news_id = hashlib.sha256(link.encode("utf-8")).hexdigest()
                if news_id in seen or news_id in collected_ids:
                    continue

                collected_ids.add(news_id)
                articles.append({
                    "id": news_id,
                    "title": title,
                    "link": link,
                    "source": source_name,
                    "published": getattr(item, "published_parsed", None),
                    "image": find_article_image(item, link),
                })
                source_count += 1

            print(f"{source_name}: {source_count} new article(s) found.")
        except requests.RequestException as error:
            print(f"Could not read RSS feed {source_name} ({feed_url}): {error}")
        except Exception as error:
            print(f"Could not process RSS feed {source_name}: {error}")

    # Mix sources by publication time so the first feed cannot dominate the list.
    import calendar
    for article in articles:
        published = article.get("published")
        article["sort_time"] = calendar.timegm(published) if published else 0

    articles.sort(key=lambda article: article["sort_time"], reverse=True)
    return articles[:10]


def classify_news(article):
    """Assign each article to one clear editorial section."""
    title = article.get("title", "").lower()
    source = article.get("source", "").lower()

    breaking_terms = (
        "breaking", "just in", "hack", "hacked", "exploit", "security breach",
        "lawsuit", "sues", "sec approves", "etf approved", "etf rejected",
        "exchange outage", "重大"
    )
    bitcoin_terms = (
        "bitcoin", "btc", "satoshi", "lightning network", "bitcoin halving"
    )
    ethereum_terms = (
        "ethereum", "ether", " eth ", " eth,", " eth:", "vitalik",
        "ethereum foundation", "layer 2", "rollup"
    )
    defi_terms = (
        "defi", "decentralized finance", "uniswap", "aave", "makerdao",
        "lido", "staking", "yield farming", "liquidity pool", "dex"
    )
    altcoin_terms = (
        "solana", "sol ", "sol,", "xrp", "ripple", "cardano", "ada ",
        "dogecoin", "doge", "bnb", "binance coin", "avalanche", "avax",
        "chainlink", "link ", "polkadot", "dot ", "toncoin", "sui "
    )

    if any(term in title for term in breaking_terms):
        return "🚨 BREAKING NEWS"
    if "ethereum foundation" in source or any(term in title for term in ethereum_terms):
        return "🔷 ETHEREUM"
    if any(term in title for term in bitcoin_terms):
        return "₿ BITCOIN"
    if any(term in title for term in defi_terms):
        return "🟣 DeFi"
    if any(term in title for term in altcoin_terms):
        return "🪙 ALTCOIN"
    return "🌐 MARKET & REGULATION"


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
        source = escape(article.get("source", "Crypto News"))
        caption = f'📰 <b>{source}</b>\\n<a href="{safe_link}">{safe_title}</a>'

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


def load_font(size, bold=False):
    """Load a readable font, with a safe fallback."""
    paths = [
        "/usr/share/fonts/truetype/dejavu/DejaVuSans-Bold.ttf" if bold
        else "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf",
    ]
    for path in paths:
        try:
            return ImageFont.truetype(path, size)
        except OSError:
            pass
    return ImageFont.load_default()


def send_market_card(prices):
    """Publish one clean market-card image with the official CoinGecko logos."""
    # Larger type and taller rows make the card easier to read on phones.
    row_height = 78
    width = 1200
    height = 190 + row_height * len(prices) + 35
    image = Image.new("RGB", (width, height), "#101827")
    draw = ImageDraw.Draw(image)

    title_font = load_font(44, bold=True)
    subtitle_font = load_font(24)
    name_font = load_font(35, bold=True)
    small_font = load_font(22)
    price_font = load_font(32, bold=True)
    change_font = load_font(29, bold=True)

    draw.text((42, 28), "ETHplode | CRYPTO MARKET", font=title_font, fill="#FFFFFF")
    draw.text((44, 88), "TOP 20 BY MARKET CAP  ·  PRICES IN USD", font=subtitle_font, fill="#AAB8CC")
    draw.text((44, 145), "COIN", font=small_font, fill="#8292A8")
    draw.text((690, 145), "PRICE", font=small_font, fill="#8292A8")
    draw.text((1000, 145), "24H", font=small_font, fill="#8292A8")

    for index, coin in enumerate(prices):
        y = 178 + index * row_height
        draw.rounded_rectangle((30, y, width - 30, y + 70), radius=12, fill="#1B283B")
        logo_x, logo_y = 48, y + 12
        logo_ok = False
        logo_url = coin.get("image")

        if logo_url:
            try:
                response = requests.get(logo_url, timeout=12)
                response.raise_for_status()
                logo = Image.open(io.BytesIO(response.content)).convert("RGBA")
                logo.thumbnail((42, 42))
                image.paste(logo, (logo_x, logo_y), logo)
                logo_ok = True
            except Exception as error:
                print(f"Could not load logo for {coin.get('symbol', 'coin')}: {error}")

        symbol = (coin.get("symbol") or "").upper()[:7]
        name = coin.get("name") or symbol or "Coin"
        if not logo_ok:
            draw.ellipse((logo_x, logo_y, logo_x + 42, logo_y + 42), fill="#52627A")
            draw.text((logo_x + 11, logo_y + 9), (symbol[:1] or "?"), font=small_font, fill="#FFFFFF")

        draw.text((100, y + 3), name[:23], font=name_font, fill="#FFFFFF")
        draw.text((102, y + 43), symbol, font=small_font, fill="#AAB8CC")
        draw.text((690, y + 18), "$" + format_price(coin.get("current_price") or 0),
                  font=price_font, fill="#FFFFFF")

        change = coin.get("price_change_percentage_24h") or 0
        change_color = "#35D07F" if change >= 0 else "#FF6B78"
        change_text = f"{change:+.2f}%"
        draw.text((1000, y + 18), change_text, font=change_font, fill=change_color)

    footer_y = 190 + row_height * len(prices)
    draw.text((44, footer_y), "Market data and coin logos: CoinGecko", font=small_font, fill="#8292A8")

    buffer = io.BytesIO()
    image.save(buffer, format="PNG", optimize=True)
    buffer.seek(0)

    url = f"https://api.telegram.org/bot{TELEGRAM_TOKEN}/sendPhoto"
    response = requests.post(
        url,
        data={
            "chat_id": TELEGRAM_CHANNEL,
            "caption": "📊 <b>ETHplode — Crypto market snapshot</b>",
            "parse_mode": "HTML",
        },
        files={"photo": ("ethplode-market.png", buffer, "image/png")},
        timeout=60,
    )
    response.raise_for_status()
    result = response.json()
    if not result.get("ok"):
        raise RuntimeError(f"Telegram market card error: {result}")
    print("ETHplode market card with coin logos successfully published.")


def build_report(prices, news, market_overview=None):
    message = "<b>🚀 ETHplode | CRYPTO NEWS</b>\\n"
    message += "━━━━━━━━━━━━━━━━━━━━━━━━\\n"

    if market_overview:
        change = market_overview.get("change_24h")
        change_text = f"{change:+.2f}%" if isinstance(change, (int, float)) else "N/A"
        change_emoji = "🟢" if isinstance(change, (int, float)) and change >= 0 else "🔴"
        message += "<b>🌍 MARKET OVERVIEW</b>\\n"
        message += f"Total Market Cap: <b>{format_compact_usd(market_overview.get('market_cap'))}</b>\\n"
        message += f"24h Trading Volume: <b>{format_compact_usd(market_overview.get('volume'))}</b>\\n"
        message += f"Market Cap 24h: <b>{change_emoji} {change_text}</b>\\n"
        btc = market_overview.get("btc_dominance")
        eth = market_overview.get("eth_dominance")
        if isinstance(btc, (int, float)) and isinstance(eth, (int, float)):
            message += f"BTC Dominance: <b>{btc:.1f}%</b> | ETH: <b>{eth:.1f}%</b>\\n"
        message += "━━━━━━━━━━━━━━━━━━━━━━━━\\n"

    if news:
        ranked = sorted(news, key=score_news, reverse=True)
        top_stories = ranked[:3]
        top_ids = {article["id"] for article in top_stories}
        message += "<b>⭐ TOP 3 CRYPTO STORIES</b>\\n"
        for index, article in enumerate(top_stories, 1):
            safe_link = escape(article["link"], quote=True)
            safe_title = escape(article["title"])
            source = escape(article.get("source", "Crypto News"))
            message += f'{index}. <b>{source}</b> — <a href="{safe_link}">{safe_title}</a>\\n'
        message += "\\n<b>📰 LATEST HEADLINES</b>\\n\\n"

        remaining = [article for article in news if article["id"] not in top_ids]
        sections = {}
        section_order = [
            "🚨 BREAKING NEWS",
            "₿ BITCOIN",
            "🔷 ETHEREUM",
            "🟣 DeFi",
            "🪙 ALTCOIN",
            "🌐 MARKET & REGULATION",
        ]
        for article in remaining:
            sections.setdefault(classify_news(article), []).append(article)

        for category in section_order:
            articles = sections.get(category, [])
            if not articles:
                continue
            message += f"<b>{category}</b>\\n"
            for article in articles:
                safe_link = escape(article["link"], quote=True)
                safe_title = escape(article["title"])
                source = escape(article.get("source", "Crypto News"))
                photo_note = " 📷" if article.get("image") else ""
                message += f'• <b>{source}</b> — <a href="{safe_link}">{safe_title}</a>{photo_note}\\n'
            message += "\\n"
    else:
        message += "<b>⭐ TOP 3 CRYPTO STORIES</b>\\nNo new articles found.\\n"

    message += "<i>ETHplode | Crypto market updates</i>"
    if len(message) > 4000:
        print(f"Report is {len(message)} characters; trimming to fit Telegram limits.")
        message = message[:3900].rsplit("\\n", 1)[0] + "\\n<i>ETHplode | Crypto market updates</i>"
    return message


def main():
    if not TELEGRAM_TOKEN:
        raise ValueError("TELEGRAM_TOKEN is missing.")

    print("Getting cryptocurrency prices...")
    prices = get_prices()

    print("Checking global crypto market data...")
    market_overview = get_market_overview()

    print("Checking crypto news...")
    seen, sha = get_seen_news()
    news = get_news(set(seen))

    send_market_card(prices)
    report = build_report(prices, news, market_overview)
    send_message(report)
    print("ETHplode report successfully published.")

    if news:
        send_news_photos(news)
        updated = seen + [article["id"] for article in news]
        save_seen_news(updated, sha)


if __name__ == "__main__":
    main()

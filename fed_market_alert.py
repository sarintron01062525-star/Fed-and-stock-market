"""
ระบบแจ้งข่าว Fed + ตลาดหุ้นสหรัฐ + ตลาดหุ้นไทย (SET) -> Discord / Telegram / LINE
ตั้งค่า (ตั้งเฉพาะช่องทางที่ใช้):
  Discord:  DISCORD_WEBHOOK_URL
  Telegram: TELEGRAM_BOT_TOKEN, TELEGRAM_CHAT_ID
  LINE:     LINE_CHANNEL_TOKEN, LINE_USER_ID
โหมด:
  ปกติ        รันวนซ้ำทุก 5 นาที (ใช้บนคอม/เซิร์ฟเวอร์)
  RUN_ONCE=1  รันรอบเดียวแล้วจบ (ใช้กับ GitHub Actions)
  TEST_MESSAGE=1  ส่งข้อความทดสอบแล้วจบ
"""
import hashlib
import html
import json
import math
import os
import re
import time
from pathlib import Path
from urllib.parse import urlencode

import feedparser
import requests
import yfinance as yf

POLL_SECONDS = 300
STATE_FILE = Path("state.json")
MAX_SEEN = 3000
CNBC = "🇺🇸 หุ้นสหรัฐ (CNBC)"
CNBC_BACKUP = "https://news.google.com/rss/search?" + urlencode({
    "q": "site:cnbc.com when:2d", "hl": "en-US", "gl": "US", "ceid": "US:en",
})

# label: (url, ต้องกรองด้วยคำสำคัญหรือไม่)
FEEDS = {
    "🏛 Fed - นโยบายการเงิน": ("https://www.federalreserve.gov/feeds/press_monetary.xml", False),
    "🏛 Fed - ประกาศทั่วไป": ("https://www.federalreserve.gov/feeds/press_all.xml", False),
    "🇺🇸 หุ้นสหรัฐ (Yahoo)": ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5EGSPC&region=US&lang=en-US", True),
    CNBC: ("https://www.cnbc.com/id/20910258/device/rss/rss.html", True),
    "🇹🇭 หุ้นไทย / SET": ("https://news.google.com/rss/search?q=%E0%B8%AB%E0%B8%B8%E0%B9%89%E0%B8%99%E0%B9%84%E0%B8%97%E0%B8%A2+OR+SET+index+when:1d&hl=th&gl=TH&ceid=TH:th", False),
    "🇹🇭 ดอกเบี้ย กนง./ธปท.": ("https://news.google.com/rss/search?q=%E0%B8%81%E0%B8%99%E0%B8%87+%E0%B8%94%E0%B8%AD%E0%B8%81%E0%B9%80%E0%B8%9A%E0%B8%B5%E0%B9%89%E0%B8%A2+when:1d&hl=th&gl=TH&ceid=TH:th", False),
}

KEYWORDS = re.compile(
    r"\b(?:fed|federal reserve|fomc|powell|rates?|inflation|cpi|jobs|job market|"
    r"s&p(?:\s*500)?|nasdaq|dow|stocks|stock market|wall street)\b",
    re.IGNORECASE,
)
WATCHLIST = {"^GSPC": 1.5, "^IXIC": 2.0, "^DJI": 1.5, "^SET.BK": 1.0}


def channels():
    options = {
        "discord": ("DISCORD_WEBHOOK_URL",),
        "telegram": ("TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"),
        "line": ("LINE_CHANNEL_TOKEN", "LINE_USER_ID"),
    }
    active = []
    for name, keys in options.items():
        configured = [bool(os.getenv(key, "").strip()) for key in keys]
        if all(configured):
            active.append(name)
        elif any(configured):
            raise ValueError(f"ตั้งค่า {name} ไม่ครบ ต้องมี {', '.join(keys)}")
    if not active:
        raise ValueError("ยังไม่ได้ตั้งค่าช่องทางส่ง เช่น DISCORD_WEBHOOK_URL")
    return active


def send(channel, text):
    headers = {}
    if channel == "discord":
        url = os.environ["DISCORD_WEBHOOK_URL"]
        payload = {"content": text[:1900], "allowed_mentions": {"parse": []}}
    elif channel == "telegram":
        url = f"https://api.telegram.org/bot{os.environ['TELEGRAM_BOT_TOKEN']}/sendMessage"
        payload = {"chat_id": os.environ["TELEGRAM_CHAT_ID"], "text": text[:4000]}
    elif channel == "line":
        url = "https://api.line.me/v2/bot/message/push"
        headers["Authorization"] = f"Bearer {os.environ['LINE_CHANNEL_TOKEN']}"
        payload = {"to": os.environ["LINE_USER_ID"],
                   "messages": [{"type": "text", "text": text[:4900]}]}
    else:
        raise ValueError("unknown channel")
    try:
        response = requests.post(url, json=payload, headers=headers, timeout=15,
                                 allow_redirects=False)
        if 200 <= response.status_code < 300:
            return True
        print(f"::error::{channel} HTTP {response.status_code}")
    except requests.RequestException as exc:
        # Exception text can contain the webhook URL or bot token.
        print(f"::error::{channel} {type(exc).__name__}")
    return False


def load_state(active):
    try:
        data = json.loads(STATE_FILE.read_text(encoding="utf-8"))
    except FileNotFoundError:
        data = {}
    # The original script stored a single, shared history.
    if "seen" in data:
        dates = {}
        for key in data.get("alerted", []):
            symbol, date = key.rsplit(":", 1)
            dates[symbol] = max(date, dates.get(symbol, ""))
        data = {name: {"seen": list(data["seen"]), "alerted": dates.copy(),
                       "feeds": list(FEEDS) if data["seen"] else []} for name in active}
    for name in active:
        data.setdefault(name, {"seen": [], "alerted": {}, "feeds": []})
    return data


def save_state(data):
    temp = STATE_FILE.with_suffix(".tmp")
    temp.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    temp.replace(STATE_FILE)


def read_feed(url):
    response = requests.get(url, headers={"User-Agent": feedparser.USER_AGENT}, timeout=15)
    response.raise_for_status()
    feed = feedparser.parse(response.content)
    if not feed.get("version") or (feed.bozo and not feed.entries):
        raise ValueError("invalid feed")
    return feed.entries


def read_source(label, url):
    if label != CNBC:
        return read_feed(url), label
    try:
        entries = read_feed(url)
        if entries:
            return entries, label
        print("CNBC RSS ว่าง ลอง Google News")
    except (requests.RequestException, ValueError) as exc:
        print(f"CNBC RSS {exc} ลอง Google News")
    entries = read_feed(CNBC_BACKUP)
    if not entries:
        raise ValueError("Google News ไม่มีข่าว CNBC")
    return entries, f"{label} ผ่าน Google News"


def news_message(source, title, link):
    # Keep complete URLs even if a provider returns an unusually long title or link.
    text = f"{source}\n{title[:350]}"
    search = ""
    if title:
        topic = title.rsplit(" - ", 1)[0][:80]
        if re.search(r"\bS&P\s*500\b", title, re.I):
            topic = "S&P 500 stock market"
        url = "https://www.bing.com/news/search?" + urlencode({"q": topic})
        search = f"\nค้นข่าวที่เกี่ยวข้องใน Bing News\n{url}"
    if re.fullmatch(r"https?://[^\s<>]+", link) and len(text + link + search) + 1 <= 1900:
        text += f"\n{link}"
    return text + search


def check_feeds(data, active):
    seen = {name: dict.fromkeys(data[name]["seen"]) for name in active}
    failed = {name: set() for name in active}
    sources = 0
    for label, (url, use_filter) in FEEDS.items():
        try:
            entries, source = read_source(label, url)
        except (requests.RequestException, ValueError) as exc:
            print(f"::warning::{label} {exc}")
            continue
        sources += 1
        print(f"{source} {len(entries)} รายการ")
        for entry in entries:
            title = " ".join(html.unescape(entry.get("title", "")).split())
            link = entry.get("link", "").strip()
            identity = entry.get("id") or link or title
            if not identity:
                continue
            if use_filter and not KEYWORDS.search(title):
                continue
            if label == CNBC and "stock price" in title.lower() and "in real time" in title.lower():
                continue
            original_uid = hashlib.md5(identity.encode()).hexdigest()
            uid = original_uid
            if label == CNBC and title:
                # Google News uses different item IDs and adds a publisher suffix.
                title = re.sub(r"\s+[-–—]\s+CNBC(?:\.com)?$", "", title, flags=re.I)
                uid = hashlib.md5(("cnbc:" + title.casefold()).encode()).hexdigest()
            for name in active:
                if uid in seen[name] or uid in failed[name]:
                    continue
                # Baseline each RSS source separately after its first successful fetch.
                if label in data[name]["feeds"] and original_uid not in seen[name]:
                    if not send(name, news_message(source, title, link)):
                        failed[name].add(uid)
                        continue
                seen[name][uid] = None
        for name in active:
            if label not in data[name]["feeds"]:
                data[name]["feeds"].append(label)
    for name in active:
        data[name]["seen"] = list(seen[name])[-MAX_SEEN:]
    return sources > 0 and not any(failed.values())


def price_change(symbol):
    ticker = yf.Ticker(symbol)
    history = ticker.history(period="5d", timeout=15)
    if len(history) >= 2:
        previous = history["Close"].iloc[-2]
    else:
        # chartPreviousClose refers to the start of the requested period.
        # Re-query one session before using it, especially for ^SET.BK.
        history = ticker.history(period="1d", timeout=15)
        if len(history) != 1:
            raise ValueError("ไม่มีราคาล่าสุด")
        meta = ticker.history_metadata
        if meta.get("range") != "1d":
            raise ValueError("ยืนยันช่วงราคาก่อนหน้าไม่ได้")
        previous = meta.get("previousClose") or meta.get("chartPreviousClose")
    latest = history["Close"].iloc[-1]
    if not all(v is not None and math.isfinite(v) and v > 0 for v in (latest, previous)):
        raise ValueError("ข้อมูลราคาไม่ครบ")
    date = history.index[-1].date().isoformat()
    return date, (latest - previous) * 100 / previous


def check_prices(data, active):
    sources = 0
    success = True
    for symbol, threshold in WATCHLIST.items():
        try:
            date, change = price_change(symbol)
        except Exception as exc:
            print(f"::warning::{symbol} {type(exc).__name__} อ่านราคาไม่ได้")
            continue
        sources += 1
        print(f"{symbol} {date} {change:+.2f}%")
        if abs(change) < threshold and not math.isclose(abs(change), threshold):
            continue
        for name in active:
            alerted = data[name]["alerted"]
            if alerted.get(symbol, "") >= date:
                continue
            if send(name, f"⚠️ {symbol} วันที่ {date} ขยับ {change:+.2f}% จากวันซื้อขายก่อนหน้า"):
                alerted[symbol] = date
            else:
                success = False
    return sources > 0 and success


def run_once(active):
    data = load_state(active)
    news_ok = check_feeds(data, active)
    prices_ok = check_prices(data, active)
    save_state(data)
    return news_ok and prices_ok


def main():
    try:
        active = channels()
    except ValueError as exc:
        print(f"::error::{exc}")
        return 1
    if os.getenv("TEST_MESSAGE") == "1":
        results = [send(name, "ทดสอบระบบแจ้งข่าว ✅") for name in active]
        return 0 if all(results) else 1
    if os.getenv("RUN_ONCE") == "1":
        return 0 if run_once(active) else 1
    while True:
        try:
            if not run_once(active):
                print("รอบนี้มีข้อผิดพลาด โปรดตรวจสอบด้านบน")
        except Exception as exc:
            print("error:", type(exc).__name__)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    raise SystemExit(main())

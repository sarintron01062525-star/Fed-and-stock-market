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
import os, json, time, hashlib
import feedparser, requests

TG_TOKEN = os.getenv("TELEGRAM_BOT_TOKEN")
TG_CHAT = os.getenv("TELEGRAM_CHAT_ID")
LINE_TOKEN = os.getenv("LINE_CHANNEL_TOKEN")
LINE_USER = os.getenv("LINE_USER_ID")
DISCORD_WEBHOOK = os.getenv("DISCORD_WEBHOOK_URL")

POLL_SECONDS = 300
STATE_FILE = "state.json"

# label: (url, ต้องกรองด้วยคำสำคัญหรือไม่)
FEEDS = {
    "🏛 Fed - นโยบายการเงิน": ("https://www.federalreserve.gov/feeds/press_monetary.xml", False),
    "🏛 Fed - ประกาศทั่วไป": ("https://www.federalreserve.gov/feeds/press_all.xml", False),
    "🇺🇸 หุ้นสหรัฐ (Yahoo)": ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5EGSPC&region=US&lang=en-US", True),
    "🇺🇸 หุ้นสหรัฐ (CNBC)": ("https://www.cnbc.com/id/20910258/device/rss/rss.html", True),
    "🇹🇭 หุ้นไทย / SET": ("https://news.google.com/rss/search?q=%E0%B8%AB%E0%B8%B8%E0%B9%89%E0%B8%99%E0%B9%84%E0%B8%97%E0%B8%A2+OR+SET+index+when:1d&hl=th&gl=TH&ceid=TH:th", False),
    "🇹🇭 ดอกเบี้ย กนง./ธปท.": ("https://news.google.com/rss/search?q=%E0%B8%81%E0%B8%99%E0%B8%87+%E0%B8%94%E0%B8%AD%E0%B8%81%E0%B9%80%E0%B8%9A%E0%B8%B5%E0%B9%89%E0%B8%A2+when:1d&hl=th&gl=TH&ceid=TH:th", False),
}

KEYWORDS = ["fed", "fomc", "powell", "rate", "inflation", "cpi", "jobs", "s&p", "nasdaq", "dow"]

# symbol: % ที่ขยับแล้วเตือน
WATCHLIST = {"^GSPC": 1.5, "^IXIC": 2.0, "^DJI": 1.5, "^SET.BK": 1.0}


def load_state():
    try:
        d = json.load(open(STATE_FILE))
        return set(d.get("seen", [])), set(d.get("alerted", []))
    except Exception:
        return set(), set()


def save_state(seen, alerted):
    today = time.strftime("%Y-%m-%d")
    alerted = {a for a in alerted if a.endswith(today)}  # เก็บเฉพาะของวันนี้
    json.dump(
        {"seen": sorted(seen)[-3000:], "alerted": sorted(alerted)},
        open(STATE_FILE, "w"),
    )


def send(text):
    sent = False
    if TG_TOKEN and TG_CHAT:
        try:
            requests.post(
                f"https://api.telegram.org/bot{TG_TOKEN}/sendMessage",
                json={"chat_id": TG_CHAT, "text": text}, timeout=15,
            ).raise_for_status()
            sent = True
        except Exception as ex:
            print("telegram error:", ex)
    if LINE_TOKEN and LINE_USER:
        try:
            requests.post(
                "https://api.line.me/v2/bot/message/push",
                headers={"Authorization": f"Bearer {LINE_TOKEN}"},
                json={"to": LINE_USER, "messages": [{"type": "text", "text": text[:4900]}]},
                timeout=15,
            ).raise_for_status()
            sent = True
        except Exception as ex:
            print("line error:", ex)
    if DISCORD_WEBHOOK:
        try:
            requests.post(
                DISCORD_WEBHOOK, json={"content": text[:1900]}, timeout=15,
            ).raise_for_status()
            sent = True
        except Exception as ex:
            print("discord error:", ex)
    if not sent:
        print("[no channel configured/sent]", text)


def check_feeds(seen, first_run):
    for label, (url, use_filter) in FEEDS.items():
        for e in feedparser.parse(url).entries:
            uid = hashlib.md5((e.get("id") or e.get("link", "")).encode()).hexdigest()
            if uid in seen:
                continue
            seen.add(uid)
            if first_run:  # รอบแรกแค่จดไว้ ไม่ส่งข่าวเก่า
                continue
            title = e.get("title", "")
            if use_filter and not any(k in title.lower() for k in KEYWORDS):
                continue
            send(f"{label}\n{title}\n{e.get('link', '')}")


def check_prices(alerted):
    try:
        import yfinance as yf
    except ImportError:
        return
    for sym, threshold in WATCHLIST.items():
        try:
            h = yf.Ticker(sym).history(period="5d")
            if len(h) < 2:
                continue
            chg = (h["Close"].iloc[-1] / h["Close"].iloc[-2] - 1) * 100
            key = f"{sym}:{time.strftime('%Y-%m-%d')}"
            if abs(chg) >= threshold and key not in alerted:
                alerted.add(key)
                send(f"⚠️ {sym} ขยับ {chg:+.2f}% จากวันซื้อขายก่อนหน้า")
        except Exception as ex:
            print("price check error", sym, ex)


def run_once(seen, alerted):
    first_run = not seen
    check_feeds(seen, first_run)
    check_prices(alerted)
    save_state(seen, alerted)


def main():
    if os.getenv("TEST_MESSAGE"):
        send("ทดสอบระบบแจ้งข่าว ✅")
        return
    seen, alerted = load_state()
    if os.getenv("RUN_ONCE"):
        run_once(seen, alerted)
        return
    while True:
        try:
            run_once(seen, alerted)
        except Exception as ex:
            print("error:", ex)
        time.sleep(POLL_SECONDS)


if __name__ == "__main__":
    main()

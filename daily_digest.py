"""
สรุปข่าว Fed + ตลาดหุ้นสหรัฐ + ตลาดหุ้นไทย พร้อมสิ่งที่ควรจับตา -> Discord
(เขียนเป็นภาษาไทย ไม่แนบลิงก์/ชื่อสำนักข่าว)

ตัวแปรที่ต้องตั้ง:
  ANTHROPIC_API_KEY    คีย์จาก console.anthropic.com
  DISCORD_DIGEST_WEBHOOK_URL  Webhook ของช่อง Discord สำหรับข่าวสรุป
                       (ถ้าไม่ตั้ง จะใช้ DISCORD_WEBHOOK_URL ของช่องแจ้งเตือนแทน)
ตัวเลือก:
  ANTHROPIC_MODEL      ค่าเริ่มต้น claude-haiku-5-5 (เปลี่ยนได้)
  DRY_RUN=1            พิมพ์ผลลัพธ์ ไม่ส่งเข้า Discord
เวลาไทยก่อนเที่ยง = สรุปเช้า (ตลาดสหรัฐปิด + มองตลาดไทยเปิด)
เวลาไทยหลังเที่ยง = สรุปบ่าย (ตลาดไทยปิด + มองตลาดสหรัฐคืนนี้)
"""
import calendar
import os
import re
import sys
import time
from datetime import datetime
from zoneinfo import ZoneInfo

import feedparser
import requests

MODEL = os.getenv("ANTHROPIC_MODEL", "claude-haiku-5-5")
MAX_AGE_HOURS = 24
PER_FEED = 15
MAX_HEADLINES = 60
DISCORD_LIMIT = 1900

# ชื่อหมวด: (url, ตัดชื่อสำนักข่าวท้ายพาดหัวหรือไม่)
FEEDS = {
    "นโยบาย Fed": ("https://www.federalreserve.gov/feeds/press_monetary.xml", False),
    "ประกาศ Fed": ("https://www.federalreserve.gov/feeds/press_all.xml", False),
    "หุ้นสหรัฐ": ("https://feeds.finance.yahoo.com/rss/2.0/headline?s=%5EGSPC&region=US&lang=en-US", False),
    "หุ้นสหรัฐ ": ("https://www.cnbc.com/id/20910258/device/rss/rss.html", False),
    "หุ้นไทย": ("https://news.google.com/rss/search?q=%E0%B8%AB%E0%B8%B8%E0%B9%89%E0%B8%99%E0%B9%84%E0%B8%97%E0%B8%A2+OR+SET+index+when:1d&hl=th&gl=TH&ceid=TH:th", True),
    "ดอกเบี้ยไทย": ("https://news.google.com/rss/search?q=%E0%B8%81%E0%B8%99%E0%B8%87+%E0%B8%94%E0%B8%AD%E0%B8%81%E0%B9%80%E0%B8%9A%E0%B8%B5%E0%B9%89%E0%B8%A2+when:1d&hl=th&gl=TH&ceid=TH:th", True),
}

# symbol: ชื่อที่แสดง
MARKETS = {
    "^GSPC": "S&P 500",
    "^IXIC": "Nasdaq",
    "^DJI": "Dow Jones",
    "^SET.BK": "SET",
    "^VIX": "VIX (ความผันผวน)",
    "^TNX": "ผลตอบแทนพันธบัตรสหรัฐ 10 ปี",
    "THB=X": "USD/THB",
    "DX-Y.NYB": "ดัชนีดอลลาร์ (DXY)",
}

SYSTEM = """คุณเป็นผู้ช่วยสรุปข่าวการเงินภาษาไทยให้นักลงทุนรายย่อย เขียนจากข้อมูลที่ให้มาเท่านั้น
กฎ:
- ห้ามใส่ลิงก์ ชื่อสำนักข่าว หรือแหล่งที่มาใดๆ
- ห้ามแต่งตัวเลข วันที่ หรือเหตุการณ์ที่ไม่มีในข้อมูล ถ้าข้อมูลไม่พอให้ข้ามประเด็นนั้น
- ข่าวที่เป็นเรื่องเดียวกันให้รวมเป็นหนึ่งข้อ
- เขียนเป็นภาษาไทยกระชับ ใช้ Discord markdown ความยาวรวมไม่เกิน 1,500 ตัวอักษร
รูปแบบ:
**📌 สรุปข่าวเด่น**
3-6 ข้อ ข้อละ 1-2 ประโยค
**👀 ควรจับตา**
3-5 ข้อ ได้แก่ ตัวเลขตลาดที่ขยับแรงหรือผิดปกติจากข้อมูลตลาด และประเด็นหรือเหตุการณ์ที่ข่าวบอกว่ากำลังจะเกิดขึ้น
ปิดท้ายด้วยบรรทัดเดียว: _สรุปจากพาดหัวข่าว ไม่ใช่คำแนะนำการลงทุน_"""

THAI_DAYS = ["จ.", "อ.", "พ.", "พฤ.", "ศ.", "ส.", "อา."]
THAI_MONTHS = ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.",
               "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."]


def clean_title(title, strip_outlet=False):
    t = re.sub(r"<[^>]+>", "", title or "").strip()
    if strip_outlet:
        t = re.sub(r"\s+-\s+[^-]{2,40}$", "", t)
    return t


def is_fresh(entry, max_age_hours=MAX_AGE_HOURS, now=None):
    t = entry.get("published_parsed") or entry.get("updated_parsed")
    if not t:
        return True
    now = now or time.time()
    return now - calendar.timegm(t) <= max_age_hours * 3600


def dedupe_key(title):
    return re.sub(r"\W+", "", title.lower())[:60]


def collect_headlines():
    feedparser.USER_AGENT = "Mozilla/5.0 (digest-bot)"
    items, seen, failed = [], set(), 0
    for label, (url, strip_outlet) in FEEDS.items():
        try:
            parsed = feedparser.parse(url)
            if not parsed.entries and getattr(parsed, "bozo", False):
                raise RuntimeError("feed error")
        except Exception as ex:
            failed += 1
            print(f"feed failed: {label.strip()} ({type(ex).__name__})")
            continue
        n = 0
        for e in parsed.entries:
            if n >= PER_FEED:
                break
            if not is_fresh(e):
                continue
            title = clean_title(e.get("title", ""), strip_outlet)
            key = dedupe_key(title)
            if not title or key in seen:
                continue
            seen.add(key)
            items.append((label.strip(), title))
            n += 1
    return items[:MAX_HEADLINES], failed


def collect_markets():
    try:
        import yfinance as yf
    except ImportError:
        return []
    lines = []
    for sym, name in MARKETS.items():
        try:
            h = yf.Ticker(sym).history(period="5d", timeout=15)
            if len(h) < 2:
                continue
            last, prev = float(h["Close"].iloc[-1]), float(h["Close"].iloc[-2])
            lines.append(f"{name}: {last:,.2f} ({(last / prev - 1) * 100:+.2f}%)")
        except Exception as ex:
            print(f"market failed: {sym} ({type(ex).__name__})")
    return lines


def build_prompt(now, headlines, markets):
    morning = now.hour < 12
    focus = ("สรุปเช้า: เน้นผลของตลาดสหรัฐที่เพิ่งปิด นโยบาย Fed และสิ่งที่ควรดูก่อนตลาดไทยเปิด"
             if morning else
             "สรุปบ่าย: เน้นผลของตลาดไทยที่ปิดแล้ว และสิ่งที่ควรดูในตลาดสหรัฐคืนนี้")
    parts = [
        f"เวลาตอนนี้: {now.day} {THAI_MONTHS[now.month - 1]} {now.year} {now:%H:%M} (เวลาไทย)",
        focus,
        "",
        "ข้อมูลตลาด (ปิดล่าสุด เทียบวันก่อนหน้า):",
        *(markets or ["(ไม่มีข้อมูล)"]),
        "",
        "พาดหัวข่าว:",
        *([f"[{label}] {title}" for label, title in headlines] or ["(ไม่มีข่าว)"]),
    ]
    return "\n".join(parts)


def call_claude(user_text):
    r = requests.post(
        "https://api.anthropic.com/v1/messages",
        headers={
            "x-api-key": os.environ["ANTHROPIC_API_KEY"],
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        },
        json={
            "model": MODEL,
            "max_tokens": 1200,
            "system": SYSTEM,
            "messages": [{"role": "user", "content": user_text}],
        },
        timeout=90,
    )
    if r.status_code != 200:
        raise RuntimeError(f"Claude API HTTP {r.status_code}: {r.text[:300]}")
    data = r.json()
    return "".join(b.get("text", "") for b in data.get("content", []) if b.get("type") == "text").strip()


def strip_links(text):
    return re.sub(r"https?://\S+", "", text).strip()


def split_chunks(text, limit=DISCORD_LIMIT):
    chunks, cur = [], ""
    for line in text.split("\n"):
        if cur and len(cur) + len(line) + 1 > limit:
            chunks.append(cur)
            cur = ""
        while len(line) > limit:  # บรรทัดยาวผิดปกติ
            chunks.append(line[:limit])
            line = line[limit:]
        cur = f"{cur}\n{line}" if cur else line
    if cur:
        chunks.append(cur)
    return chunks


def webhook_url():
    return os.getenv("DISCORD_DIGEST_WEBHOOK_URL") or os.getenv("DISCORD_WEBHOOK_URL")


def send_discord(text):
    url = webhook_url()
    for chunk in split_chunks(text):
        r = requests.post(url, json={"content": chunk}, timeout=15)
        if r.status_code >= 300:
            raise RuntimeError(f"discord HTTP {r.status_code}")


def main():
    dry = bool(os.getenv("DRY_RUN"))
    missing = []
    if not os.getenv("ANTHROPIC_API_KEY"):
        missing.append("ANTHROPIC_API_KEY")
    if not dry and not webhook_url():
        missing.append("DISCORD_DIGEST_WEBHOOK_URL (หรือ DISCORD_WEBHOOK_URL)")
    if missing:
        print("ยังไม่ได้ตั้งค่า:", ", ".join(missing))
        return 1

    now = datetime.now(ZoneInfo("Asia/Bangkok"))
    headlines, failed = collect_headlines()
    markets = collect_markets()
    if not headlines and not markets:
        print("ไม่มีข้อมูลให้สรุป (ดึงข่าวและราคาไม่ได้ทั้งหมด)")
        return 1

    try:
        body = strip_links(call_claude(build_prompt(now, headlines, markets)))
    except Exception as ex:
        print("สรุปไม่สำเร็จ:", ex)
        return 1
    if not body:
        print("Claude ไม่ได้ส่งข้อความกลับมา")
        return 1

    kind = "เช้า" if now.hour < 12 else "บ่าย"
    header = f"📰 **สรุปตลาด{kind}** — {THAI_DAYS[now.weekday()]} {now.day} {THAI_MONTHS[now.month - 1]}"
    text = f"{header}\n{body}"
    if dry:
        print(text)
        return 0
    try:
        send_discord(text)
    except Exception as ex:
        print("ส่ง Discord ไม่สำเร็จ:", ex)
        return 1
    print(f"ส่งสรุปแล้ว ({len(headlines)} พาดหัว, ข่าวที่ดึงไม่ได้ {failed} แหล่ง)")
    return 0


if __name__ == "__main__":
    sys.exit(main())

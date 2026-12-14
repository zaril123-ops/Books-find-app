import os
import re
import json
import asyncio
import smtplib
from datetime import datetime, timedelta
from urllib.parse import urlparse, quote
from email import encoders
from email.mime.base import MIMEBase
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import httpx
from bs4 import BeautifulSoup

try:
    from ddgs import DDGS
except ImportError:
    from duckduckgo_search import DDGS

GMAIL_USER = os.environ.get("GMAIL_USER", "").strip()
GMAIL_APP_PASS = os.environ.get("GMAIL_APP_PASS", "").strip()
TARGET_EMAIL = os.environ.get("TARGET_EMAIL", "").strip() or GMAIL_USER
GH_BASE = "https://" + "github.com"
REPO_URL = f"{GH_BASE}/{os.environ.get('GITHUB_REPOSITORY', '')}/actions"

SITES_FILE = "israel_book_stores.txt"
WATCHLIST_FILE = "watchlist.json"
REMINDER_FILE = "last_reminder.txt"

OUT_OF_STOCK = ["אזל", "לא זמין", "צוד לי", "מלאי אזל", "לא נמצאו מוצרים", "אין תוצאות", "נמכר"]
SUMMARY_WARNINGS = ["תקציר", "סיכום לבגרות", "חוברת עבודה", "מדריך למידה", "כריכה בלבד"]
CONDITION_KEYWORDS = ["כחדש", "מצב טוב מאוד", "מצב טוב", "כריכה קשה", "כריכה רכה", "מהדורה ראשונה", "חתימת מחבר", "בלאי קל", "משומש"]
HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "he-IL,he;q=0.9,en;q=0.8"
}

def send_email(subject, html_body, attach_backups=True):
    if not GMAIL_USER or not GMAIL_APP_PASS:
        return
    msg = MIMEMultipart("mixed")
    msg["Subject"] = subject
    msg["From"] = GMAIL_USER
    msg["To"] = TARGET_EMAIL
    msg.attach(MIMEText(html_body, "html", "utf-8"))

    if attach_backups:
        for fname in [SITES_FILE, WATCHLIST_FILE]:
            if os.path.exists(fname):
                try:
                    with open(fname, "rb") as f:
                        part = MIMEBase("application", "octet-stream")
                        part.set_payload(f.read())
                    encoders.encode_base64(part)
                    part.add_header("Content-Disposition", f'attachment; filename="{fname}"')
                    msg.attach(part)
                except Exception:
                    pass

    smtp_host = "smtp" + "." + "gmail.com"
    with smtplib.SMTP_SSL(smtp_host, 465, timeout=15) as server:
        server.login(GMAIL_USER, GMAIL_APP_PASS)
        server.sendmail(GMAIL_USER, TARGET_EMAIL, msg.as_string())

def check_45_day_reminder():
    now = datetime.now()
    send_now = False
    if not os.path.exists(REMINDER_FILE):
        send_now = True
    else:
        with open(REMINDER_FILE, "r") as f:
            try:
                if now - datetime.fromisoformat(f.read().strip()) >= timedelta(days=45):
                    send_now = True
            except Exception:
                send_now = True
    if send_now:
        html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;">
        <h3>⏰ תזכורת תחזוקה: שמירה על מעקב הספרים פעיל</h3>
        <p>לחץ על הקישור הבא, בחר בצד שמאל ב-<b>Book Stock Watcher 24/7</b> ולחץ על <b>Run workflow</b> כדי להאריך את המעקב ב-60 יום נוספים:</p>
        <p><a href="{REPO_URL}">מעבר לעמוד האישור ב-GitHub</a></p>
        <p><small>מצורפים למייל זה קובצי הגיבוי העדכניים של החנויות והמעקב שלך.</small></p></div>"""
        send_email("⏰ תזכורת: לחץ לאישור המשך מעקב ספרים 24/7", html, attach_backups=True)
        with open(REMINDER_FILE, "w") as f:
            f.write(now.isoformat())

def normalize_hebrew(text):
    text = re.sub(r'[^\w\s]', ' ', text)
    return " ".join(text.replace('יי', 'י').replace('וו', 'ו').split())

def check_match(book_name, author_name, page_text):
    norm_page = normalize_hebrew(page_text)
    if book_name:
        norm_book = normalize_hebrew(book_name)
        words = [w for w in norm_book.split() if len(w) > 2]
        if norm_book not in norm_page and not (words and all(w in norm_page for w in words)):
            return False
    if author_name:
        norm_author = normalize_hebrew(author_name)
        words = [w for w in norm_author.split() if len(w) > 1]
        if norm_author not in norm_page and not (words and all(w in norm_page for w in words)):
            return False
    return True

def extract_price_and_details(text):
    valid_prices = []
    for match in re.finditer(r'(\d{2,4})\s*(?:₪|ש"ח|ש״ח)', text):
        price = int(match.group(1))
        if 15 <= price <= 2500:
            ctx = text[max(0, match.start() - 25):min(len(text), match.end() + 25)]
            if not any(b in ctx for b in ["משלוח", "מעל", "חינם", "הנחה", "קופון"]):
                valid_prices.append(price)
    found_cond = [c for c in CONDITION_KEYWORDS if c in text]
    cond_str = ", ".join(found_cond[:2]) if found_cond else "לא צוין"
    if any(w in text for w in SUMMARY_WARNINGS):
        cond_str += " (⚠️ ייתכן תקציר/חוברת)"
    return (min(valid_prices) if valid_prices else None), cond_str

async def scan_one(client, semaphore, base_url, query_text, book_name, author_name):
    async with semaphore:
        domain_clean = urlparse(base_url).netloc.replace("www.", "")
        enc_utf8 = quote(query_text)
        try:
            enc_win = quote(query_text.encode("windows-1255"))
        except Exception:
            enc_win = enc_utf8
        blocked = True
        for url in [f"{base_url.rstrip('/')}/?s={enc_utf8}", f"{base_url.rstrip('/')}/search?q={enc_utf8}", f"{base_url.rstrip('/')}/catalog?search={enc_utf8}", f"{base_url.rstrip('/')}/search.asp?q={enc_win}"]:
            try:
                resp = await client.get(url, timeout=8.0, follow_redirects=True)
                if resp.status_code < 400 and len(resp.text) > 500:
                    blocked = False
                    body_text = BeautifulSoup(resp.text, "html.parser").get_text(" ", strip=True)
                    if check_match(book_name, author_name, body_text):
                        if any(w in body_text for w in OUT_OF_STOCK) and "הוספה לסל" not in body_text and "הוסף לסל" not in body_text:
                            return None
                        price, cond = extract_price_and_details(body_text)
                        return {
                            "status": "in",
                            "price_num": price if price else 999999,
                            "מחיר": f"{price} ₪" if price else "לבדיקה",
                            "חנות / אתר": domain_clean,
                            "מצב / הערות": cond,
                            "קישור": str(resp.url)
                        }
            except Exception:
                continue
        return {"status": "blocked", "domain": domain_clean} if blocked else None

async def main():
    check_45_day_reminder()
    if not os.path.exists(WATCHLIST_FILE) or not os.path.exists(SITES_FILE):
        return
    with open(SITES_FILE, "r", encoding="utf-8") as f:
        sites = set(line.strip() for line in f if line.strip())
    with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
        watchlist = json.load(f)
    if not watchlist:
        return

    async with httpx.AsyncClient(headers=HEADERS, verify=False) as client:
        semaphore = asyncio.Semaphore(8)
        for item in watchlist:
            book, author = item.get("book", ""), item.get("author", "")
            q_text = f"{book} {author}".strip()
            raw_res = [r for r in await asyncio.gather(*[scan_one(client, semaphore, s, q_text, book, author) for s in sites]) if r]
            results = [r for r in raw_res if r.get("status") == "in"]
            blocked = [r["domain"] for r in raw_res if r.get("status") == "blocked"]

            found_urls = {x["קישור"] for x in results}
            queries = [f'"{q_text}" (למכירה OR מחיר OR "יד שנייה" OR משומש)']
            if blocked:
                for i in range(0, min(len(blocked), 15), 5):
                    sites_or = " OR ".join([f"site:{d}" for d in blocked[i:i+5]])
                    queries.append(f'"{q_text}" ({sites_or})')

            for sq in queries:
                try:
                    for hit in DDGS().text(sq, region="il-he", max_results=10):
                        link = hit.get("href", "")
                        snip = f"{hit.get('title', '')} {hit.get('body', '')}"
                        if link and link not in found_urls and check_match(book, author, snip) and not any(w in snip for w in OUT_OF_STOCK):
                            price, cond = extract_price_and_details(snip)
                            results.append({
                                "status": "in",
                                "price_num": price if price else 999999,
                                "מחיר": f"{price} ₪" if price else "לבדיקה באתר",
                                "חנות / אתר": urlparse(link).netloc.replace("www.", ""),
                                "מצב / הערות": cond,
                                "קישור": link
                            })
                            found_urls.add(link)
                except Exception:
                    continue

            results.sort(key=lambda x: x["price_num"])
            prev_urls = {x["קישור"] for x in item.get("known_offers", [])}
            new_offers = [x for x in results if x["קישור"] not in prev_urls]
            item["known_offers"] = results

            if new_offers:
                rows_html = "".join([f"<li>{'🆕 <b>חדש!</b>' if x['קישור'] not in prev_urls else '📌 זמין:'} <b>{x['מחיר']}</b> | {x['חנות / אתר']} ({x['מצב / הערות']}) — <a href='{x['קישור']}'>לרכישה</a></li>" for x in results])
                html = f"<div dir='rtl' style='font-family:Arial,sans-serif;'><h3>🔔 מלאי חדש עבור: {q_text}</h3><ul>{rows_html}</ul><p><small>מצורפים קובצי הגיבוי העדכניים לשמירה ב-Drive.</small></p></div>"
                send_email(f"🔔 מלאי חדש: {q_text} ({results[0]['מחיר']})", html, attach_backups=True)

    with open(WATCHLIST_FILE, "w", encoding="utf-8") as f:
        json.dump(watchlist, f, ensure_ascii=False, indent=2)

if __name__ == "__main__":
    asyncio.run(main())

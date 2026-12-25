import os
import re
import json
import base64
import asyncio
import smtplib
from datetime import datetime, timedelta
from urllib.parse import urlparse, quote, urljoin
from email import encoders
from email.mime.base import MIMEBase
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import httpx
import requests
from bs4 import BeautifulSoup

try:
    from ddgs import DDGS
except ImportError:
    from duckduckgo_search import DDGS

GMAIL_USER = os.environ.get("GMAIL_USER", "").strip()
GMAIL_APP_PASS = os.environ.get("GMAIL_APP_PASS", "").strip()
TARGET_EMAIL = os.environ.get("TARGET_EMAIL", "").strip() or GMAIL_USER
GITHUB_TOKEN = os.environ.get("GITHUB_TOKEN", "").strip()
GITHUB_REPO = os.environ.get("GITHUB_REPOSITORY", "").strip()

GH_BASE = "https://" + "github.com"
GH_API = "https://api." + "github.com"
REPO_URL = f"{GH_BASE}/{GITHUB_REPO}/actions"

SITES_FILE = "israel_book_stores.txt"
WATCHLIST_FILE = "watchlist.json"
REMINDER_FILE = "last_reminder.txt"

OUT_OF_STOCK = ["אזל המלאי", "אזל", "לא זמין", "צוד לי", "מלאי אזל", "לא נמצאו מוצרים", "אין תוצאות", "נמכר", "אין עותקים למכירה", "עדכנו אותי", "לא במלאי"]
BUY_SIGNALS = ["הוספה לסל", "הוסף לסל", "הוספה לעגלה", "הוסף לעגלה", "לרכישה", "קנה עכשיו", "add to cart", "add-to-cart"]
NON_PHYSICAL_EXCLUDE = ["ספר דיגיטלי", "ספר קולי", "קובץ pdf", "לקריאה באפליקציית עברית", "סימנייה בלבד", "פוסטר בלבד"]
SUMMARY_WARNINGS = ["תקציר", "סיכום לבגרות", "חוברת עבודה", "מדריך למידה", "כריכה בלבד"]
CONDITION_KEYWORDS = ["כחדש", "מצב טוב מאוד", "מצב טוב", "כריכה קשה", "כריכה רכה", "מהדורה ראשונה", "חתימת מחבר", "בלאי קל", "משומש"]
HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36", "Accept-Language": "he-IL,he;q=0.9,en;q=0.8"}

def save_file_via_api(filepath, content_str, msg):
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content_str)
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return
    url = f"{GH_API}/repos/{GITHUB_REPO}/contents/{filepath}"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        r = requests.get(url, headers=headers, timeout=10)
        sha = r.json().get("sha") if r.status_code == 200 else None
        payload = {"message": msg, "content": base64.b64encode(content_str.encode("utf-8")).decode("utf-8")}
        if sha:
            payload["sha"] = sha
        requests.put(url, headers=headers, json=payload, timeout=10)
    except Exception:
        pass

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

def check_55_day_reminder():
    now = datetime.now()
    send_now = False
    if not os.path.exists(REMINDER_FILE):
        send_now = True
    else:
        with open(REMINDER_FILE, "r") as f:
            try:
                if now - datetime.fromisoformat(f.read().strip()) >= timedelta(days=55):
                    send_now = True
            except Exception:
                send_now = True
    if send_now:
        html = f"""<div dir="rtl" style="font-family:Arial,sans-serif;">
        <h3>⏰ תזכורת תחזוקה (פעם ב-55 יום): שמירה על מעקב הספרים פעיל</h3>
        <p>לחץ על הקישור הבא, בחר בצד שמאל ב-<b>Book Stock Watcher 24/7</b> ולחץ על <b>Run workflow</b> כדי להאריך את המעקב ב-60 יום נוספים:</p>
        <p><a href="{REPO_URL}">מעבר לעמוד האישור ב-GitHub</a></p>
        <p><small>מצורפים למייל זה קובצי הגיבוי העדכניים של החנויות והמעקב שלך.</small></p></div>"""
        send_email("⏰ תזכורת (55 יום): לחץ לאישור המשך מעקב ספרים 24/7", html, attach_backups=True)
        save_file_via_api(REMINDER_FILE, now.isoformat(), "Update 55-day reminder timestamp")
def normalize_hebrew(text):
    text = re.sub(r'[^\w\s]', ' ', text).replace('יי', 'י').replace('וו', 'ו')
    words = [w[1:] if len(w) > 3 and w.startswith('ה') else w for w in text.split()]
    return " ".join(words)
    
def check_strict_title_match(book_name, author_name, title_text, body_text):
    norm_title, norm_body = normalize_hebrew(title_text), normalize_hebrew(body_text)
    if book_name:
        norm_book = normalize_hebrew(book_name)
        words = [w for w in norm_book.split() if len(w) > 2]
        if norm_book not in norm_title and not (words and all(w in norm_title for w in words)):
            return False
        if author_name:
            norm_author = normalize_hebrew(author_name)
            a_words = [w for w in norm_author.split() if len(w) > 1]
            if norm_author not in norm_body and not (a_words and all(w in norm_body for w in a_words)):
                return False
    elif author_name:
        norm_author = normalize_hebrew(author_name)
        a_words = [w for w in norm_author.split() if len(w) > 1]
        if norm_author not in norm_title and not (a_words and all(w in norm_title for w in a_words)):
            return False
    return True

def extract_price_and_details(soup_or_text):
    if isinstance(soup_or_text, BeautifulSoup):
        text = soup_or_text.get_text(" ", strip=True)
        priority_text = " ".join(t.get_text(" ", strip=True) for t in soup_or_text.select(".price, .woocommerce-Price-amount, [class*='price'], [itemprop='price']"))
    else:
        text = priority_text = soup_or_text
    valid_prices = []
    for src in [priority_text, text]:
        for pat in [r'(\d{2,4})(?:\.\d{1,2})?\s*(?:₪|ש"ח|ש״ח|NIS)', r'(?:₪|ש"ח|ש״ח)\s*(\d{2,4})(?:\.\d{1,2})?']:
            for match in re.finditer(pat, src):
                price = int(match.group(1))
                ctx = src[max(0, match.start() - 25):min(len(src), match.end() + 25)]
                if 15 <= price <= 2500 and not any(b in ctx for b in ["משלוח", "מעל", "חינם", "הנחה", "קופון"]):
                    valid_prices.append(price)
        if valid_prices:
            break
    found_cond = [c for c in CONDITION_KEYWORDS if c in text]
    cond_str = ", ".join(found_cond[:2]) if found_cond else "לא צוין"
    if any(w in text for w in SUMMARY_WARNINGS):
        cond_str += " (⚠️ ייתכן תקציר/חוברת)"
    return (min(valid_prices) if valid_prices else None), cond_str

def find_direct_product_link(soup, current_url, book_name, author_name):
    words = [w for w in normalize_hebrew(book_name or author_name).split() if len(w) > 2]
    if not words:
        return None
    base_dom = urlparse(current_url).netloc.replace("www.", "")
    for a in soup.find_all("a", href=True):
        href = a["href"].strip()
        if not href or href.startswith("#") or "javascript:" in href or "?s=" in href or "search" in href:
            continue
        full_u = urljoin(current_url, href)
        if urlparse(full_u).netloc.replace("www.", "") != base_dom or full_u == current_url:
            continue
        if all(w in normalize_hebrew(f"{a.get_text(' ', strip=True)} {a.get('title', '')}") for w in words):
            return full_u
    return None

PROXY_URL = "https://" + "hidden-term-e5d4.zaril123" + ".workers.dev"
PROXY_COUNT = 0

async def fetch_with_fallback(client, target_url):
    global PROXY_COUNT
    try:
        r = await client.get(target_url, timeout=5.0, follow_redirects=True)
        if r.status_code < 400 and len(r.text) > 500:
            return r
    except Exception:
        pass
    if PROXY_COUNT < 99980:
        PROXY_COUNT += 1
        try:
            r_p = await client.get(f"{PROXY_URL}/?url={quote(target_url, safe='')}", timeout=7.0, follow_redirects=True)
            if r_p.status_code < 400 and len(r_p.text) > 500:
                return r_p
        except Exception:
            pass
    return None

async def scan_one(client, semaphore, base_url, query_text, book_name, author_name):
    async with semaphore:
        domain_clean = urlparse(base_url).netloc.replace("www.", "")
        if not domain_clean:
            return None
        enc_utf8 = quote(query_text)
        blocked = True
        for url in [f"{base_url.rstrip('/')}/?s={enc_utf8}", f"{base_url.rstrip('/')}/search?q={enc_utf8}"]:
            resp = await fetch_with_fallback(client, url)
            if resp is not None:
                blocked = False
                soup = BeautifulSoup(resp.text, "html.parser")
                final_url = url
                if "?s=" in final_url or "search" in final_url:
                    direct_u = find_direct_product_link(soup, final_url, book_name, author_name)
                    if direct_u:
                        r2 = await fetch_with_fallback(client, direct_u)
                        if r2 is not None:
                            soup, final_url = BeautifulSoup(r2.text, "html.parser"), direct_u
                headings = " ".join(h.get_text(" ", strip=True) for h in soup.select("title, h1, h2, .product-title, .entry-title"))
                body_text = soup.get_text(" ", strip=True)
                low_body = body_text.lower()
                if any(ex in low_body for ex in NON_PHYSICAL_EXCLUDE):
                    return None
                if check_strict_title_match(book_name, author_name, headings, body_text):
                    if "simania.co.il" in domain_clean and "למכירה" not in body_text:
                        return None
                    if any(w in body_text for w in OUT_OF_STOCK):
                        return None
                    if not any(b in low_body for b in BUY_SIGNALS) and "למכירה" not in body_text:
                        return None
                    price, cond = extract_price_and_details(soup)
                    return {"status": "in", "price_num": price if price else 999999, "מחיר": f"{price} ₪" if price else "מחיר לבדיקה בדף", "חנות / אתר": domain_clean, "מצב / הערות": cond, "קישור": final_url}
        return {"status": "blocked", "domain": domain_clean} if blocked else None
async def main():
    check_55_day_reminder()
    if not os.path.exists(WATCHLIST_FILE) or not os.path.exists(SITES_FILE):
        return
    with open(SITES_FILE, "r", encoding="utf-8") as f:
        sites = set(line.strip() for line in f if line.strip())
    with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
        watchlist = json.load(f)
    if not watchlist:
        return
    changed_wl = False
    async with httpx.AsyncClient(headers=HEADERS, verify=False) as client:
        semaphore = asyncio.Semaphore(12)
        for item in watchlist:
            book, author = item.get("book", ""), item.get("author", "")
            q_text = f"{book} {author}".strip()
            raw_res = [r for r in await asyncio.gather(*[scan_one(client, semaphore, s, q_text, book, author) for s in sites]) if r]
            results = [r for r in raw_res if r.get("status") == "in"]
            blocked = [r["domain"] for r in raw_res if r.get("status") == "blocked"]
            found_urls = {x["קישור"] for x in results}
            core_term = (book or author).strip()
            queries = [f'"{core_term}" {author} (למכירה OR מחיר OR "יד שנייה" OR משומש OR ₪)'.strip()]
            for i in range(0, min(len(blocked), 30), 5):
                grp = " OR ".join([f"site:{d}" for d in blocked[i:i+5]])
                queries.append(f'({grp}) {core_term}')
            for sq in queries:
                try:
                    for hit in DDGS().text(sq, region="il-he", max_results=6):
                        link, t_part = hit.get("href", ""), hit.get("title", "")
                        snip = f"{t_part} {hit.get('body', '')}"
                        if not link or link in found_urls or any(ex in snip.lower() for ex in NON_PHYSICAL_EXCLUDE):
                            continue
                        if "simania.co.il" in link and "למכירה" not in snip:
                            continue
                        if check_strict_title_match(book, author, t_part, snip) and not any(w in snip for w in OUT_OF_STOCK):
                            price, cond = extract_price_and_details(snip)
                            results.append({"status": "in", "price_num": price if price else 999999, "מחיר": f"{price} ₪" if price else "מחיר לבדיקה בדף", "חנות / אתר": urlparse(link).netloc.replace("www.", ""), "מצב / הערות": cond, "קישור": link})
                            found_urls.add(link)
                except Exception:
                    continue
            results.sort(key=lambda x: x["price_num"])
            prev_stores = {x["חנות / אתר"] for x in item.get("known_offers", [])}
            curr_stores = {x["חנות / אתר"] for x in results}
            new_offers = [x for x in results if x["חנות / אתר"] not in prev_stores]
            if curr_stores != prev_stores:
                changed_wl = True
            item["known_offers"] = results
            if new_offers:
                first_price = results[0]["מחיר"]
                first_price = results[0]["מחיר"]
                rows_html = "".join([f"<li>{'🆕 <b>חדש!</b>' if x['חנות / אתר'] not in prev_stores else '📌 קיים במלאי:'} <b>{x['מחיר']}</b> | {x['חנות / אתר']} ({x['מצב / הערות']}) — <a href='{x['קישור']}'>מעבר לעמוד הספר והרכישה</a></li>" for x in results])
                html = f"<div dir='rtl' style='font-family:Arial,sans-serif;'><h3>🔔 מלאי חדש עבור: {q_text}</h3><ul>{rows_html}</ul><p><small>מצורפים קובצי הגיבוי העדכניים לשמירה ב-Drive.</small></p></div>"
                send_email(f"🔔 מלאי חדש: {q_text} (החל מ-{first_price})", html, attach_backups=True)
    if changed_wl:
        save_file_via_api(WATCHLIST_FILE, json.dumps(watchlist, ensure_ascii=False, indent=2), "Update watchlist stock")

if __name__ == "__main__":
    asyncio.run(main())

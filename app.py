import os
import re
import json
import base64
import asyncio
import smtplib
from urllib.parse import urlparse, quote
from email.mime.text import MIMEText
from email.mime.multipart import MIMEMultipart
import httpx
import requests
import pandas as pd
import streamlit as st
from bs4 import BeautifulSoup

try:
    from ddgs import DDGS
except ImportError:
    from duckduckgo_search import DDGS

st.set_page_config(page_title="איתור ומעקב ספרים", page_icon="📚", layout="centered")

st.markdown("""
<style>
html, body, [class*="css"], .stApp {
    direction: rtl;
    text-align: right;
    font-family: 'Segoe UI', Tahoma, sans-serif;
}
.stTabs [data-baseweb="tab-list"] {
    gap: 8px;
    justify-content: center;
}
.stButton > button {
    width: 100%;
    border-radius: 10px;
    font-weight: 600;
}
</style>
""", unsafe_allow_html=True)

def get_conf(key, default=""):
    if key in st.secrets:
        return str(st.secrets[key]).strip()
    return os.environ.get(key, default).strip()

GMAIL_USER = get_conf("GMAIL_USER")
GMAIL_APP_PASS = get_conf("GMAIL_APP_PASS")
TARGET_EMAIL = get_conf("TARGET_EMAIL") or GMAIL_USER
GITHUB_TOKEN = get_conf("GITHUB_TOKEN")
GITHUB_REPO = get_conf("GITHUB_REPO")

SITES_FILE = "israel_book_stores.txt"
WATCHLIST_FILE = "watchlist.json"

DEFAULT_SITES = [
    "https://rebooks.org.il",
    "https://booksefer.co.il",
    "https://kedmat-eden.com",
    "https://halperbooks.com",
    "https://mila-books.co.il",
    "https://proza.co.il",
    "https://avishagbooks.co.il",
    "https://simania.co.il",
    "https://e-vrit.co.il",
    "https://indiebook.co.il",
    "https://steimatzky.co.il",
    "https://booknet.co.il",
    "https://kinbooks.co.il",
    "https://am-oved.co.il",
    "https://keter-books.co.il"
]

OUT_OF_STOCK = ["אזל", "לא זמין", "צוד לי", "מלאי אזל", "לא נמצאו מוצרים", "אין תוצאות", "נמכר"]
SUMMARY_WARNINGS = ["תקציר", "סיכום לבגרות", "חוברת עבודה", "מדריך למידה", "כריכה בלבד"]
CONDITION_KEYWORDS = ["כחדש", "מצב טוב מאוד", "מצב טוב", "כריכה קשה", "כריכה רכה", "מהדורה ראשונה", "חתימת מחבר", "בלאי קל", "משומש"]
IGNORE_DOMAINS = ["wikipedia", "facebook", "instagram", "youtube", "ynet", "haaretz", "mako", "walla", "timeout", "calcalist", "globes", "nli.org.il", "kotar", "google", "bing"]

HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36",
    "Accept-Language": "he-IL,he;q=0.9,en;q=0.8"
}

def sync_to_github(filepath, content_str, commit_msg):
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content_str)
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return
    url = f"https://github.com{GITHUB_REPO}/contents/{filepath}"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        r = requests.get(url, headers=headers, timeout=8)
        sha = r.json().get("sha") if r.status_code == 200 else None
        payload = {
            "message": commit_msg,
            "content": base64.b64encode(content_str.encode("utf-8")).decode("utf-8")
        }
        if sha:
            payload["sha"] = sha
        requests.put(url, headers=headers, json=payload, timeout=8)
    except Exception:
        pass

def load_sites():
    if os.path.exists(SITES_FILE):
        with open(SITES_FILE, "r", encoding="utf-8") as f:
            sites = set(line.strip() for line in f if line.strip())
            if sites:
                return sites
    s = set(DEFAULT_SITES)
    save_sites(s)
    return s

def save_sites(sites_set):
    content = "\n".join(sorted(sites_set)) + "\n"
    sync_to_github(SITES_FILE, content, "Update stores list from App")

def load_watchlist():
    if os.path.exists(WATCHLIST_FILE):
        with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_watchlist(data):
    content = json.dumps(data, ensure_ascii=False, indent=2)
    sync_to_github(WATCHLIST_FILE, content, "Update watchlist from App")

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

async def scan_one_site(client, semaphore, base_url, query_text, book_name, author_name):
    async with semaphore:
        domain_clean = urlparse(base_url).netloc.replace("www.", "")
        enc_utf8 = quote(query_text)
        try:
            enc_win = quote(query_text.encode("windows-1255"))
        except Exception:
            enc_win = enc_utf8

        candidate_urls = [
            f"{base_url.rstrip('/')}/?s={enc_utf8}",
            f"{base_url.rstrip('/')}/search?q={enc_utf8}",
            f"{base_url.rstrip('/')}/catalog?search={enc_utf8}",
            f"{base_url.rstrip('/')}/search.asp?q={enc_win}"
        ]
        for url in candidate_urls:
            try:
                resp = await client.get(url, timeout=8.0, follow_redirects=True)
                if resp.status_code < 400 and len(resp.text) > 500:
                    soup = BeautifulSoup(resp.text, "html.parser")
                    body_text = soup.get_text(" ", strip=True)
                    if check_match(book_name, author_name, body_text):
                        is_out = any(w in body_text for w in OUT_OF_STOCK) and "הוספה לסל" not in body_text and "הוסף לסל" not in body_text
                        if is_out:
                            return {"status": "out", "site": domain_clean}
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
        return None

async def run_full_search(book_name, author_name, sites_set):
    query_text = f"{book_name} {author_name}".strip()
    in_stock, out_stock = [], []
    checked_domains = set(urlparse(s).netloc.replace("www.", "") for s in sites_set)
    new_added = 0

    async with httpx.AsyncClient(headers=HEADERS, verify=False) as client:
        semaphore = asyncio.Semaphore(8)
        tasks = [scan_one_site(client, semaphore, s, query_text, book_name, author_name) for s in sites_set]
        results = await asyncio.gather(*tasks)

        for r in results:
            if r:
                if r["status"] == "in":
                    in_stock.append(r)
                else:
                    out_stock.append(r["site"])

        ddg_query = f'"{query_text}" (למכירה OR מחיר OR "יד שנייה" OR משומש)'
        try:
            for item in DDGS().text(ddg_query, region="il-he", max_results=15):
                link = item.get("href", "")
                if not link:
                    continue
                parsed = urlparse(link)
                base_url = f"{parsed.scheme}://{parsed.netloc}"
                domain_clean = parsed.netloc.replace("www.", "")
                if domain_clean and domain_clean not in checked_domains and not any(b in domain_clean.lower() for b in IGNORE_DOMAINS):
                    if base_url.startswith("http") and base_url not in sites_set:
                        sites_set.add(base_url)
                        new_added += 1
                    try:
                        resp = await client.get(link, timeout=8.0, follow_redirects=True)
                        if resp.status_code < 400:
                            body_text = BeautifulSoup(resp.text, "html.parser").get_text(" ", strip=True)
                            if check_match(book_name, author_name, body_text):
                                if any(w in body_text for w in OUT_OF_STOCK) and "הוספה לסל" not in body_text:
                                    out_stock.append(domain_clean)
                                else:
                                    price, cond = extract_price_and_details(body_text)
                                    in_stock.append({
                                        "status": "in",
                                        "price_num": price if price else 999999,
                                        "מחיר": f"{price} ₪" if price else "לבדיקה",
                                        "חנות / אתר": domain_clean,
                                        "מצב / הערות": cond,
                                        "קישור": link
                                    })
                                    checked_domains.add(domain_clean)
                    except Exception:
                        pass
        except Exception:
            pass

    if new_added > 0:
        save_sites(sites_set)
    in_stock.sort(key=lambda x: x["price_num"])
    return in_stock, list(set(out_stock)), new_added

def send_email_alert(subject, html_body):
    if not GMAIL_USER or not GMAIL_APP_PASS:
        return False, "חסרים פרטי מייל בהגדרות Secrets."
    msg = MIMEMultipart("alternative")
    msg["Subject"] = subject
    msg["From"] = GMAIL_USER
    msg["To"] = TARGET_EMAIL
    msg.attach(MIMEText(html_body, "html", "utf-8"))
    try:
        with smtplib.SMTP_SSL("gmail.com", 465, timeout=10) as server:
            server.login(GMAIL_USER, GMAIL_APP_PASS)
            server.sendmail(GMAIL_USER, TARGET_EMAIL, msg.as_string())
        return True, f"המייל נשלח בהצלחה ל-{TARGET_EMAIL}!"
    except Exception as e:
        return False, f"שגיאה בשליחה: {e}"

st.title("📚 איתור ומעקב ספרים")
sites_set = load_sites()
st.caption(f"מאגר פעיל: {len(sites_set)} חנויות ואתרי ספרים בישראל | התראות למייל: {TARGET_EMAIL}")

tab1, tab2, tab3 = st.tabs(["🔍 חיפוש מהיר", "📋 רשימת מעקב", "🏪 חנויות ואבחון"])

with tab1:
    book_in = st.text_input("שם הספר", placeholder="לדוגמה: האל פאן הגדול")
    author_in = st.text_input("שם המחבר (אופציונלי)", placeholder="שם מלא או חלקי")
    col1, col2 = st.columns(2)
    with col1:
        do_search = st.button("🔍 חפש עכשיו", type="primary")
    with col2:
        do_watch = st.button("➕ הוסף למעקב")

    if do_search:
        if not book_in.strip() and not author_in.strip():
            st.warning("יש להקליד שם ספר או שם מחבר.")
        else:
            with st.spinner(f"סורק {len(sites_set)} אתרים ורשת פתוחה..."):
                in_stock, out_stock, added = asyncio.run(run_full_search(book_in.strip(), author_in.strip(), sites_set))
            if added:
                st.info(f"נוספו {added} חנויות חדשות למאגר!")
            if in_stock:
                st.success(f"נמצאו {len(in_stock)} אפשרויות זמינות במלאי:")
                df = pd.DataFrame([{"מחיר": x["מחיר"], "חנות / אתר": x["חנות / אתר"], "מצב / הערות": x["מצב / הערות"], "קישור": x["קישור"]} for x in in_stock])
                st.dataframe(df, column_config={"קישור": st.column_config.LinkColumn("רכישה", display_text="מעבר לחנות ↗")}, hide_index=True, use_container_width=True)
            else:
                st.error("לא נמצאו כרגע עותקים זמינים במלאי.")
            if out_stock:
                st.caption(f"מופיע אך אזל מהמלאי: {', '.join(out_stock)}")

    if do_watch:
        if not book_in.strip() and not author_in.strip():
            st.warning("יש להקליד שם ספר או מחבר לפני הוספה למעקב.")
        else:
            wl = load_watchlist()
            if any(i["book"] == book_in.strip() and i["author"] == author_in.strip() for i in wl):
                st.info("פריט זה כבר נמצא ברשימת המעקב.")
            else:
                with st.spinner("שומר מצב מלאי ראשוני למעקב..."):
                    in_stock, _, _ = asyncio.run(run_full_search(book_in.strip(), author_in.strip(), sites_set))
                    wl.append({"book": book_in.strip(), "author": author_in.strip(), "known_offers": in_stock})
                    save_watchlist(wl)
                st.success(f"נוסף למעקב! נשמרו {len(in_stock)} אופציות קיימות להשוואה.")

with tab2:
    wl = load_watchlist()
    if st.button("✉️ שלח מייל ניסיון לבדיקה"):
        ok, msg = send_email_alert("🔔 בדיקת מערכת איתור ספרים", "<div dir='rtl'><p>החיבור למייל מהאפליקציה עובד מצוין!</p></div>")
        (st.success if ok else st.error)(msg)

    if not wl:
        st.info("רשימת המעקב ריקה כרגע. הוסף ספרים דרך לשונית 'חיפוש מהיר'.")
    else:
        for idx, item in enumerate(wl):
            c1, c2 = st.columns([4, 1])
            with c1:
                st.write(f"📖 **{item['book']}** {('(' + item['author'] + ')') if item['author'] else ''} — זמין ב-{len(item.get('known_offers', []))} חנויות")
            with c2:
                if st.button("🗑️ הסר", key=f"del_w_{idx}"):
                    wl.pop(idx)
                    save_watchlist(wl)
                    st.rerun()

with tab3:
    new_url = st.text_input("הוספת אתר חדש ידנית", placeholder="https://example.co.il")
    if st.button("➕ שמור אתר במאגר"):
        if new_url.strip().startswith("http"):
            sites_set.add(new_url.strip())
            save_sites(sites_set)
            st.success("האתר נוסף למאגר!")
            st.rerun()
        else:
            st.warning("יש להזין כתובת מלאה המתחילה ב-https://")

    if st.button("🩺 הפעל אבחון תקינות לכל האתרים"):
        async def diag():
            async with httpx.AsyncClient(headers=HEADERS, verify=False) as client:
                async def chk(u):
                    dom = urlparse(u).netloc.replace("www.", "")
                    try:
                        r = await client.get(u, timeout=7.0, follow_redirects=True)
                        return f"✅ {dom} — תקין" if r.status_code < 400 else f"❌ {dom} — שגיאה ({r.status_code})"
                    except Exception:
                        return f"❌ {dom} — אין תגובה / חסום"
                return await asyncio.gather(*[chk(s) for s in sorted(sites_set)])
        with st.spinner("בודק את כל החנויות..."):
            for line in asyncio.run(diag()):
                st.write(line)

    col_dl1, col_dl2 = st.columns(2)
    with col_dl1:
        st.download_button("📥 הורד גיבוי חנויות", data="\n".join(sorted(sites_set)), file_name="israel_book_stores.txt", mime="text/plain")
    with col_dl2:
        st.download_button("📥 הורד גיבוי מעקב", data=json.dumps(load_watchlist(), ensure_ascii=False, indent=2), file_name="watchlist.json", mime="application/json")

    with st.expander(f"צפייה ועריכה של רשימת החנויות ({len(sites_set)})"):
        for s in sorted(sites_set):
            sc1, sc2 = st.columns([4, 1])
            with sc1:
                st.write(s)
            with sc2:
                if st.button("הסר", key=f"rem_{s}"):
                    sites_set.discard(s)
                    save_sites(sites_set)
                    st.rerun()

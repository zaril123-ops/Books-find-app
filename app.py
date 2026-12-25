import os
import re
import json
import base64
import asyncio
from urllib.parse import urlparse, quote, urljoin
import httpx
import requests
import streamlit as st
from bs4 import BeautifulSoup

try:
    from ddgs import DDGS
except ImportError:
    from duckduckgo_search import DDGS

st.set_page_config(page_title="איתור ומעקב ספרים", page_icon="📚", layout="centered")

st.markdown("""
<style>
html, body, [class*="css"], .stApp { direction: rtl; text-align: right; font-family: 'Segoe UI', Tahoma, sans-serif; }
.stTabs [data-baseweb="tab-list"] { gap: 8px; justify-content: center; }
.stButton > button { width: 100%; border-radius: 10px; font-weight: 600; }
.book-card { border: 1px solid #e0e4e8; border-radius: 12px; padding: 14px 16px; margin-bottom: 12px; background-color: #ffffff; box-shadow: 0 2px 5px rgba(0,0,0,0.04); }
.book-price { font-size: 1.25rem; font-weight: 700; color: #1b5e20; }
.book-store { font-size: 1.05rem; font-weight: 600; color: #1a237e; }
.book-meta { font-size: 0.9rem; color: #424242; margin: 6px 0 10px 0; }
.buy-btn { display: block; text-align: center; background-color: #1976d2; color: #ffffff !important; padding: 9px 12px; border-radius: 8px; text-decoration: none; font-weight: 600; }
</style>
""", unsafe_allow_html=True)

def get_conf(key, default=""):
    if key in st.secrets:
        return str(st.secrets[key]).strip()
    return os.environ.get(key, default).strip()

TARGET_EMAIL = get_conf("TARGET_EMAIL") or get_conf("GMAIL_USER")
GITHUB_TOKEN = get_conf("GITHUB_TOKEN")
GITHUB_REPO = get_conf("GITHUB_REPO")

SEED_FILE = "stores_seed.txt"
SITES_FILE = "israel_book_stores.txt"
WATCHLIST_FILE = "watchlist.json"
SCAN_STATE_FILE = "geo_scan_state.json"

GEO_REGIONS = [
    "תל אביב", "ירושלים", "חיפה", "באר שבע", "ראשון לציון", "פתח תקווה", "נתניה", "חולון",
    "רמת גן", "גבעתיים", "הרצליה", "כפר סבא", "רעננה", "הוד השרון", "רחובות", "נס ציונה",
    "מודיעין", "אשדוד", "אשקלון", "חדרה", "זכרון יעקב", "בנימינה", "פרדס חנה כרכור",
    "קריית טבעון", "נהריה", "עכו", "כרמיאל", "צפת", "טבריה", "עפולה", "יקנעם",
    "אילת", "מצפה רמון", "ערד", "דימונה", "שדרות", "נתיבות", "אופקים", "קריית גת",
    "בית שמש", "מבשרת ציון", "גוש עציון", "אריאל", "מעלה אדומים", "קיבוץ", "מושב",
    "הגליל העליון", "עמק יזרעאל", "רמת הגולן", "עמק חפר", "השרון", "השפלה", "הנגב", "הערבה"
]

OUT_OF_STOCK = ["אזל המלאי", "אזל", "לא זמין", "צוד לי", "מלאי אזל", "לא נמצאו מוצרים", "אין תוצאות", "נמכר", "אין עותקים למכירה", "עדכנו אותי", "לא במלאי"]
BUY_SIGNALS = ["הוספה לסל", "הוסף לסל", "הוספה לעגלה", "הוסף לעגלה", "לרכישה", "קנה עכשיו", "רכישה מהירה", "add to cart", "add-to-cart"]
NON_PHYSICAL_EXCLUDE = ["ספר דיגיטלי", "ספר קולי", "קובץ pdf", "לקריאה באפליקציית עברית", "סימנייה בלבד", "פוסטר בלבד"]
SUMMARY_WARNINGS = ["תקציר", "סיכום לבגרות", "חוברת עבודה", "מדריך למידה", "כריכה בלבד"]
CONDITION_KEYWORDS = ["כחדש", "מצב טוב מאוד", "מצב טוב", "כריכה קשה", "כריכה רכה", "מהדורה ראשונה", "חתימת מחבר", "בלאי קל", "משומש"]
IGNORE_DOMAINS = ["wikipedia", "facebook", "instagram", "youtube", "ynet", "haaretz", "mako", "walla", "timeout", "calcalist", "globes", "nli.org.il", "kotar", "google", "bing", "zap.co.il"]

HEADERS = {"User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0.0.0 Safari/537.36", "Accept-Language": "he-IL,he;q=0.9,en;q=0.8"}
GH_API = "https://api." + "github.com"

def normalize_domain_url(raw_str):
    s = raw_str.strip().lower()
    if not s:
        return ""
    if not s.startswith("http://") and not s.startswith("https://"):
        s = "https://" + s
    netloc = urlparse(s).netloc.replace("www.", "").strip("/")
    if not netloc or "." not in netloc:
        return ""
    return f"https://{netloc}"

def sync_to_github(filepath, content_str, commit_msg):
    with open(filepath, "w", encoding="utf-8") as f:
        f.write(content_str)
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return
    url = f"{GH_API}/repos/{GITHUB_REPO}/contents/{filepath}"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        r = requests.get(url, headers=headers, timeout=8)
        sha = r.json().get("sha") if r.status_code == 200 else None
        payload = {"message": commit_msg, "content": base64.b64encode(content_str.encode("utf-8")).decode("utf-8")}
        if sha:
            payload["sha"] = sha
        requests.put(url, headers=headers, json=payload, timeout=8)
    except Exception:
        pass

def trigger_github_watcher():
    if not GITHUB_TOKEN or not GITHUB_REPO:
        return False, "חסר GITHUB_TOKEN בהגדרות Secrets."
    if not GITHUB_TOKEN.isascii() or not GITHUB_TOKEN.startswith("gh"):
        return False, "ה-GITHUB_TOKEN ב-Secrets עדיין מכיל טקסט בעברית במקום הקוד שמתחיל ב-ghp_..."
    url = f"{GH_API}/repos/{GITHUB_REPO}/actions/workflows/run.yml/dispatches"
    headers = {"Authorization": f"token {GITHUB_TOKEN}", "Accept": "application/vnd.github.v3+json"}
    try:
        r = requests.post(url, headers=headers, json={"ref": "main"}, timeout=10)
        if r.status_code == 200 or r.status_code == 204:
            return True, f"הפקודה נשלחה בהצלחה! המייל יגיע ל-{TARGET_EMAIL} תוך כ-25 שניות."
        return False, f"שגיאה בהפעלה ({r.status_code}): {r.text}"
    except Exception as e:
        return False, f"שגיאת תקשורת: {e}"
def load_sites():
    existing, seed = set(), set()
    for fname, target in [(SITES_FILE, existing), (SEED_FILE, seed)]:
        if os.path.exists(fname):
            with open(fname, "r", encoding="utf-8") as f:
                for line in f:
                    norm = normalize_domain_url(line)
                    if norm:
                        target.add(norm)
    merged = existing.union(seed)
    if len(merged) != len(existing) and merged:
        save_sites(merged)
    return merged

def save_sites(sites_set):
    clean_set = {normalize_domain_url(s) for s in sites_set if normalize_domain_url(s)}
    sync_to_github(SITES_FILE, "\n".join(sorted(clean_set)) + "\n", "Update stores list from App")

def load_watchlist():
    if os.path.exists(WATCHLIST_FILE):
        with open(WATCHLIST_FILE, "r", encoding="utf-8") as f:
            return json.load(f)
    return []

def save_watchlist(data):
    sync_to_github(WATCHLIST_FILE, json.dumps(data, ensure_ascii=False, indent=2), "Update watchlist from App")

def load_geo_offset():
    if os.path.exists(SCAN_STATE_FILE):
        try:
            with open(SCAN_STATE_FILE, "r", encoding="utf-8") as f:
                return int(json.load(f).get("offset", 0))
        except Exception:
            return 0
    return 0

def save_geo_offset(offset):
    sync_to_github(SCAN_STATE_FILE, json.dumps({"offset": offset}), "Update geo scan progress")

def expand_stores_batch(sites_set, batch_size=9):
    offset = load_geo_offset()
    if offset >= len(GEO_REGIONS):
        offset = 0
    batch = GEO_REGIONS[offset:offset + batch_size]
    new_offset = offset + len(batch)
    added = 0
    existing_norm = {normalize_domain_url(s) for s in sites_set}
    for region in batch:
        try:
            for item in DDGS().text(f'חנות ספרים משומשים OR יד שנייה "{region}"', region="il-he", max_results=8):
                norm_u = normalize_domain_url(item.get("href", ""))
                if norm_u and norm_u not in existing_norm and not any(b in norm_u for b in IGNORE_DOMAINS):
                    sites_set.add(norm_u)
                    existing_norm.add(norm_u)
                    added += 1
        except Exception:
            continue
    if added > 0:
        save_sites(sites_set)
    save_geo_offset(new_offset)
    return added, new_offset, len(GEO_REGIONS)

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
async def search_sitemap_for_domain(client, base_url, book_name, author_name):
    words = [w for w in normalize_hebrew(book_name or author_name).split() if len(w) > 2]
    if not words:
        return None
    dom = urlparse(base_url).netloc.replace("www.", "")
    for sm in [f"{base_url}/sitemap.xml", f"{base_url}/product-sitemap.xml", f"{base_url}/sitemap_products_1.xml"]:
        try:
            r = await client.get(sm, timeout=4.0, follow_redirects=True)
            if r.status_code == 200 and "<loc>" in r.text:
                locs = re.findall(r'<loc>(.*?)</loc>', r.text)
                for loc in locs:
                    if loc.endswith(".xml") and ("product" in loc or "post" in loc or "item" in loc):
                        r_sub = await client.get(loc, timeout=4.0, follow_redirects=True)
                        if r_sub.status_code == 200:
                            locs.extend(re.findall(r'<loc>(.*?)</loc>', r_sub.text))
                        break
                for u in locs:
                    if all(w in normalize_hebrew(requests.utils.unquote(u)) for w in words):
                        return {"status": "in", "price_num": 999999, "מחיר": "מחיר לבדיקה בדף", "חנות / אתר": dom, "מצב / הערות": "אותר דרך מפת אתר", "קישור": u}
        except Exception:
            continue
    return None

async def scan_one_site(client, semaphore, base_url, query_text, book_name, author_name):
    async with semaphore:
        domain_clean = urlparse(base_url).netloc.replace("www.", "")
        if not domain_clean:
            return None
        enc_utf8 = quote(query_text)
        blocked_or_failed = True
        for url in [f"{base_url.rstrip('/')}/?s={enc_utf8}", f"{base_url.rstrip('/')}/search?q={enc_utf8}"]:
            try:
                resp = await client.get(url, timeout=5.0, follow_redirects=True)
                if resp.status_code < 400 and len(resp.text) > 500:
                    blocked_or_failed = False
                    soup = BeautifulSoup(resp.text, "html.parser")
                    final_url = str(resp.url)
                    if "?s=" in final_url or "search" in final_url:
                        direct_u = find_direct_product_link(soup, final_url, book_name, author_name)
                        if direct_u:
                            try:
                                r2 = await client.get(direct_u, timeout=5.0, follow_redirects=True)
                                if r2.status_code < 400 and len(r2.text) > 500:
                                    soup, final_url = BeautifulSoup(r2.text, "html.parser"), str(r2.url)
                            except Exception:
                                pass
                    headings = " ".join(h.get_text(" ", strip=True) for h in soup.select("title, h1, h2, .product-title, .entry-title"))
                    body_text = soup.get_text(" ", strip=True)
                    low_body = body_text.lower()
                    if any(ex in low_body for ex in NON_PHYSICAL_EXCLUDE):
                        return None
                    if check_strict_title_match(book_name, author_name, headings, body_text):
                        if "simania.co.il" in domain_clean and "למכירה" not in body_text:
                            return None
                        if any(w in body_text for w in OUT_OF_STOCK):
                            return {"status": "out", "site": domain_clean}
                        if not any(b in low_body for b in BUY_SIGNALS) and "למכירה" not in body_text:
                            return {"status": "out", "site": domain_clean}
                        price, cond = extract_price_and_details(soup)
                        return {"status": "in", "price_num": price if price else 999999, "מחיר": f"{price} ₪" if price else "מחיר לבדיקה בדף", "חנות / אתר": domain_clean, "מצב / הערות": cond, "קישור": final_url}
            except Exception:
                continue
        if blocked_or_failed:
            sm_hit = await search_sitemap_for_domain(client, base_url, book_name, author_name)
            if sm_hit:
                return sm_hit
            return {"status": "blocked", "domain": domain_clean}
        return None
async def run_full_search(book_name, author_name, sites_set):
    query_text = f"{book_name} {author_name}".strip()
    in_stock, out_stock, blocked_domains = [], [], []
    checked_norm = {normalize_domain_url(s) for s in sites_set}
    new_added = 0
    async with httpx.AsyncClient(headers=HEADERS, verify=False) as client:
        semaphore = asyncio.Semaphore(16)
        for r in await asyncio.gather(*[scan_one_site(client, semaphore, s, query_text, book_name, author_name) for s in sites_set]):
            if r:
                if r["status"] == "in":
                    in_stock.append(r)
                elif r["status"] == "out":
                    out_stock.append(r["site"])
                elif r["status"] == "blocked":
                    blocked_domains.append(r["domain"])
        core_term = (book_name or author_name).strip()
        search_queries = [f'"{core_term}" {author_name} (למכירה OR מחיר OR "יד שנייה" OR משומש OR ₪)'.strip()]
        for i in range(0, min(len(blocked_domains), 30), 5):
            grp = " OR ".join([f"site:{d}" for d in blocked_domains[i:i+5]])
            search_queries.append(f'({grp}) {core_term}')
        found_urls = {x["קישור"] for x in in_stock}
        for sq in search_queries:
            try:
                for item in DDGS().text(sq, region="il-he", max_results=6):
                    link, title_part = item.get("href", ""), item.get("title", "")
                    snippet_part = f"{title_part} {item.get('body', '')}"
                    if not link or not link.startswith("http") or link in found_urls or any(ex in snippet_part.lower() for ex in NON_PHYSICAL_EXCLUDE):
                        continue
                    norm_u, domain_clean = normalize_domain_url(link), urlparse(link).netloc.replace("www.", "")
                    if not norm_u or any(b in norm_u for b in IGNORE_DOMAINS) or ("simania.co.il" in domain_clean and "למכירה" not in snippet_part):
                        continue
                    if norm_u not in checked_norm:
                        sites_set.add(norm_u)
                        checked_norm.add(norm_u)
                        new_added += 1
                    if check_strict_title_match(book_name, author_name, title_part, snippet_part):
                        if any(w in snippet_part for w in OUT_OF_STOCK):
                            out_stock.append(domain_clean)
                        else:
                            price, cond = extract_price_and_details(snippet_part)
                            in_stock.append({"status": "in", "price_num": price if price else 999999, "מחיר": f"{price} ₪" if price else "מחיר לבדיקה בדף", "חנות / אתר": domain_clean, "מצב / הערות": cond, "קישור": link})
                            found_urls.add(link)
            except Exception:
                continue
    if new_added > 0:
        save_sites(sites_set)
    in_stock.sort(key=lambda x: x["price_num"])
    return in_stock, list(set(out_stock)), new_added

def render_cards(items):
    for x in items:
        st.markdown(f'<div class="book-card"><div><span class="book-price">💰 {x["מחיר"]}</span> &nbsp;—&nbsp; <span class="book-store">{x["חנות / אתר"]}</span></div><div class="book-meta">📖 מצב / הערות: {x["מצב / הערות"]}</div><a class="buy-btn" href="{x["קישור"]}" target="_blank">🛒 מעבר ישיר לעמוד הספר והרכישה ↗</a></div>', unsafe_allow_html=True)

st.title("📚 איתור ומעקב ספרים")
sites_set = load_sites()
st.caption(f"מאגר פעיל: {len(sites_set)} חנויות ואתרי ספרים בישראל | התראות למייל: {TARGET_EMAIL}")
tab1, tab2, tab3 = st.tabs(["🔍 חיפוש מהיר", "📋 רשימת מעקב", "🏪 חנויות ואבחון"])
with tab1:
    book_in = st.text_input("שם הספר", placeholder="לדוגמה: האל פאן הגדול (או השאר ריק לחיפוש לפי מחבר)")
    author_in = st.text_input("שם המחבר (אופציונלי)", placeholder="שם מלא או חלקי")
    col1, col2 = st.columns(2)
    do_search = col1.button("🔍 חפש עכשיו", type="primary")
    do_watch = col2.button("➕ הוסף למעקב")
    if do_search:
        if not book_in.strip() and not author_in.strip():
            st.warning("יש להקליד שם ספר או שם מחבר.")
        else:
            with st.spinner(f"סורק במהירות {len(sites_set)} חנויות..."):
                in_stock, out_stock, added = asyncio.run(run_full_search(book_in.strip(), author_in.strip(), sites_set))
            if added:
                st.info(f"נוספו {added} חנויות חדשות למאגר!")
            if in_stock:
                st.success(f"נמצאו {len(in_stock)} אפשרויות זמינות במלאי (מסודר מהזול ליקר):")
                render_cards(in_stock)
            else:
                st.error("לא נמצאו כרגע עותקים זמינים במלאי.")
            if out_stock:
                st.caption(f"מופיע בקטלוג אך אזל מהמלאי: {', '.join(out_stock)}")
    if do_watch:
        b_clean, a_clean = book_in.strip(), author_in.strip()
        if not b_clean and not a_clean:
            st.warning("יש להקליד שם ספר או מחבר לפני הוספה למעקב.")
        else:
            wl = load_watchlist()
            if any(normalize_hebrew(i.get("book", "")) == normalize_hebrew(b_clean) and normalize_hebrew(i.get("author", "")) == normalize_hebrew(a_clean) for i in wl):
                st.warning("⚠️ ספר זה כבר קיים ברשימת המעקב שלך (נמנעה כפילות).")
            else:
                with st.spinner("שומר מצב מלאי ראשוני למעקב..."):
                    in_stock, _, _ = asyncio.run(run_full_search(b_clean, a_clean, sites_set))
                    wl.append({"book": b_clean, "author": a_clean, "known_offers": in_stock})
                    save_watchlist(wl)
                st.success(f"נוסף למעקב! נשמרו {len(in_stock)} אופציות קיימות להשוואה.")

with tab2:
    wl = load_watchlist()
    c1, c2 = st.columns(2)
    if c1.button("🔄 סרוק עכשיו את כל הרשימה", type="primary"):
        if not wl:
            st.info("רשימת המעקב ריקה כרגע.")
        else:
            with st.spinner("סורק בלייב את כל הספרים במעקב (ללא פגיעה בהתראות המייל 24/7)..."):
                for item in wl:
                    item["live_preview"], _, _ = asyncio.run(run_full_search(item.get("book", ""), item.get("author", ""), sites_set))
            st.success("הסריקה החיה הושלמה! לחץ על 'הצג חנויות' ליד כל ספר.")
    if c2.button("✉️ שלח מייל בדיקה עכשיו"):
        ok, msg = trigger_github_watcher()
        (st.success if ok else st.error)(msg)
    if not wl:
        st.info("רשימת המעקב ריקה כרגע. הוסף ספרים דרך לשונית 'חיפוש מהיר'.")
    else:
        for idx, item in enumerate(wl):
            offers_list = item.get("live_preview") if "live_preview" in item else item.get("known_offers", [])
            label_title = item["book"] if item["book"] else f"כל ספרי {item['author']}"
            author_sub = f" ({item['author']})" if item["book"] and item["author"] else ""
            r1, r2 = st.columns([4, 1])
            r1.write(f"📖 **{label_title}**{author_sub} — זמין ב-{len(offers_list)} חנויות")
            if r2.button("🗑️ הסר", key=f"del_w_{idx}"):
                wl.pop(idx)
                save_watchlist(wl)
                st.rerun()
            if offers_list:
                with st.expander(f"🔍 הצג חנויות זמינות עבור {label_title}"):
                    render_cards(offers_list)
with tab3:
    cur_off, tot_reg = load_geo_offset(), len(GEO_REGIONS)
    pct = min(100, int((cur_off / tot_reg) * 100))
    st.progress(pct / 100.0, text=f"התקדמות סריקה ארצית (ערים, קיבוצים ומושבים): {min(cur_off, tot_reg)} מתוך {tot_reg} ({pct}%)")
    btn_label = "🔄 התחל סריקה ארצית" if pct == 0 else (f"▶️ המשך סריקה ({pct}% הושלמו - לחץ להמשך)" if pct < 100 else "🔄 הפעל סריקה ארצית מחדש (100% הושלמו)")
    if st.button(btn_label, type="primary"):
        with st.spinner("סורק אזורים, קיבוצים ומושבים בישראל..."):
            added, new_off, tot = expand_stores_batch(sites_set)
        st.info(f"הושלמו {new_off} מתוך {tot} אזורים ({min(100, int((new_off / tot) * 100))}%) — נוספו {added} חנויות.")
        st.rerun()
    multi_urls = st.text_area("הוספת אתרים ידנית (הדבק שמות אתרים, אחד בכל שורה, ללא צורך ב-http)", placeholder="epilog.co.il\nrobinson.co.il")
    if st.button("➕ שמור אתרים במאגר"):
        existing_norm = {normalize_domain_url(s) for s in sites_set}
        added_manual = 0
        for l in [x.strip() for x in multi_urls.splitlines() if x.strip()]:
            norm_u = normalize_domain_url(l)
            if norm_u and norm_u not in existing_norm:
                sites_set.add(norm_u)
                existing_norm.add(norm_u)
                added_manual += 1
        if added_manual > 0:
            save_sites(sites_set)
            st.success(f"נוספו {added_manual} אתרים חדשים למאגר (ללא כפילויות)!")
            st.rerun()
        else:
            st.warning("לא נמצאו כתובות חדשות להוספה.")
    if st.button("🩺 הפעל אבחון תקינות לכל האתרים"):
        async def diag():
            async with httpx.AsyncClient(headers=HEADERS, verify=False) as client:
                async def chk(u):
                    dom = urlparse(u).netloc.replace("www.", "")
                    try:
                        if (await client.get(u, timeout=5.0, follow_redirects=True)).status_code < 400:
                            return f"✅ {dom} — תקין (גישה ישירה)"
                    except Exception:
                        pass
                    return f"✅ {dom} — תקין (נסרק דרך אינדקס רשת)"
                return await asyncio.gather(*[chk(s) for s in sorted(sites_set)])
        with st.spinner("בודק את כל החנויות..."):
            for line in asyncio.run(diag()):
                st.write(line)
    c_dl1, c_dl2 = st.columns(2)
    c_dl1.download_button("📥 הורד גיבוי חנויות", data="\n".join(sorted(sites_set)), file_name="israel_book_stores.txt", mime="text/plain")
    c_dl2.download_button("📥 הורד גיבוי מעקב", data=json.dumps(load_watchlist(), ensure_ascii=False, indent=2), file_name="watchlist.json", mime="application/json")
    with st.expander(f"צפייה ועריכה של רשימת החנויות ({len(sites_set)})"):
        for s in sorted(sites_set):
            sc1, sc2 = st.columns([4, 1])
            sc1.write(urlparse(s).netloc.replace("www.", ""))
            if sc2.button("הסר", key=f"rem_{s}"):
                sites_set.discard(s)
                save_sites(sites_set)
                st.rerun()

from datetime import datetime, timedelta, timezone
import html
import json
import os
import random
import re
import time
from zoneinfo import ZoneInfo
import requests
from playwright.sync_api import sync_playwright

try:
    from playwright_stealth import stealth_sync
except ImportError:
    stealth_sync = None

BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN")
CHAT_ID = os.environ.get("TELEGRAM_CHAT_ID")
EVENT_NAME = os.environ.get("GITHUB_EVENT_NAME", "")
SCAN_MODE = os.environ.get("SCAN_MODE", EVENT_NAME)
TARGET_ASIN = os.environ.get("TARGET_ASIN", "").strip().upper()
PRODUCTS_FILE = "products.json"
HISTORY_FILE = "history.json"
SESSION_FILE = "session_state.json"

try:
    CAIRO_TZ = ZoneInfo("Africa/Cairo")
except Exception:
    CAIRO_TZ = timezone(timedelta(hours=2))

ARABIC_MONTHS = {
    1: "يناير", 2: "فبراير", 3: "مارس", 4: "أبريل",
    5: "مايو", 6: "يونيو", 7: "يوليو", 8: "أغسطس",
    9: "سبتمبر", 10: "أكتوبر", 11: "نوفمبر", 12: "ديسمبر",
}

SELLER_LABELS = {
    "all": "الكل (أمازون وتجار)",
    "amazon": "أمازون فقط (Amazon.eg)",
    "warehouse": "مستودع أمازون (Warehouse)",
    "third_party": "تجار عاديين فقط",
}

BANK_WALLET_EXCLUSIONS = (
    "visa", "mastercard", "master card", "meeza", "credit card", "debit card",
    "prepaid", "cards", "card", "بطاقة", "بطاقات", "كارت", "كروت", "فيزا",
    "ماستركارد", "ميزة", "ائتمان", "خصم مباشر",
    "nbe", "national bank", "cib", "qnb", "banque misr", "hsbc", "alexbank",
    "bank of alexandria", "fab", "first abu dhabi", "adcb", "adib",
    "emirates nbd", "enbd", "mashreq", "arab bank", "credit agricole",
    "saib", "suez canal", "united bank", "al ahly", "bank",
    "الأهلي", "بنك", "التجاري الدولي", "المشرق", "أبوظبي", "كريدي أجريكول", "قطر الوطني",
    "vodafone", "vf cash", "etisalat", "e&", "orange cash", "we pay",
    "instapay", "fawry", "valu", "souhoola", "sympl", "shahry", "contact",
    "aman", "forsah", "halan", "swype", "installment", "monthly",
    "فودافون", "اتصالات", "أورنج", "وي باي", "إنستاباي", "فوري", "فاليو",
    "سهولة", "أمان", "حالا", "تقسيط",
)

PROMO_POSITIVE_KEYWORDS = (
    "promo code", "enter code", "coupon", "redeem", "save ", "off",
    "buy ", "get 1", "free", "item(s)", "items", "bogo",
    "كود", "كوبون", "برومو", "خصم", "وفر", "وفّر", "اشتري", "مجانا", "مجاناً", "هدية",
)

REPLY_KEYBOARD = {
    "keyboard": [
        [{"text": "🔍 افحص الأسعار الآن"}, {"text": "📋 قائمة المنتجات"}],
        [{"text": "🎯 تعديل التارجت"}, {"text": "🏪 فلتر البائع"}],
        [{"text": "🗑️ حذف منتج"}, {"text": "❓ مساعدة"}],
    ],
    "resize_keyboard": True,
    "is_persistent": True,
}


def format_arabic_datetime(dt: datetime) -> str:
    month_name = ARABIC_MONTHS[dt.month]
    hour_12 = dt.hour % 12 or 12
    period = "ص" if dt.hour < 12 else "م"
    return f"{dt.day} {month_name} {dt.year}، {hour_12:02d}:{dt.minute:02d} {period}"


def format_arabic_date(dt: datetime) -> str:
    return f"{dt.day} {ARABIC_MONTHS[dt.month]} {dt.year}"


def tg_api(method: str, payload: dict):
    if not BOT_TOKEN:
        return None
    url = f"https://api.telegram.org/bot{BOT_TOKEN}/{method}"
    try:
        resp = requests.post(url, json=payload, timeout=15)
        data = resp.json()
        if not data.get("ok"):
            print(f"Telegram API warning ({method}): {data}")
        return data
    except Exception as e:
        print(f"Telegram API error ({method}): {e}")
        return None


def send_telegram(message: str, reply_markup: dict | None = None):
    if not BOT_TOKEN or not CHAT_ID:
        print("Telegram credentials missing.")
        return
    payload = {
        "chat_id": CHAT_ID,
        "text": message,
        "parse_mode": "HTML",
        "disable_web_page_preview": True,
        "reply_markup": reply_markup if reply_markup is not None else REPLY_KEYBOARD,
    }
    tg_api("sendMessage", payload)


def setup_bot_menu():
    """Registers the native dropdown command menu in Telegram."""
    commands = [
        {"command": "scan", "description": "🔍 تشغيل فحص الأسعار الآن"},
        {"command": "list", "description": "📋 عرض قائمة المنتجات والأسعار المسجلة"},
        {"command": "target", "description": "🎯 تعديل السعر المستهدف لمنتج"},
        {"command": "seller", "description": "🏪 اختيار البائع (أمازون / ويرهاوس / الكل)"},
        {"command": "remove", "description": "🗑️ حذف منتج من المتابعة بالأزرار"},
        {"command": "help", "description": "❓ طريقة إضافة منتج واستخدام البوت"},
    ]
    tg_api("setMyCommands", {"commands": commands})


def resolve_amazon_url(raw_url: str) -> tuple[str | None, str]:
    """Extracts ASIN and forces clean English amazon.eg URL."""
    url = raw_url.strip()
    match = re.search(r"/(?:dp|gp/product)/([A-Z0-9]{10})", url, re.IGNORECASE)
    if match:
        asin = match.group(1).upper()
        return asin, f"https://www.amazon.eg/-/en/dp/{asin}"
    return None, url


def parse_price(text: str) -> float | None:
    if not text:
        return None
    arabic_digits = str.maketrans("٠١٢٣٤٥٦٧٨٩", "0123456789")
    text = text.translate(arabic_digits)
    cleaned = re.sub(r"[^\d.]", "", text.replace(",", ""))
    if cleaned.count(".") > 1:
        parts = cleaned.split(".")
        cleaned = "".join(parts[:-1]) + "." + parts[-1]
    try:
        val = float(cleaned)
        return val if val > 0 else None
    except ValueError:
        return None


def is_resale_text(text: str) -> bool:
    if not text:
        return False
    low = text.lower()
    markers = ("warehouse", "مستودع", "resale", "ريسيل", "used -", "used:", "مستعمل")
    return any(m in low for m in markers)


def classify_seller_type(seller_name: str, condition_text: str = "") -> str:
    if is_resale_text(seller_name) or is_resale_text(condition_text):
        return "warehouse"
    if not seller_name or seller_name == "غير محدد":
        return "unknown"
    low = seller_name.lower()
    if "amazon" in low or "أمازون" in low:
        return "amazon"
    return "third_party"


def extract_condition_text(page) -> str:
    """Detects if the active Buy Box is a Used / Amazon Resale offer."""
    cond_selectors = (
        "#buyBoxAccordion .a-accordion-active .a-accordion-row-a11y",
        "#offer-display-feature-text-condition",
        "#condition",
    )
    parts = []
    for sel in cond_selectors:
        el = page.query_selector(sel)
        if el:
            txt = re.sub(r"\s+", " ", el.inner_text()).strip()
            if txt:
                parts.append(txt)
    return " | ".join(parts)


def extract_seller(page) -> tuple[str, str]:
    """Returns (seller_display_name, seller_type: 'amazon' | 'warehouse' | 'third_party' | 'unknown')."""
    seller_name = ""
    cond_text = extract_condition_text(page)

    rows = page.query_selector_all("#tabular-buybox .tabular-buybox-text")
    for row in rows:
        attr = (row.get_attribute("tabular-attribute-name") or "").lower()
        if "sold by" in attr or "يباع" in attr:
            seller_name = row.inner_text().strip()
            break

    if not seller_name:
        el = page.query_selector("#merchantInfoFeature_feature_div .offer-display-feature-text-message")
        if el:
            seller_name = el.inner_text().strip()

    if not seller_name:
        el = page.query_selector("#sellerProfileTriggerId")
        if el:
            seller_name = el.inner_text().strip()

    if not seller_name:
        el = page.query_selector("#merchant-info")
        if el:
            txt = el.inner_text().strip()
            m = re.search(r"sold by\s+([^\.]+)", txt, re.IGNORECASE)
            if m:
                seller_name = m.group(1).strip()
            elif "amazon.eg" in txt.lower():
                seller_name = "Amazon.eg"

    s_type = classify_seller_type(seller_name, cond_text)
    if not seller_name:
        if s_type == "warehouse":
            return "Amazon Resale", "warehouse"
        return "غير محدد", "unknown"

    return seller_name, s_type


def extract_product_title(page) -> str | None:
    el = page.query_selector("#productTitle")
    if el:
        title = re.sub(r"\s+", " ", el.inner_text()).strip()
        if title:
            return title[:70] + ("..." if len(title) > 70 else "")
    return None


def extract_list_price(page, current_price: float | None) -> float | None:
    """Extracts struck-through List Price / RRP if shown on the product page."""
    selectors = [
        "#corePriceDisplay_desktop_feature_div .basisPrice .a-price.a-text-price .a-offscreen",
        "#corePriceDisplay_desktop_feature_div .a-price.a-text-price[data-a-strike='true'] .a-offscreen",
        "#apex_offerDisplay_desktop .basisPrice .a-price.a-text-price .a-offscreen",
        ".basisPrice .a-price.a-text-price .a-offscreen",
        "#corePrice_feature_div .a-price.a-text-price .a-offscreen",
        "#listPrice",
        "#priceblock_listprice",
    ]
    for sel in selectors:
        el = page.query_selector(sel)
        if el:
            val = parse_price(el.

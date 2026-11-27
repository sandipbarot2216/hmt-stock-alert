#!/usr/bin/env python3
"""
HMT Watches restock alert -> Telegram
=====================================

Watches https://www.hmtwatches.in for any watch that becomes available to buy
and sends a Telegram message with the name, price and link.

How it decides something is in stock
------------------------------------
1. Listing page (/watches): the site's listing hides out-of-stock items by
   default ("Include out of Stock" is unticked), and fills the list with
   JavaScript, so we open it in a headless Chrome and collect every product
   shown. Normally that list is empty; when it isn't, those are candidates.
2. Homepage: product links on the homepage are collected (hourly by default)
   as a back-up source of candidates, e.g. "Coming Soon" launches.
3. Every candidate's own product page is then checked. While an item is
   unavailable, HMT shows a "Notify Me" button (id="notifyMe"). No Notify Me
   button on a real product page = available to buy -> alert.

Modes
-----
  python hmt_stock_alert.py                     one check (what the schedule runs)
  python hmt_stock_alert.py --mode test-telegram   send a test message
  python hmt_stock_alert.py --mode diagnose        self-test; sends a report to Telegram
  python hmt_stock_alert.py --loop 120             keep checking every 120 s (own PC)

Settings come from environment variables (see README.md).
"""
from __future__ import annotations

import argparse
import html as html_lib
import json
import os
import random
import re
import sys
import time
import traceback
from datetime import datetime, timedelta, timezone
from pathlib import Path

import requests
from bs4 import BeautifulSoup

# --------------------------------------------------------------------------
# Settings
# --------------------------------------------------------------------------
BASE = os.environ.get("HMT_BASE_URL", "https://www.hmtwatches.in").rstrip("/")
LISTING_URLS = [BASE + "/watches"]
HOME_URL = BASE + "/"
# A known product page, used only by --mode diagnose to prove the parser works.
DIAG_PRODUCT_URL = BASE + "/product-1246-hmt-pilot-automatic-ls-black"

TELEGRAM_BOT_TOKEN = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
TELEGRAM_CHAT_IDS = [c.strip() for c in os.environ.get("TELEGRAM_CHAT_ID", "").split(",") if c.strip()]

STATE_FILE = Path(os.environ.get("STATE_FILE", "state.json"))
DEBUG_DIR = Path(os.environ.get("DEBUG_DIR", "debug"))

MAX_CHECKS_PER_RUN = int(os.environ.get("MAX_CHECKS_PER_RUN", "40"))  # product pages per run
HOMEPAGE_SCAN_EVERY_MIN = int(os.environ.get("HOMEPAGE_SCAN_EVERY_MIN", "60"))
REMIND_EVERY_MIN = int(os.environ.get("REMIND_EVERY_MIN", "30"))  # nudge again while still in stock
MAX_REMINDERS = int(os.environ.get("MAX_REMINDERS", "2"))
FAIL_ALERT_AFTER = int(os.environ.get("FAIL_ALERT_AFTER", "6"))  # consecutive failed runs
FAIL_ALERT_REPEAT_HOURS = int(os.environ.get("FAIL_ALERT_REPEAT_HOURS", "12"))
REQUEST_DELAY = (0.8, 1.6)  # polite pause between page requests (seconds)
USE_BROWSER = os.environ.get("USE_BROWSER", "1") != "0"

UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
PRODUCT_PATH_RE = re.compile(r"/product-(\d+)-[A-Za-z0-9][A-Za-z0-9\-]*", re.I)
IST = timezone(timedelta(hours=5, minutes=30))

IN_STOCK, MAYBE, OUT, UNKNOWN = "in_stock", "maybe_in_stock", "out_of_stock", "unknown"
AVAILABLE = (IN_STOCK, MAYBE)


def log(msg: str) -> None:
    print(f"[{datetime.now(IST):%Y-%m-%d %H:%M:%S} IST] {msg}", flush=True)


def now_ts() -> float:
    return time.time()


# --------------------------------------------------------------------------
# HTTP
# --------------------------------------------------------------------------
_session: requests.Session | None = None
_insecure_ok = False  # set if the site's certificate chain is broken


def session() -> requests.Session:
    global _session
    if _session is None:
        s = requests.Session()
        s.headers.update({
            "User-Agent": UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-IN,en;q=0.9",
        })
        _session = s
    return _session


def fetch(url: str, timeout: int = 30) -> str:
    """GET a page with a couple of retries. Returns HTML text."""
    global _insecure_ok
    last_err: Exception | None = None
    for attempt in range(3):
        try:
            r = session().get(url, timeout=timeout, verify=not _insecure_ok)
            if r.status_code >= 500 or r.status_code == 429:
                raise requests.HTTPError(f"HTTP {r.status_code}")
            if r.status_code >= 400:  # e.g. 404: retrying won't help
                raise RuntimeError(f"could not fetch {url}: HTTP {r.status_code}")
            return r.text
        except RuntimeError:
            raise
        except requests.exceptions.SSLError as e:
            # Some small sites ship an incomplete certificate chain. This is a
            # read-only check of a public page, so fall back to not verifying.
            last_err = e
            if not _insecure_ok:
                log("SSL verification failed for hmtwatches.in; retrying without verification")
                import urllib3
                urllib3.disable_warnings()
                _insecure_ok = True
                continue
        except Exception as e:  # noqa: BLE001
            last_err = e
        time.sleep(2 + attempt * 3)
    raise RuntimeError(f"could not fetch {url}: {last_err}")


def polite_pause() -> None:
    time.sleep(random.uniform(*REQUEST_DELAY))


# --------------------------------------------------------------------------
# Parsing
# --------------------------------------------------------------------------
def product_id(url: str) -> str | None:
    m = PRODUCT_PATH_RE.search(url)
    return m.group(1) if m else None


def canonical_url(url: str) -> str:
    m = PRODUCT_PATH_RE.search(url)
    return BASE + m.group(0) if m else url


QUICKVIEW_CSS = '[id*="quick" i], [class*="quick-view" i], [class*="quickview" i]'


def extract_product_links(html: str) -> dict[str, str]:
    """All product links in a page -> {id: url} (ignoring the Quick View template)."""
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.select(QUICKVIEW_CSS):
        el.decompose()
    out: dict[str, str] = {}
    for a in soup.find_all("a", href=True):
        m = PRODUCT_PATH_RE.search(a["href"])
        if m:
            out.setdefault(m.group(1), BASE + m.group(0))
    return out


def _oos_text_belongs_to_this_product(soup: BeautifulSoup, pid: str | None) -> bool:
    """True if an 'out of stock' / 'sold out' label on the page is not inside
    a card for some other product (related products, recently viewed...)."""
    for node in soup.find_all(string=re.compile(r"out\s+of\s+stock|sold\s+out", re.I)):
        el, other_card = node.parent, False
        for _ in range(4):
            if el is None:
                break
            for a in el.find_all("a", href=True) if hasattr(el, "find_all") else []:
                other = product_id(a["href"])
                if other and other != pid:
                    other_card = True
                    break
            if other_card:
                break
            el = el.parent
        if not other_card:
            return True
    return False


def _clean(text: str | None) -> str:
    return re.sub(r"\s+", " ", text or "").strip()


def parse_product(html: str, url: str) -> dict:
    """Read a product page and decide its stock status."""
    soup = BeautifulSoup(html, "html.parser")

    # Ignore the site-wide "Product Quick View" template, which contains a
    # placeholder product with its own Add To Cart button.
    for el in soup.select(QUICKVIEW_CSS):
        el.decompose()

    name = ""
    for sel in ['[class*="product-title"]', '[class*="product_title"]', '[class*="product-name"]']:
        el = soup.select_one(sel)
        if el and _clean(el.get_text()):
            name = _clean(el.get_text())
            break
    if not name:
        for h in soup.find_all(["h1", "h2", "h3"]):
            t = _clean(h.get_text())
            if t.upper().startswith("HMT") and len(t) < 120:
                name = t
                break
    if not name and soup.title:
        name = _clean(soup.title.get_text())

    price = ""
    el = soup.select_one('[class*="discountPrice"], [class*="discount-price"]')
    if el:
        price = _clean(el.get_text())
    if not price:
        m = re.search(r"(?:MRP|RS\.?|₹)\s*([\d,]{3,})", soup.get_text(" "), re.I)
        if m:
            price = "₹" + m.group(1)
    digits = re.sub(r"[^\d]", "", price)
    if digits:
        price = f"₹{int(digits):,}"

    notify_btn = soup.find(id=re.compile(r"^notify[-_]?me$", re.I))
    if notify_btn is None:
        for b in soup.find_all(["button", "a", "input"]):
            label = _clean(b.get_text()) or _clean(b.get("value"))
            if label.lower() == "notify me":
                notify_btn = b
                break

    page_text = soup.get_text(" ").lower()
    says_oos = _oos_text_belongs_to_this_product(soup, product_id(url))
    looks_like_product = bool(product_id(url)) and bool(name) and (
        "qty" in page_text or "dial color" in page_text or "add to cart" in page_text
        or "buy now" in page_text or bool(price)
    )

    if not looks_like_product:
        status, reason = UNKNOWN, "page did not look like a product page"
    elif notify_btn is not None:
        status, reason = OUT, "Notify Me button present"
    elif says_oos:
        # No Notify Me button, but the words appear somewhere (could just be
        # a related-products card). Alert anyway; better a false alarm than a miss.
        status, reason = MAYBE, "no Notify Me button, but 'out of stock' text on page"
    else:
        status, reason = IN_STOCK, "no Notify Me button"

    return {
        "id": product_id(url),
        "url": canonical_url(url),
        "name": name or "HMT watch",
        "price": price,
        "status": status,
        "reason": reason,
    }


# --------------------------------------------------------------------------
# Listing page in a headless browser
# --------------------------------------------------------------------------
def _launch(p):
    errors = []
    for kwargs in ({"channel": "chrome"}, {}):
        try:
            return p.chromium.launch(headless=True, **kwargs)
        except Exception as e:  # noqa: BLE001
            errors.append(str(e).splitlines()[0])
    raise RuntimeError("could not start a browser: " + " | ".join(errors))


def _collect_links(page) -> dict[str, dict]:
    items = page.eval_on_selector_all(
        "a[href*='/product-']",
        """els => els
            .filter(e => !e.closest('[id*="quick" i], [class*="quick-view" i], [class*="quickview" i]'))
            .map(e => ({href: e.href, text: (e.innerText || '').trim().slice(0, 200)}))""",
    )
    out: dict[str, dict] = {}
    for it in items:
        pid = product_id(it["href"])
        if pid:
            entry = out.setdefault(pid, {"url": canonical_url(it["href"]), "text": ""})
            if len(it["text"]) > len(entry["text"]):
                entry["text"] = it["text"]
    return out


def _settle(page, url: str) -> None:
    try:
        page.goto(url, wait_until="networkidle", timeout=45000)
    except Exception:  # noqa: BLE001  (sites with long-polling never go idle)
        page.goto(url, wait_until="load", timeout=45000)
        page.wait_for_timeout(4000)
    # scroll to trigger lazy loading
    for _ in range(6):
        page.mouse.wheel(0, 4000)
        page.wait_for_timeout(700)
    try:
        page.wait_for_load_state("networkidle", timeout=8000)
    except Exception:  # noqa: BLE001
        pass


def scan_listing(diagnose: bool = False) -> tuple[dict[str, dict], dict]:
    """Return ({id: {url, text}} shown on the default listing, diagnostics)."""
    from playwright.sync_api import sync_playwright

    diag: dict = {"xhr": [], "default_count": None, "with_oos_count": None}
    found: dict[str, dict] = {}
    with sync_playwright() as p:
        browser = _launch(p)
        ctx = browser.new_context(user_agent=UA, locale="en-IN", viewport={"width": 1366, "height": 900})
        page = ctx.new_page()

        def on_response(r):
            if r.request.resource_type in ("xhr", "fetch"):
                diag["xhr"].append(f"{r.request.method} {r.status} {r.url}"[:300])

        page.on("response", on_response)
        for url in LISTING_URLS:
            _settle(page, url)
            links = _collect_links(page)
            found.update(links)
            diag["default_count"] = (diag["default_count"] or 0) + len(links)
            if diagnose:
                DEBUG_DIR.mkdir(exist_ok=True)
                (DEBUG_DIR / "listing_default.html").write_text(page.content(), encoding="utf-8")
                page.screenshot(path=str(DEBUG_DIR / "listing_default.png"), full_page=True)
                # Tick "Include out of Stock" to prove the listing really loads products.
                try:
                    box = page.get_by_label(re.compile("include out of stock", re.I))
                    if box.count() == 0:
                        box = page.get_by_text(re.compile("include out of stock", re.I))
                    box.first.click(timeout=8000)
                    page.wait_for_timeout(2500)
                    try:
                        page.wait_for_load_state("networkidle", timeout=10000)
                    except Exception:  # noqa: BLE001
                        pass
                    for _ in range(6):
                        page.mouse.wheel(0, 4000)
                        page.wait_for_timeout(700)
                    diag["with_oos_count"] = len(_collect_links(page))
                    (DEBUG_DIR / "listing_with_oos.html").write_text(page.content(), encoding="utf-8")
                    page.screenshot(path=str(DEBUG_DIR / "listing_with_oos.png"), full_page=True)
                except Exception as e:  # noqa: BLE001
                    diag["with_oos_error"] = str(e).splitlines()[0]
        browser.close()
    return found, diag


# --------------------------------------------------------------------------
# Telegram
# --------------------------------------------------------------------------
def telegram(text: str, silent: bool = False) -> bool:
    if not TELEGRAM_BOT_TOKEN or not TELEGRAM_CHAT_IDS:
        log("Telegram not configured (TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID). Message was:\n" + text)
        return False
    ok = True
    for chat in TELEGRAM_CHAT_IDS:
        try:
            r = requests.post(
                f"https://api.telegram.org/bot{TELEGRAM_BOT_TOKEN}/sendMessage",
                json={
                    "chat_id": chat,
                    "text": text[:4000],
                    "parse_mode": "HTML",
                    "disable_web_page_preview": False,
                    "disable_notification": silent,
                },
                timeout=20,
            )
            if not r.ok:
                ok = False
                log(f"Telegram error for chat {chat}: {r.status_code} {r.text[:300]}")
        except Exception as e:  # noqa: BLE001
            ok = False
            log(f"Telegram error for chat {chat}: {e}")
    return ok


def esc(s: str) -> str:
    return html_lib.escape(s or "", quote=False)


def alert_text(p: dict, reminder: int = 0) -> str:
    head = "⌚🟢 <b>HMT restock!</b>" if not reminder else f"⏰ <b>Still available</b> (reminder {reminder})"
    lines = [head, "", f"<b>{esc(p['name'])}</b>"]
    if p.get("price"):
        lines.append(f"Price: {esc(p['price'])}")
    if p["status"] == MAYBE:
        lines.append("<i>Looks available (no Notify Me button) — please double-check.</i>")
    lines += ["", f'👉 <a href="{esc(p["url"])}">Open product page</a>',
              f"<i>{datetime.now(IST):%d %b, %I:%M %p} IST</i>"]
    return "\n".join(lines)


# --------------------------------------------------------------------------
# State
# --------------------------------------------------------------------------
def load_state() -> dict:
    if STATE_FILE.exists():
        try:
            return json.loads(STATE_FILE.read_text(encoding="utf-8"))
        except Exception:  # noqa: BLE001
            log("state.json unreadable; starting fresh")
    return {}


def save_state(state: dict) -> None:
    STATE_FILE.write_text(json.dumps(state, indent=1, ensure_ascii=False), encoding="utf-8")


# --------------------------------------------------------------------------
# One check
# --------------------------------------------------------------------------
def run_check(state: dict) -> dict:
    products: dict = state.setdefault("products", {})
    errors: list[str] = []
    listing_ids: set[str] = set()
    t = now_ts()

    # 1) listing page (hides out-of-stock items by default)
    if USE_BROWSER:
        try:
            found, diag = scan_listing()
            listing_ids = set(found)
            log(f"listing: {len(found)} product(s) shown")
            for pid, it in found.items():
                rec = products.setdefault(pid, {"url": it["url"], "name": it["text"].split("\n")[0][:100]})
                rec["in_listing_at"] = t
        except Exception as e:  # noqa: BLE001
            errors.append(f"listing scan failed: {e}")
            log(errors[-1])

    # 2) homepage links (back-up source), not every run
    if t - state.get("last_homepage_scan", 0) >= HOMEPAGE_SCAN_EVERY_MIN * 60:
        try:
            links = extract_product_links(fetch(HOME_URL))
            log(f"homepage: {len(links)} product link(s)")
            for pid, url in links.items():
                products.setdefault(pid, {"url": url})
            state["last_homepage_scan"] = t
            state["homepage_ids"] = sorted(links)
        except Exception as e:  # noqa: BLE001
            errors.append(f"homepage fetch failed: {e}")
            log(errors[-1])

    # 3) pick which product pages to open this run
    def last(pid):
        return products[pid].get("last_checked", 0)

    available_before = [pid for pid, r in products.items() if r.get("status") in AVAILABLE]
    in_listing = sorted(listing_ids, key=last)
    homepage = sorted(set(state.get("homepage_ids", [])) - listing_ids, key=last)
    homepage_due = [pid for pid in homepage if t - last(pid) >= HOMEPAGE_SCAN_EVERY_MIN * 60]

    queue: list[str] = []
    for pid in available_before + in_listing + homepage_due:
        if pid not in queue:
            queue.append(pid)
    queue = queue[:MAX_CHECKS_PER_RUN]

    # 4) check them
    checked_ok = 0
    newly_available: list[dict] = []
    for i, pid in enumerate(queue):
        rec = products[pid]
        if i:
            polite_pause()
        try:
            info = parse_product(fetch(rec["url"]), rec["url"])
        except Exception as e:  # noqa: BLE001
            errors.append(f"product {pid}: {e}")
            log(errors[-1])
            continue
        checked_ok += 1
        prev = rec.get("status")
        rec.update(name=info["name"], price=info["price"], url=info["url"],
                   status=info["status"], reason=info["reason"], last_checked=t)
        log(f"  {pid} {info['status']:<15} {info['name']} {info['price']}  ({info['reason']})")

        if info["status"] in AVAILABLE:
            if prev not in AVAILABLE:
                rec["available_since"] = t
                rec["reminders"] = 0
                rec["last_alert"] = t
                newly_available.append(info)
            elif (rec.get("reminders", 0) < MAX_REMINDERS
                  and t - rec.get("last_alert", 0) >= REMIND_EVERY_MIN * 60):
                rec["reminders"] = rec.get("reminders", 0) + 1
                rec["last_alert"] = t
                telegram(alert_text(info, reminder=rec["reminders"]))
        elif prev in AVAILABLE and info["status"] == OUT:
            log(f"  {pid} sold out again")

    for info in newly_available:
        telegram(alert_text(info))

    # 5) health tracking: tell the user if the bot itself keeps failing
    # The listing scan is the main detector, so the run counts as failed if it
    # broke (or, without a browser, if nothing at all could be read).
    if USE_BROWSER:
        run_failed = any(e.startswith("listing") for e in errors)
    else:
        run_failed = bool(errors) and checked_ok == 0
    if run_failed:
        state["consecutive_failures"] = state.get("consecutive_failures", 0) + 1
        n = state["consecutive_failures"]
        if n >= FAIL_ALERT_AFTER and t - state.get("last_failure_alert", 0) >= FAIL_ALERT_REPEAT_HOURS * 3600:
            telegram("⚠️ <b>HMT alert bot can't read the site</b>\n"
                     f"Failed {n} checks in a row. Latest error:\n<code>{esc(errors[-1][:500])}</code>\n"
                     "It keeps trying. If this lasts a day, run the workflow with mode = diagnose.",
                     silent=True)
            state["last_failure_alert"] = t
    else:
        if state.get("last_failure_alert") and state.get("consecutive_failures", 0) >= FAIL_ALERT_AFTER:
            telegram("✅ HMT alert bot is reading the site again.", silent=True)
        state["consecutive_failures"] = 0
        state.pop("last_failure_alert", None)

    state["last_run"] = t
    state["last_run_ist"] = datetime.now(IST).strftime("%Y-%m-%d %H:%M IST")
    log(f"done: {checked_ok} page(s) checked, {len(newly_available)} new restock(s), {len(errors)} error(s)")
    return state


# --------------------------------------------------------------------------
# Diagnose
# --------------------------------------------------------------------------
def run_diagnose() -> None:
    DEBUG_DIR.mkdir(exist_ok=True)
    lines = ["🩺 <b>HMT alert bot — self-test</b>", ""]

    try:
        html = fetch(DIAG_PRODUCT_URL)
        (DEBUG_DIR / "product_sample.html").write_text(html, encoding="utf-8")
        info = parse_product(html, DIAG_PRODUCT_URL)
        lines.append(f"Product page read: ✅ {esc(info['name'])} {esc(info['price'])}")
        lines.append(f"  status = <b>{info['status']}</b> ({esc(info['reason'])})")
    except Exception as e:  # noqa: BLE001
        lines.append(f"Product page read: ❌ {esc(str(e)[:300])}")

    try:
        links = extract_product_links(fetch(HOME_URL))
        lines.append(f"Homepage: ✅ {len(links)} product links found")
    except Exception as e:  # noqa: BLE001
        lines.append(f"Homepage: ❌ {esc(str(e)[:300])}")

    try:
        found, diag = scan_listing(diagnose=True)
        lines.append(f"Listing (in-stock only): ✅ {diag['default_count']} product(s) shown")
        if diag.get("with_oos_count") is not None:
            ok = "✅" if diag["with_oos_count"] > 0 else "⚠️"
            lines.append(f"Listing incl. out-of-stock: {ok} {diag['with_oos_count']} product(s)")
        else:
            lines.append(f"Listing incl. out-of-stock: ⚠️ {esc(diag.get('with_oos_error', 'not tested'))}")
        if found:
            sample = ", ".join(sorted(found)[:10])
            lines.append(f"  shown now: {esc(sample)}")
        if diag["xhr"]:
            lines.append("Site data calls seen:")
            lines += [f"  <code>{esc(x[:150])}</code>" for x in diag["xhr"][:8]]
    except Exception as e:  # noqa: BLE001
        lines.append(f"Listing: ❌ {esc(str(e)[:300])}")
        traceback.print_exc()

    lines += ["", "Full page copies are saved in the run's “hmt-debug” download."]
    report = "\n".join(lines)
    print(re.sub(r"<[^>]+>", "", report))
    telegram(report, silent=True)


# --------------------------------------------------------------------------
def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--mode", default="check", choices=["check", "diagnose", "test-telegram"])
    ap.add_argument("--loop", type=int, default=0, metavar="SECONDS",
                    help="keep running, checking every SECONDS (for running on your own computer)")
    args = ap.parse_args()

    if args.mode == "test-telegram":
        ok = telegram("✅ <b>HMT alert bot connected.</b>\nYou'll get a message here as soon as a watch "
                      f"on {esc(BASE)} can be bought.")
        log("test message sent" if ok else "test message FAILED — check token and chat id")
        return 0 if ok else 1
    if args.mode == "diagnose":
        run_diagnose()
        return 0

    while True:
        state = load_state()
        try:
            state = run_check(state)
        except Exception:  # noqa: BLE001
            traceback.print_exc()
        save_state(state)
        if not args.loop:
            return 0
        time.sleep(max(30, args.loop) + random.uniform(0, 10))


if __name__ == "__main__":
    sys.exit(main())

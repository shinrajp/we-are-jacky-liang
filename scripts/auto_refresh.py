#!/usr/bin/env python3
"""
auto_refresh.py - zero-cost, zero-LLM mechanical refresh for the Jacky Liang Case Tracker.

Python 3 stdlib only (no pip install needed in GitHub Actions).

What it does (mechanical feeds only):
  1. GoFundMe  : reads the campaign page's embedded __NEXT_DATA__ JSON and, if the
                 raised total / donation count moved plausibly upward, updates the
                 *current* fundraiser figures (never dated historical snapshots such
                 as timeline entries or milestones).
  2. Google News RSS : finds new on-topic headlines, dedups against the feed,
                 filters off-topic / minor-identifying headlines, and adds at most
                 --max-news items marked "auto_added": true and
                 "review_status": "pending_editorial_review" for editorial vetting.
  3. NY bills  : checks the public NY Assembly bill pages for the tracked bills
                 (S9938 / A11222) and scans newly numbered bills for "Jacky" /
                 "Jie Cai Liang". Notice-only: never changes the bill count.
                 (The NY Senate Open Legislation API requires a key and
                 nysenate.gov serves a Cloudflare challenge to scripts, so the
                 Assembly site, which mirrors Senate bills, is used. If a
                 NYSENATE_API_KEY env var is set, the API is queried too.)
  4. Writes dataset.json + rebuilds index.html from template.html (@@DATA@@)
     ONLY with --write and ONLY if a real field changed. --dry-run (the default)
     never writes anything.

Usage:
  python3 scripts/auto_refresh.py --dry-run     # report only, no writes
  python3 scripts/auto_refresh.py --write       # apply changes
  options: --root DIR  --max-news N  --skip-gofundme --skip-news --skip-bills  --timeout S
Exit code 0 unless inputs cannot be read or safety validation fails.
"""
import argparse
import copy
import datetime as dt
import difflib
import gzip
import html
import json
import os
import re
import sys
import tempfile
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from zoneinfo import ZoneInfo

PT = ZoneInfo("America/Los_Angeles")
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
DEFAULT_GFM_URL = "https://www.gofundme.com/f/help-liang-jiecais-family-after-the-brutal-brooklyn-subway"
NEWS_RSS = ("https://news.google.com/rss/search?q="
            + urllib.parse.quote('"Jacky Liang" OR "Jie Cai Liang" Brooklyn')
            + "&hl=en-US&gl=US&ceid=US:en")
ASSEMBLY_BILL = "https://assembly.state.ny.us/leg/?default_fld=&bn={bn}&term=2025&Summary=Y&Memo=Y&Actions=Y"
NYSENATE_API = "https://legislation.nysenate.gov/api/3/bills/2025/search?term={term}&limit=25&key={key}"

MAX_TOTAL_USD = 200_000_000      # anything above is treated as a parse error
MAX_JUMP_FRACTION = 0.50         # >50% jump in one run is suspicious -> skip
MAX_DONATIONS = 20_000_000


def log(msg):
    print(msg, flush=True)


def warn(msg):
    print("WARNING: " + msg, flush=True)


# --------------------------------------------------------------------------- HTTP
def fetch(url, timeout=25, retries=2):
    """Return (status, text). Never raises; status is None on network failure."""
    headers = {
        "User-Agent": UA,
        "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
        "Accept-Language": "en-US,en;q=0.9",
        "Accept-Encoding": "gzip",
    }
    last = (None, "no attempt")
    for attempt in range(retries + 1):
        try:
            req = urllib.request.Request(url, headers=headers)
            with urllib.request.urlopen(req, timeout=timeout) as r:
                raw = r.read()
                if r.headers.get("Content-Encoding") == "gzip":
                    raw = gzip.decompress(raw)
                return r.status, raw.decode("utf-8", errors="replace")
        except urllib.error.HTTPError as e:
            try:
                body = e.read().decode("utf-8", errors="replace")
            except Exception:
                body = ""
            last = (e.code, body)
            if e.code in (429, 500, 502, 503, 504) and attempt < retries:
                time.sleep(2 * (attempt + 1))
                continue
            return last
        except Exception as e:
            last = (None, f"{type(e).__name__}: {e}")
            if attempt < retries:
                time.sleep(2 * (attempt + 1))
    return last


def looks_blocked(text):
    t = (text or "")[:5000].lower()
    return any(s in t for s in ("just a moment", "cf-challenge", "captcha", "access denied",
                                "attention required", "unusual traffic"))


# --------------------------------------------------------------------------- time
def now_pt():
    return dt.datetime.now(PT).replace(microsecond=0)


def display_pt(t):
    h = t.hour % 12 or 12
    return f"{t.strftime('%b')} {t.day}, {t.year}, {h}:{t.minute:02d} {'AM' if t.hour < 12 else 'PM'} PT"


def short_date(t):
    return f"{t.strftime('%b')} {t.day}"


# --------------------------------------------------------------------------- formatting
def money(n):
    return f"${n:,.0f}"


def money_short(n):
    return f"${n / 1_000_000:.2f}M" if n >= 1_000_000 else f"${n:,.0f}"


def k_short(n):
    return f"~{round(n / 1000):,}K" if n >= 10_000 else f"{n:,}"


# --------------------------------------------------------------------------- 1. GoFundMe
def parse_gofundme(page):
    """Return (total, donations, title, method) from __NEXT_DATA__ Apollo state; regex fallback."""
    m = re.search(r'<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>', page, re.S)
    if m:
        try:
            nd = json.loads(m.group(1))
            apollo = nd.get("props", {}).get("pageProps", {}).get("__APOLLO_STATE__", {})
            for key, obj in apollo.items():
                if key.startswith("Fundraiser:") and isinstance(obj, dict) and "currentAmount" in obj:
                    cur = obj.get("currentAmount") or {}
                    amt = cur.get("amount") if isinstance(cur, dict) else cur
                    if isinstance(cur, dict) and cur.get("currencyCode") not in (None, "USD"):
                        return None, None, None, f"non-USD currency {cur.get('currencyCode')}"
                    return amt, obj.get("donationCount"), obj.get("title"), "__NEXT_DATA__"
        except Exception:
            pass
    a = re.search(r'"currentAmount":\{[^{}]*?"amount":([0-9.]+)', page)
    c = re.search(r'"donationCount":(\d+)', page)
    if a:
        return float(a.group(1)), (int(c.group(1)) if c else None), None, "regex"
    return None, None, None, "not found"


def check_gofundme(d, timeout):
    ff = d.get("family_fundraiser") or {}
    url = ff.get("url") or DEFAULT_GFM_URL
    cur_total = (ff.get("total") or {}).get("value")
    cur_don = (ff.get("donations") or {}).get("value")
    res = {"changed": False, "notes": []}
    status, page = fetch(url, timeout=timeout)
    if status != 200 or not page:
        warn(f"GoFundMe: HTTP {status} ({str(page)[:120]!r}); skipping GoFundMe update.")
        res["status"] = f"skipped (HTTP {status})"
        return res
    if looks_blocked(page) and "__NEXT_DATA__" not in page:
        warn("GoFundMe: bot-challenge/blocked page detected; skipping GoFundMe update.")
        res["status"] = "skipped (blocked)"
        return res
    total, don, title, how = parse_gofundme(page)
    if total is None:
        warn(f"GoFundMe: could not parse raised amount ({how}); skipping.")
        res["status"] = "skipped (unparseable)"
        return res
    try:
        total = int(round(float(total)))
    except Exception:
        warn(f"GoFundMe: non-numeric amount {total!r}; skipping.")
        res["status"] = "skipped (non-numeric)"
        return res
    if title and "liang" not in title.lower():
        warn(f"GoFundMe: page title {title!r} does not look like the Liang campaign; skipping.")
        res["status"] = "skipped (wrong campaign)"
        return res
    log(f"GoFundMe: parsed via {how}: raised {money(total)}, donations {don!r}; "
        f"dataset has {money(cur_total) if isinstance(cur_total, (int, float)) else cur_total} / {cur_don!r}")
    res["live_total"], res["live_donations"] = total, don

    new_total = None
    if not isinstance(cur_total, (int, float)):
        warn("GoFundMe: dataset total missing/non-numeric; not updating total.")
    elif total == cur_total:
        log("GoFundMe: raised total unchanged.")
    elif total < cur_total:
        warn(f"GoFundMe: live total {money(total)} LOWER than stored {money(cur_total)}; not overwriting.")
    elif total <= 0 or total > MAX_TOTAL_USD or total > cur_total * (1 + MAX_JUMP_FRACTION):
        warn(f"GoFundMe: live total {money(total)} fails sanity bounds vs {money(cur_total)}; skipping.")
    else:
        new_total = total

    new_don = None
    if isinstance(don, bool):
        don = None
    if isinstance(don, int) and isinstance(cur_don, (int, float)):
        if don == cur_don:
            log("GoFundMe: donation count unchanged.")
        elif (cur_don % 1000 == 0 and abs(don - cur_don) < 500
              and "about" in str(ff["donations"].get("label", "")).lower()):
            log(f"GoFundMe: live donations {don:,} is within rounding of the stored approximate "
                f"{cur_don:,.0f} ('about' figure); treated as unchanged.")
        elif don < cur_don:
            warn(f"GoFundMe: live donations {don} lower than stored {cur_don}; not overwriting.")
        elif don > MAX_DONATIONS or don > cur_don * (1 + MAX_JUMP_FRACTION) + 1000:
            warn(f"GoFundMe: live donations {don} fails sanity bounds vs {cur_don}; skipping.")
        else:
            new_don = don
    elif don is not None:
        warn(f"GoFundMe: donation count {don!r} not usable.")

    if new_total is None and new_don is None:
        res["status"] = "no change"
        return res

    t = now_pt()
    sd = short_date(t)
    kms = {k.get("id"): k for k in d.get("key_metrics", []) if isinstance(k, dict)}
    if new_total is not None:
        old_full, new_full = money(cur_total), money(new_total)
        ff["total"]["value"] = new_total
        lbl = ff["total"].get("label", "").replace(old_full, new_full)
        lbl = re.sub(r"page retrieved [A-Za-z]{3} \d{1,2}, \d{4}",
                     f"page retrieved {t.strftime('%b')} {t.day}, {t.year}", lbl)
        ff["total"]["label"] = lbl
        km = kms.get("fundraiser")
        if km is not None:
            km["value"] = new_total
            km["display"] = money_short(new_total)
        # Scale-vs-BLM "Fundraising (USD)" row (current figure)
        for mrow in (d.get("blm_comparison") or {}).get("metrics", []):
            jl = mrow.get("jacky_liang") if isinstance(mrow, dict) else None
            if isinstance(jl, dict) and jl.get("value") == cur_total and "GoFundMe" in str(jl.get("label", "")):
                jl["value"] = new_total
                jl["label"] = f"{new_full} GoFundMe (page, {sd})"
        res["notes"].append(f"total {old_full} -> {new_full}")
    if new_don is not None:
        ff["donations"]["value"] = new_don
        ff["donations"]["label"] = (
            f"About {k_short(new_don).lstrip('~')} donations (GoFundMe page, {sd}; exact count {new_don:,})")
        km = kms.get("donations")
        if km is not None:
            km["value"] = new_don
            km["display"] = k_short(new_don)
        res["notes"].append(f"donations {cur_don:,} -> {new_don:,}")
    res["changed"] = True
    res["status"] = "updated: " + "; ".join(res["notes"])
    return res


# --------------------------------------------------------------------------- 2. Google News RSS
CASE_TERMS = ("jacky liang", "jie cai liang", "liang jie cai", "liang jiecai", "jiecai liang",
              "jacky jie cai", "jacky's law")
CASE_CONTEXT = ("subway", "brooklyn", "chef", "rally", "rallies", "vigil", "fundraiser", "gofundme",
                "suspect", "charged", "court", "judge")
# Optional private blocklist of minors' names (one per line) - keep OUT of a public repo.
# In GitHub Actions supply it via the MINOR_NAME_BLOCKLIST secret (newline/comma separated).
BLOCKLIST_FILE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "minor_name_blocklist.txt")


def load_blocklist():
    names = []
    if os.path.exists(BLOCKLIST_FILE):
        with open(BLOCKLIST_FILE, encoding="utf-8") as f:
            names += [l.strip() for l in f if l.strip() and not l.startswith("#")]
    env = os.environ.get("MINOR_NAME_BLOCKLIST", "")
    names += [l.strip() for l in re.split(r"[\n,]", env) if l.strip()]
    return names


def norm_title(s):
    s = html.unescape(s or "")
    s = unicodedata.normalize("NFKD", s).lower()
    for a, b in (("\u2019", "'"), ("\u2018", "'"), ("\u201c", '"'), ("\u201d", '"')):
        s = s.replace(a, b)
    s = re.sub(r"[^a-z0-9' ]+", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def split_outlet(title, source):
    title = html.unescape(title or "").strip()
    if source and title.endswith(" - " + source):
        return title[: -(len(source) + 3)].strip(), source
    if " - " in title:
        head, tail = title.rsplit(" - ", 1)
        if len(tail) < 60:
            return head.strip(), source or tail.strip()
    return title, source or ""


ALLOW_NAME_WORDS = {"jacky", "liang", "jie", "cai", "jiecai", "brooklyn", "new", "york", "nyc", "family",
                    "court", "supreme", "subway", "china", "chinese", "national", "day", "manhattan",
                    "kings", "county", "long", "island", "san", "francisco", "los", "angeles"}


def minor_name_suspect(headline, blocklist):
    """Return a reason if the headline may identify a minor by name, else None."""
    low = headline.lower()
    for n in blocklist:
        if n.lower() in low:
            return "blocklisted name"
    if re.search(r"\b\d{1,2}[- ]year[- ]old\b|\bjuvenile|\bminors?\b|\bteen|\bboy\b|\bgirl\b|"
                 r"suspect|charged|accused|defendant", low):
        for m in re.finditer(r"\b([A-Z][a-z]+)\s+([A-Z][a-z]+)\b", headline):
            a, b = m.group(1).lower(), m.group(2).lower()
            if a in ALLOW_NAME_WORDS or b in ALLOW_NAME_WORDS:
                continue
            near = low[max(0, m.start() - 40): m.end() + 40]
            if re.search(r"year[- ]old|juvenile|minor|teen|suspect|charged|accused|boy|girl|defendant", near):
                return f"possible personal name near minor/suspect wording: '{m.group(0)}'"
    return None


def on_topic(headline):
    low = norm_title(headline)
    if any(norm_title(t) in low for t in CASE_TERMS):
        return True
    if "liang" in low and any(c in low for c in CASE_CONTEXT):
        return True
    if "jacky" in low and sum(c in low for c in CASE_CONTEXT) >= 2:
        return True
    return False


def guess_topic(headline):
    low = headline.lower()
    if re.search(r"gofundme|fundrais|donat", low):
        return "Fundraiser"
    if re.search(r"judge|court|hearing|charged|indict|arraign|prosecut|lawyer|attorney|tried as|\blaw\b|\bbill", low):
        return "Legal"
    if re.search(r"nypd|police|officers|safety|security", low):
        return "Policy"
    if re.search(r"mamdani|mayor|governor|hochul|trump|lawmaker|senator|congress|council", low):
        return "Officials"
    if re.search(r"china|beijing|embassy|canada|taiwan|london|europe|toronto|vancouver", low):
        return "International"
    return "Rallies"


def similar(a, b):
    if not a or not b:
        return False
    if a == b or (len(a) > 25 and (a in b or b in a)):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= 0.80


STOP = set("""a an the of to in on for at by with from as and or is are was were be been after over about
into its his her their that this who whom which what how why it he she they we you i us our s jacky liang
jie cai jiecai nyc ny new york brooklyn chef slain killed death dies died murder subway attack attacked beating
immigrant chinese""".split())
SYN = {"rallies": "rally", "vigils": "vigil", "protests": "rally", "protest": "rally", "march": "rally",
       "marches": "rally", "gathered": "gather", "gathers": "gather", "honoring": "honor", "honors": "honor",
       "demanding": "demand", "demands": "demand", "postponed": "postpone", "show": "concert", "gig": "concert",
       "remarks": "rant", "tirade": "rant", "teenager": "teen", "suspects": "suspect",
       "declines": "decline", "released": "release"}


def story_tokens(nt):
    out = set()
    for w in nt.replace("'", " ").split():
        w = SYN.get(w, w)
        if w in STOP or len(w) < 3:
            continue
        out.add(w)
    return out


def same_story(nt, other):
    """Title similarity OR keyword overlap indicating the same underlying story."""
    if similar(nt, other):
        return True
    a, b = story_tokens(nt), story_tokens(other)
    if len(a) < 3 or len(b) < 3:
        return False   # too few distinctive words (e.g. "Candlelight vigil held") to judge
    inter = len(a & b)
    containment = inter / min(len(a), len(b))
    jacc = inter / len(a | b)
    if inter >= 2 and containment >= 0.6:
        return True
    return jacc >= 0.45


def check_news(d, timeout, max_news, baseline=None):
    res = {"changed": False, "added": []}
    feed = d.get("latest_news_feed")
    if not isinstance(feed, list):
        warn("News: latest_news_feed missing; skipping news.")
        res["status"] = "skipped (no feed)"
        return res
    status, body = fetch(NEWS_RSS, timeout=timeout)
    if status != 200 or not body:
        warn(f"News: Google News RSS HTTP {status}; skipping news.")
        res["status"] = f"skipped (HTTP {status})"
        return res
    try:
        root = ET.fromstring(body.encode("utf-8"))
    except ET.ParseError as e:
        warn(f"News: RSS parse error {e}; skipping news.")
        res["status"] = "skipped (parse error)"
        return res
    items = root.findall(".//item")
    res["fetched"] = len(items)

    existing_titles = [norm_title(split_outlet(n.get("headline", ""), n.get("outlet"))[0])
                       for n in feed if isinstance(n, dict)]
    # Story signatures: headline + summary, so differently worded coverage of an event
    # already in the feed is recognised as a duplicate.
    existing_sigs = [norm_title(f"{n.get('headline', '')} {n.get('summary', '')}") for n in feed if isinstance(n, dict)]
    existing_urls = {str(n.get("url", "")).split("?")[0].rstrip("/") for n in feed if isinstance(n, dict)}
    blocklist = load_blocklist()
    stats = {"dup_existing": 0, "dup_in_batch": 0, "off_topic": 0, "minor_flag": 0, "old": 0}
    flagged, candidates, seen_batch = [], [], []

    # Don't backfill old stories the editorial pass already reviewed: only consider RSS
    # items published AFTER the dataset's last_updated. Items already auto-added earlier
    # are caught by dedup.
    cutoff = None
    stored_cut = (d.get("meta") or {}).get("news_rss_cutoff") if isinstance(d.get("meta"), dict) else None
    try:
        if stored_cut:
            cutoff = dt.datetime.fromisoformat(stored_cut)
        elif baseline:
            cutoff = dt.datetime.fromisoformat(baseline)
    except Exception:
        cutoff = None
    if cutoff is None:
        dates = sorted(n.get("date", "") for n in feed if isinstance(n, dict) and n.get("date"))
        if dates:
            cutoff = dt.datetime.fromisoformat(dates[-1]).replace(tzinfo=PT)
    log(f"News: only considering items published after {cutoff.astimezone(PT).isoformat() if cutoff else 'n/a'} "
        f"(dataset last_updated {baseline}).")

    parsed = []
    for it in items:
        src_el = it.find("source")
        source = (src_el.text or "").strip() if src_el is not None else ""
        head, outlet = split_outlet(it.findtext("title"), source)
        link = (it.findtext("link") or "").strip()
        try:
            pdt = parsedate_to_datetime(it.findtext("pubDate") or "").astimezone(PT)
        except Exception:
            pdt = None
        parsed.append((pdt, head, outlet, link))
    parsed.sort(key=lambda x: x[0] or dt.datetime.min.replace(tzinfo=PT), reverse=True)

    for pdt, head, outlet, link in parsed:
        nt = norm_title(head)
        date = pdt.date().isoformat() if pdt else None
        if not on_topic(head):
            stats["off_topic"] += 1
            continue
        dup = link.split("?")[0].rstrip("/") in existing_urls
        if not dup:
            for e, sig in zip(existing_titles, existing_sigs):
                if similar(nt, e) or same_story(nt, sig):
                    dup = True
                    break
        if dup:
            stats["dup_existing"] += 1
            continue
        if any(same_story(nt, s) for s in seen_batch):
            stats["dup_in_batch"] += 1
            continue
        if cutoff and (pdt is None or pdt < cutoff):
            stats["old"] += 1
            continue
        flag = minor_name_suspect(head, blocklist)
        if flag:
            stats["minor_flag"] += 1
            flagged.append((head, flag))
            continue
        seen_batch.append(nt)
        candidates.append((date, head, outlet, link))

    res["stats"], res["candidates"] = stats, len(candidates)
    chosen = candidates[:max_news]
    held = candidates[max_news:]
    # Advance the cursor only past items we actually added. Held items stay eligible next run.
    if held:
        held_times = []
        for date, head, outlet, link in held:
            # date is YYYY-MM-DD; recover full timestamp from parsed list
            pass
        pdt_by_link = {link: pdt for pdt, head, outlet, link in parsed}
        times = [pdt_by_link.get(link) for date, head, outlet, link in held]
        times = [x for x in times if x is not None]
        if times:
            res["next_cutoff"] = min(times).isoformat()
        elif cutoff is not None:
            res["next_cutoff"] = cutoff.isoformat()
    elif chosen:
        res["next_cutoff"] = now_pt().isoformat()
    log(f"News: fetched {len(items)} RSS items; duplicates of existing feed {stats['dup_existing']}, "
        f"duplicates within RSS batch {stats['dup_in_batch']}, off-topic {stats['off_topic']}, "
        f"older than window {stats['old']}, minor-name flagged {stats['minor_flag']}; "
        f"{len(candidates)} new candidate(s) not in feed, would add {len(chosen)} (cap {max_news}).")
    if flagged:
        warn(f"[name-filter] Skipped {len(flagged)} headline(s) matching minor-name filter "
             "(text redacted for public log safety)")
    for c in candidates:
        date, head, outlet, link = c
        log(f"   [{'ADD ' if c in chosen else 'held'}] {date} | {outlet} | {head}")
    if not chosen:
        res["status"] = "no new items"
        return res
    t = now_pt()
    new_entries = [{
        "date": date or t.date().isoformat(),
        "outlet": outlet or "Google News",
        "headline": head,
        "summary": "Auto-added from Google News RSS; pending editorial review.",
        "topic": guess_topic(head),
        "url": link,
        "auto_added": True,
        "review_status": "pending_editorial_review",
        "auto_added_at": t.isoformat(),
    } for date, head, outlet, link in chosen]
    d["latest_news_feed"] = new_entries + feed   # newest first, like the existing feed
    res["added"] = new_entries
    res["changed"] = True
    res["status"] = f"added {len(new_entries)} item(s) pending editorial review"
    return res


# --------------------------------------------------------------------------- 3. NY bills
def page_text(page):
    t = re.sub(r"<script.*?</script>|<style.*?</style>", "", page, flags=re.S)
    t = html.unescape(re.sub(r"<[^>]+>", " ", t))
    return re.sub(r"\s+", " ", t)


def assembly_bill(bn, timeout):
    status, page = fetch(ASSEMBLY_BILL.format(bn=bn), timeout=timeout, retries=1)
    if status != 200 or not page or looks_blocked(page):
        return None
    t = page_text(page)
    if "was not found" in t:
        return {"found": False}
    i = t.find("Video/Transcript")
    body = t[i + len("Video/Transcript"):] if i >= 0 else t
    if bn not in body:
        return None
    return {"found": True, "text": body.strip(),
            "mentions_jacky": bool(re.search(r"jacky|jie cai liang|liang jie cai", body, re.I))}


def bill_num(s):
    m = re.match(r"([AS])0*(\d+)", s or "")
    return (m.group(1), int(m.group(2))) if m else None


def check_bills(d, timeout, scan_ahead=40):
    res = {"changed": False, "notices": []}   # notice-only: never sets changed
    bills = (d.get("bills_introduced") or {}).get("bills") or []
    tracked = [bn for bn in (bill_num(b.get("bill")) for b in bills if isinstance(b, dict)) if bn]
    count = ((d.get("bills_introduced") or {}).get("count") or {}).get("value")
    log(f"Bills: dataset bill count = {count}; tracked bills = {[f'{c}{n}' for c, n in tracked]}")
    checked = unavailable = 0

    for ch, n in tracked:
        bn = f"{ch}{n:05d}"   # Assembly site pads to 5 digits (S9938 -> S09938)
        info = assembly_bill(bn, timeout)
        if info is None:
            unavailable += 1
            warn(f"Bills: could not load Assembly page for {bn}.")
            continue
        checked += 1
        if not info["found"]:
            log(f"Bills: {bn} not found on Assembly site.")
            continue
        log(f"Bills: {bn} found; mentions Jacky/Liang: {info['mentions_jacky']}; {info['text'][:200]!r}")
        if info["mentions_jacky"]:
            res["notices"].append(f"Tracked bill {bn} now mentions Jacky/Liang - editorial review.")

    # Scan newly numbered bills beyond the highest tracked bill in each chamber.
    for chamber in ("A", "S"):
        nums = [n for c, n in tracked if c == chamber]
        if not nums:
            continue
        start = max(nums) + 1
        misses = scanned = 0
        n = start
        while misses < 5 and scanned < scan_ahead:
            bn = f"{chamber}{n:05d}"
            info = assembly_bill(bn, timeout)
            scanned += 1
            n += 1
            if info is None:
                unavailable += 1
                misses += 1
                continue
            if not info["found"]:
                misses += 1
                continue
            misses = 0
            checked += 1
            if info["mentions_jacky"]:
                res["notices"].append(f"New bill {bn} mentions Jacky/Liang: {info['text'][:200]!r} - "
                                      "verify bill ID before changing bill count.")
            time.sleep(0.3)
        log(f"Bills: scanned {scanned} {chamber}-numbered bills starting at {chamber}{start:05d}.")

    key = os.environ.get("NYSENATE_API_KEY", "").strip()
    if key:
        for term in ('"Jacky Liang"', '"Jie Cai Liang"', '"Jacky\'s Law"'):
            status, body = fetch(NYSENATE_API.format(term=urllib.parse.quote(term), key=urllib.parse.quote(key)),
                                 timeout=timeout, retries=1)
            if status == 200:
                try:
                    js = json.loads(body)
                    ids = [(it.get("result") or {}).get("basePrintNo")
                           for it in ((js.get("result") or {}).get("items") or [])]
                    log(f"Bills: Open Legislation search {term}: {ids}")
                    for i in ids:
                        if i and bill_num(i) not in tracked:
                            res["notices"].append(f"Open Legislation match {i} for {term} - verify before changing count.")
                except Exception as e:
                    warn(f"Bills: Open Legislation parse error {e}")
            else:
                warn(f"Bills: Open Legislation search HTTP {status}.")
    else:
        log("Bills: NY Senate Open Legislation API skipped (it requires an API key; optional NYSENATE_API_KEY). "
            "Used public NY Assembly bill pages, which mirror Senate bills.")

    for n_ in res["notices"]:
        warn("Bills NOTICE: " + n_)
    if not res["notices"]:
        log("Bills: no new Jacky/Liang bill mentions found; bill count left unchanged.")
    res["status"] = (f"checked {checked} bill pages, {unavailable} unavailable, "
                     f"{len(res['notices'])} notice(s); bill count NOT modified")
    return res


# --------------------------------------------------------------------------- 4. Misinformation / court-argument watch
WATCH_QUEUE = os.path.join(os.path.dirname(os.path.abspath(__file__)), "watch_queue.json")
NAME_Q = '"Jacky Liang" OR "Jie Cai Liang"'
WATCH_QUERIES = (
    ("misinformation_or_factcheck",
     NAME_Q + ' (hoax OR "fact check" OR false OR rumor OR misinformation OR "Azealia Banks")'),
    ("court_argument",
     NAME_Q + ' ("defense attorney" OR "Family Court" OR arraignment OR "Judge" OR "self-defense")'),
)
FACTCHECK_FEEDS = (
    ("Snopes", "https://www.snopes.com/feed/"),
    ("Lead Stories", "https://leadstories.com/atom.xml"),
)


def gnews_url(q):
    return ("https://news.google.com/rss/search?q=" + urllib.parse.quote(q)
            + "&hl=en-US&gl=US&ceid=US:en")


def norm_url(u):
    return str(u or "").split("?")[0].rstrip("/").lower()


def walk_strings(o, urls, titles):
    if isinstance(o, dict):
        for k, v in o.items():
            if isinstance(v, str):
                if v.startswith("http"):
                    urls.add(norm_url(v))
                elif k in TITLE_KEYS and len(v) > 12:
                    titles.append(norm_title(v))
            else:
                walk_strings(v, urls, titles)
    elif isinstance(o, list):
        for v in o:
            walk_strings(v, urls, titles)


def parse_feed_items(body):
    """Return list of (title, outlet, published_iso_or_raw, url) from RSS or Atom."""
    root = ET.fromstring(body.encode("utf-8") if isinstance(body, str) else body)
    out = []
    def local(tag):
        return tag.rsplit("}", 1)[-1]
    for el in root.iter():
        if local(el.tag) not in ("item", "entry"):
            continue
        title = outlet = published = link = ""
        for ch in list(el):
            ln = local(ch.tag)
            if ln == "title" and not title:
                title = "".join(ch.itertext()).strip()
            elif ln == "source" and not outlet:
                outlet = (ch.text or "").strip()
            elif ln in ("pubDate", "published", "updated") and not published:
                published = (ch.text or "").strip()
            elif ln == "link":
                href = ch.get("href") or (ch.text or "").strip()
                if href and (not link or ch.get("rel") in (None, "alternate")):
                    link = href
        head, outlet = split_outlet(title, outlet)
        pdt = None
        if published:
            try:
                pdt = parsedate_to_datetime(published).astimezone(PT)
            except Exception:
                try:
                    pdt = dt.datetime.fromisoformat(published.replace("Z", "+00:00")).astimezone(PT)
                except Exception:
                    pdt = None
        out.append((head, outlet, pdt.isoformat() if pdt else published, link))
    return out


def mentions_case(text):
    low = norm_title(text)
    return "jacky liang" in low or "jie cai liang" in low or "liang jie cai" in low


TITLE_KEYS = {"headline", "title", "claim", "quote", "summary", "event", "label", "detail",
              "action_summary", "quoted_claim", "section_title", "proposal", "item", "verdict",
              "defense_arguments", "prosecution_nypd_record", "key_takeaways", "rulings", "key_facts",
              "amplified_by", "response", "factCheck", "rebuttal"}


def collect_text(o, out):
    if isinstance(o, dict):
        for v in o.values():
            collect_text(v, out)
    elif isinstance(o, list):
        for v in o:
            collect_text(v, out)
    elif isinstance(o, str) and not o.startswith("http") and len(o) > 12:
        out.append(norm_title(o))


def parse_when(s):
    if not s:
        return None
    try:
        t = dt.datetime.fromisoformat(str(s).replace("Z", "+00:00"))
    except Exception:
        try:
            t = parsedate_to_datetime(str(s))
        except Exception:
            return None
    if t.tzinfo is None:
        t = t.replace(tzinfo=PT)
    return t.astimezone(dt.timezone.utc)



# --------------------------------------------------------------------------- 4b. "Expected to act" officials (v3.5)
# Free and token-free: polls each listed official's press-page RSS and a Google News RSS query
# (dataset.json expected_to_act.entries[].watch.feeds). Any item that mentions the case is queued
# as "expected_to_act_mention" for the daily verification step, which also runs one X search per
# official (from:<watch.handle>). A confirmed statement/action moves the official to
# elected_officials ("Who Actually Acted?") and removes the entry from expected_to_act.
def check_expected(d, timeout, urls, queued_titles):
    out = []
    eta = d.get("expected_to_act") if isinstance(d.get("expected_to_act"), dict) else None
    if not eta:
        return out
    since = parse_when(eta.get("last_checked") or "")
    for e in eta.get("entries") or []:
        if not isinstance(e, dict):
            continue
        name = str(e.get("name") or "").strip()
        last = name.split()[-1].lower() if name else ""
        for url in ((e.get("watch") or {}).get("feeds") or []):
            status, body = fetch(url, timeout=timeout)
            if status != 200 or not body or looks_blocked(body):
                warn(f"Expected: {name}: feed HTTP {status}.")
                continue
            try:
                items = parse_feed_items(body)
            except ET.ParseError as ex:
                warn(f"Expected: {name}: parse error {ex}.")
                continue
            press = "news.google.com" not in url
            n_hit = 0
            for title, outlet, published, link in items:
                if not mentions_case(title):
                    continue
                if not press and last and last not in title.lower():
                    continue
                when = parse_when(published or "")
                try:
                    if since and when and when < since:
                        continue
                except TypeError:
                    pass
                nu, nt = norm_url(link), norm_title(title)
                if nu in urls or nt in queued_titles:
                    continue
                urls.add(nu); queued_titles.append(nt); n_hit += 1
                out.append({
                    "category": "expected_to_act_mention",
                    "official": name,
                    "title": title,
                    "outlet": outlet or ("official press page" if press else ""),
                    "published": published,
                    "url": link,
                    "detected_at": now_pt().isoformat(),
                    "review_status": "pending_editorial_review",
                })
            log(f"Expected: {name}: {len(items)} item(s) from {'press feed' if press else 'Google News'}, {n_hit} new mention(s).")
    return out

def check_watch(d, timeout, baseline=None, skip_figures=False, write_mode=False, skip_voices=False):
    res = {"changed": False, "new_items": [], "feeds": {}}
    urls, titles = set(), []
    walk_strings(d, urls, titles)   # entire dataset, all sections
    corpus = []
    collect_text(d, corpus)        # all dataset text, for undated-item dedup
    queue = {"items": []}
    if os.path.exists(WATCH_QUEUE):
        try:
            with open(WATCH_QUEUE, encoding="utf-8") as f:
                queue = json.load(f)
            if not isinstance(queue, dict):
                queue = {"items": queue if isinstance(queue, list) else []}
        except Exception as e:
            warn(f"Watch: could not read existing watch_queue.json ({type(e).__name__}); treating as empty.")
            queue = {"items": []}
    queued = queue.get("items") if isinstance(queue.get("items"), list) else []
    for it in queued:
        if isinstance(it, dict):
            urls.add(norm_url(it.get("url")))
            if it.get("title"):
                titles.append(norm_title(it.get("title")))

    blocklist = load_blocklist()
    found = []
    figure_items = []
    minor_skipped = 0

    for category, q in WATCH_QUERIES:
        status, body = fetch(gnews_url(q), timeout=timeout)
        label = f"Google News [{category}]"
        if status != 200 or not body:
            warn(f"Watch: {label} HTTP {status}.")
            res["feeds"][label] = f"HTTP {status}"
            continue
        try:
            items5 = parse_feed_items_with_summary(body)
            items = [it[:4] for it in items5]
        except ET.ParseError as e:
            warn(f"Watch: {label} parse error {e}.")
            res["feeds"][label] = "parse error"
            continue
        hits = [it for it in items if mentions_case(it[0]) or on_topic(it[0])]
        res["feeds"][label] = f"HTTP 200, {len(items)} items, {len(hits)} case-related"
        log(f"Watch: {label}: HTTP 200, {len(items)} RSS items, {len(hits)} mentioning the case.")
        for it in hits:
            found.append((category, it))
        hit_keys = {(h[0], h[3]) for h in hits}
        figure_items.extend((label, it) for it in items5 if (it[0], it[3]) in hit_keys)

    for name, url in FACTCHECK_FEEDS:
        status, body = fetch(url, timeout=timeout)
        if status != 200 or not body or looks_blocked(body):
            warn(f"Watch: {name} feed HTTP {status}.")
            res["feeds"][name] = f"HTTP {status}"
            continue
        try:
            items5 = parse_feed_items_with_summary(body)
            items = [it[:4] for it in items5]
        except ET.ParseError as e:
            warn(f"Watch: {name} parse error {e}.")
            res["feeds"][name] = f"HTTP {status}, parse error"
            continue
        hits = [it for it in items if mentions_case(" ".join(it[:2]))]
        res["feeds"][name] = f"HTTP {status}, {len(items)} items, {len(hits)} mentioning Jacky Liang / Jie Cai Liang"
        log(f"Watch: {name} feed {url}: HTTP {status}, {len(items)} items, {len(hits)} mentioning the case.")
        for it in hits:
            found.append(("misinformation_or_factcheck", it))
        hit_keys = {(h[0], h[3]) for h in hits}
        figure_items.extend((name, it) for it in items5 if (it[0], it[3]) in hit_keys)

    # Extra free Google News RSS query aimed at titled public figures (figures detector only).
    for category, q in FIGURE_QUERIES:
        status, body = fetch(gnews_url(q), timeout=timeout)
        label = f"Google News [{category}]"
        if status != 200 or not body:
            warn(f"Figures: {label} HTTP {status}.")
            res["feeds"][label] = f"HTTP {status}"
            continue
        try:
            items5 = parse_feed_items_with_summary(body)
        except ET.ParseError as e:
            warn(f"Figures: {label} parse error {e}.")
            res["feeds"][label] = "parse error"
            continue
        hits5 = [it for it in items5 if mentions_case(it[0]) or on_topic(it[0])]
        res["feeds"][label] = f"HTTP 200, {len(items5)} items, {len(hits5)} case-related"
        log(f"Figures: {label}: HTTP 200, {len(items5)} RSS items, {len(hits5)} mentioning the case.")
        figure_items.extend((label, it) for it in hits5)

    seen_batch_urls, seen_batch_titles = set(), []
    dup = old_count = 0
    detected = now_pt().isoformat()
    base_utc = parse_when(baseline)
    log(f"Watch: only flagging items published after {base_utc.isoformat() if base_utc else 'n/a'} (UTC); "
        f"undated items are kept only if not matched anywhere in dataset.json.")
    for category, (title, outlet, published, link) in found:
        nu = norm_url(link)
        nt = norm_title(title)
        when = parse_when(published)
        if when is not None and base_utc is not None and when <= base_utc:
            old_count += 1
            continue
        if when is None and any(similar(nt, c) or same_story(nt, c) or (len(nt) > 20 and nt in c) for c in corpus):
            dup += 1
            continue
        if (nu and nu in urls) or (nu and nu in seen_batch_urls) or any(similar(nt, t) or same_story(nt, t) for t in titles) \
                or any(similar(nt, t) or same_story(nt, t) for t in seen_batch_titles):
            dup += 1
            continue
        if minor_name_suspect(title, blocklist):
            minor_skipped += 1
            continue
        if nu:
            seen_batch_urls.add(nu)
        seen_batch_titles.append(nt)
        res["new_items"].append({
            "category": category,
            "title": title,
            "outlet": outlet,
            "published": published,
            "url": link,
            "detected_at": detected,
            "review_status": "pending_editorial_review",
        })
    if minor_skipped:
        warn(f"[name-filter] Skipped {minor_skipped} watch item(s) matching minor-name filter "
             "(text redacted for public log safety)")
    log(f"Watch: {len(found)} case-related hit(s) across watch feeds; {old_count} published on/before last_updated; "
        f"{dup} already tracked/queued; "
        f"{minor_skipped} redacted by minor-name filter; {len(res['new_items'])} genuinely new.")
    for it in res["new_items"]:
        log(f"   [watch:{it['category']}] {it['published']} | {it['outlet']} | {it['title']}")
    res["queue_before"] = queued
    if not skip_figures:
        try:
            cands, fst = detect_figures(d, figure_items, baseline, queued)
        except Exception as e:
            warn(f"Figures: detector failed ({type(e).__name__}: {e}); no candidates.")
            cands, fst = [], {}
        res["figure_candidates"] = cands
        if fst.get("minor"):
            warn(f"[name-filter] Skipped {fst['minor']} public-figure candidate(s) matching minor-name filter "
                 "(text redacted for public log safety)")
        if fst:
            log(f"Figures: scanned {fst['scanned']} case-related feed item(s); {fst['old']} published on/before "
                f"last_updated; {fst['matches']} title+name match(es); {fst['known']} already tracked in "
                f"officials/hate-crime/amplifiers; {fst['queued_dup']} already queued or repeated.")
        for c in cands:
            log(f"   [figures:{c['kind_hint']}] {c['name']} ({c['role_guess']}) | {c['published']} | "
                f"{c['source_name']} | {c['headline']}")
        log(f"[figures] {len(cands)} new candidate(s) " + ("queued" if write_mode else "would be queued (dry run)"))
    if not skip_voices:
        try:
            vcands, vst = detect_voices(d, figure_items, baseline, queued)
        except Exception as e:
            warn(f"Voices: detector failed ({type(e).__name__}: {e}); no candidates.")
            vcands, vst = [], {}
        res["voice_candidates"] = vcands
        if vst.get("minor"):
            warn(f"[name-filter] Skipped {vst['minor']} public-voice candidate(s) matching minor-name filter "
                 "(text redacted for public log safety)")
        if vst:
            log(f"Voices: scanned {vst['scanned']} distinct case-related headline(s); {vst['old']} published "
                f"on/before last_updated or undated; {vst['names']} name(s) found; {vst['single']} in fewer than "
                f"2 headlines from different sources; {vst['titled']} titled official(s); {vst['known']} already "
                f"tracked in officials/hate-crime/amplifiers/public_voices; {vst['queued_dup']} already queued.")
        for c in vcands:
            log(f"   [voices] {c['name']} | {c['distinct_headlines']} headline(s), {c['distinct_sources']} source(s) | "
                f"{c['published']} | {c['source_name']} | {c['headlines'][0]}")
        log(f"[voices] {len(vcands)} new candidate(s) " + ("queued" if write_mode else "would be queued (dry run)"))
    try:
        eta_items = check_expected(d, timeout, urls, titles)
    except Exception as e:
        warn(f"Expected: watcher failed ({type(e).__name__}: {e}); skipped.")
        eta_items = []
    eta_items = [it for it in eta_items if not minor_name_suspect(it["title"], blocklist)]
    res["new_items"].extend(eta_items)
    log(f"Expected: {len(eta_items)} new mention(s) of expected-to-act officials queued for verification.")
    res["status"] = f"{len(res['new_items'])} new flagged item(s) for editorial review (not published)"
    return res


def write_watch_queue(watch_res):
    items = (list(watch_res.get("queue_before") or []) + list(watch_res.get("new_items") or [])
             + list(watch_res.get("figure_candidates") or [])
             + list(watch_res.get("voice_candidates") or []))
    payload = {
        "note": "Unverified misinformation / fact-check / court-argument leads and public_figure_candidate / public_voice_candidate entries (regex hints only). Not published on the site until editorial review.",
        "updated_at": now_pt().isoformat(),
        "items": items,
    }
    atomic_write(WATCH_QUEUE, json.dumps(payload, ensure_ascii=False, indent=2) + "\n")


# --------------------------------------------------------------------------- 5. Public-figure candidate detection (hybrid watch)
# Free, regex-only: finds NEW public figures (titled officials / public figures) in the same
# feed items the watch already fetches, plus one extra Google News RSS query. Candidates are
# queued to scripts/watch_queue.json (type "public_figure_candidate") for the daily editorial
# routine to verify. Hints only; nothing here is published on the site.
FIGURE_QUERIES = (
    ("public_figures",
     NAME_Q + ' (senator OR assemblymember OR "assembly member" OR "council member" OR councilmember'
     ' OR congressman OR congresswoman OR governor OR mayor OR DA OR "district attorney"'
     ' OR "attorney general" OR lawmaker OR lawmakers OR legislator OR legislators)'),
)

# (canonical role, regex). Case-sensitive on purpose: titles are capitalised in headlines.
_FIG_ROLES = (
    ("District Attorney", r"District\s+Attorney"),
    ("Attorney General", r"Attorney\s+General"),
    ("Borough President", r"Borough\s+President"),
    ("Public Advocate", r"Public\s+Advocate"),
    ("Comptroller", r"Comptroller"),
    ("Assemblymember", r"Assembly\s?[Mm]ember|Assemblywoman|Assemblyman"),
    ("Council Member", r"Council\s?[Mm]ember|Councilwoman|Councilman"),
    ("Congress member", r"Congress(?:man|woman|member)"),
    ("Commissioner", r"Commissioner"),
    ("Supervisor", r"Supervisor"),
    ("Senator", r"Senator|Sen\."),
    ("Representative", r"Representative|Rep\."),
    ("Governor", r"Governor|Gov\."),
    ("Mayor", r"Mayor"),
    ("President", r"President"),
    ("DA", r"DA"),
)
_FIG_ROLE_RE = re.compile(
    r"(?<![\w.])(?i:" + "|".join(f"(?P<r{i}>{p})" for i, (_, p) in enumerate(_FIG_ROLES)) + r")"
    r"(?![\w])"
    # optional connector: ",", ":", "of <Place>", or a parenthetical like "(NY-6)"
    r"(?:\s*[,:]|\s+of(?:\s+(?:the\s+)?[A-Z][\w.'’-]+){1,4}|\s*\\([^)]{0,30}\\))?"
    r"\s+"
    # name: 1-4 capitalised tokens, allowing initials ("Stephen T. Chan") and particles
    r"(?P<name>[A-ZÀ-Þ][\w'’-]*(?:\s+(?:[A-Z]\.|[A-ZÀ-Þ][\w'’-]*|de|van|von|del|da)){0,3})"
)
_FIG_NAME_STOP = set("""announces announced announce says said say visits visited visit calls call called demands demand
finds found apologizes apologises apology skips skip offers offer agrees agree seeks seek convenes convene
condemns condemn statement statements office offices elect elected election race rally rallies press conference
letter letters bill bills signs signed orders ordered plans plan vows vowed urges urged responds response
reacts reacts reaction reacts reacts defends defend blames blame slams slam criticizes criticises hits blast blasts
fires fired names named picks picked chooses announces unveils unveils proposes propose introduces introduced
meeting meets met speaks spoke speech remarks addresses address tells told asks asked wants want will would has have
had is was are were to be in on at for of and or the a an new york nyc brooklyn manhattan queens bronx staten
island city county state senate assembly council house national guard department police nypd mta transit authority
court judge family jacky liang jie cai jiecai chef subway attack killing death murder funeral vigil trump
day foundation fund committee coalition association federation advocates community communities asian americans
american chinese came into since this over under amid after before during while against versus vs
about from with without his her their its our criticizes criticises rebukes tenure term era
administration campaign whether when where there here these those all who whose whom how""".split())
_FIG_ACTION = re.compile(r"\b(?:introduc\w*|bill|bills|legislat\w*|resolution|letter|letters|signs?|signed|"
                         r"orders?|ordered|directs?|directed|deploys?|deployed|visits?|visited|rally|rallies|"
                         r"march(?:es|ed)?|fund\w*|allocat\w*|hearing|passes|passed|approves?|approved|votes?|voted)\b", re.I)
_FIG_STATEMENT = re.compile(r"\b(?:calls?\s+(?:for|on)|call\s+for|demands?|demanded|statement|statements|says?|said|"
                            r"condemns?|condemned|urges?|urged|slams?|slammed|blasts?|blasts|critic\w*|speaks?|"
                            r"remarks|apolog\w*|responds?|reaction|mourn\w*|comments?)\b", re.I)
_FIG_TITLE_WORDS = set("""ny nyc n.y. us u.s. brooklyn kings county state sen senator rep representative
assemblymember assembly member council member councilmember councilwoman councilman gov governor mayor da
district attorney attorney general borough president public advocate comptroller congressman congresswoman
commissioner supervisor president city san francisco california new york""".split())


def _fig_clean_text(s):
    s = html.unescape(s or "")
    s = re.sub(r"<[^>]+>", " ", s)
    return re.sub(r"\s+", " ", html.unescape(s)).strip()


def parse_feed_items_with_summary(body):
    """Like parse_feed_items, but each tuple adds a 5th field: plain-text description/summary."""
    base = parse_feed_items(body)
    root = ET.fromstring(body.encode("utf-8") if isinstance(body, str) else body)
    summaries = []
    for el in root.iter():
        if el.tag.rsplit("}", 1)[-1] not in ("item", "entry"):
            continue
        summ = ""
        for ch in list(el):
            if ch.tag.rsplit("}", 1)[-1] in ("description", "summary", "content") and not summ:
                summ = _fig_clean_text("".join(ch.itertext()))
        summaries.append(summ)
    return [tuple(b) + (summaries[i] if i < len(summaries) else "",) for i, b in enumerate(base)]


def _fig_norm_name(s):
    s = unicodedata.normalize("NFKD", html.unescape(str(s or "")))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower()
    s = s.split(",")[0] if "," in s and len(s.split(",")[0].split()) >= 2 else s
    s = re.sub(r"[^a-z' -]+", " ", s.replace("\u2019", "'"))
    toks = [t.strip(".'-") for t in s.split()]
    return [t for t in toks if t and t not in _FIG_TITLE_WORDS and len(t) > 1]


def figure_known_names(d):
    """Normalised token lists of people/orgs already tracked in officials, hate-crime card, amplifiers."""
    raw = []
    for o in d.get("elected_officials") or []:
        if isinstance(o, dict) and o.get("name"):
            raw.append(o["name"])
    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                if k in ("who", "name") and isinstance(v, str):
                    raw.append(v)
                else:
                    walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    walk(d.get("hate_crime_question"))
    for a in d.get("amplifiers") or []:
        if isinstance(a, dict) and a.get("name"):
            raw.append(a["name"])
    return [_fig_norm_name(x) for x in raw if _fig_norm_name(x)]


def figure_is_known(name, known_lists):
    toks = _fig_norm_name(name)
    if not toks:
        return True
    for k in known_lists:
        if toks == k:
            return True
        # "Stephen T. Chan" vs "Stephen Chan"; surname-only headline ("Mayor Mamdani")
        if set(toks) <= set(k) or set(k) <= set(toks):
            if toks[-1] == k[-1] or len(toks) > 1 and set(toks) <= set(k):
                return True
        if len(toks) == 1 and toks[0] == k[-1]:
            return True
        if len(k) == 1 and k[0] == toks[-1]:
            return True
    return False


def extract_figures(text):
    """Return list of (name, role_guess) from title+name patterns in text."""
    out = []
    for m in _FIG_ROLE_RE.finditer(text or ""):
        role = next((_FIG_ROLES[i][0] for i in range(len(_FIG_ROLES)) if m.group(f"r{i}")), "")
        words = m.group("name").split()
        keep = []
        for w in words:
            wl = w.lower().strip("'’-.,")
            if wl in _FIG_NAME_STOP or (w.isupper() and len(w) > 1 and not w.endswith(".")):
                break
            keep.append(w.rstrip(",:;"))
        # drop trailing initials-only or particle
        while keep and keep[-1].lower() in ("de", "van", "von", "del", "da"):
            keep.pop()
        if not keep:
            continue
        keep[-1] = re.sub(r"['’]s$", "", keep[-1])
        name = " ".join(keep)
        if len(name) < 3 or not _fig_norm_name(name):
            continue
        out.append((name, role))
    return out


def figure_kind_hint(text):
    a, s = bool(_FIG_ACTION.search(text or "")), bool(_FIG_STATEMENT.search(text or ""))
    if a and not s:
        return "action"
    if s and not a:
        return "statement"
    if a and s:
        return "action" if _FIG_ACTION.search(text).start() < _FIG_STATEMENT.search(text).start() else "statement"
    return "unclear"


def detect_figures(d, items, baseline, queued):
    """items: list of (feed_label, (title, outlet, published, link, summary)).
    Returns (candidates, stats). Applies the watch cutoff, dataset/queue dedup and minor-name filter."""
    known = figure_known_names(d)
    queued_names = []
    for it in queued or []:
        if isinstance(it, dict) and it.get("type") == "public_figure_candidate" and it.get("name"):
            queued_names.append(_fig_norm_name(it["name"]))
    blocklist = load_blocklist()
    base_utc = parse_when(baseline)
    stats = {"scanned": 0, "old": 0, "known": 0, "queued_dup": 0, "minor": 0, "matches": 0}
    cands, batch = [], []
    detected = now_pt().isoformat()
    seen_items = set()
    for label, (title, outlet, published, link, summary) in items:
        key = (norm_title(title), norm_url(link))
        if key in seen_items:
            continue
        seen_items.add(key)
        stats["scanned"] += 1
        when = parse_when(published)
        if when is not None and base_utc is not None and when <= base_utc:
            stats["old"] += 1
            continue
        # Google News descriptions repeat the headline plus related links; keep only text beyond the title.
        summ = summary or ""
        # Google News descriptions usually just repeat the headline + outlet; only use extra text.
        rest = summ
        if summ and norm_title(summ).startswith(norm_title(title)[:40]):
            # drop the repeated headline and the outlet name that follows it
            rest = summ[len(title):].strip() if summ.startswith(title) else ""
            if outlet and rest.startswith(outlet):
                rest = rest[len(outlet):].strip()
        extra = rest if rest and (mentions_case(rest) or on_topic(rest)) else ""
        text = f"{title}. {extra}" if extra else title
        figs = extract_figures(text)
        if not figs:
            continue
        for name, role in figs:
            stats["matches"] += 1
            if figure_is_known(name, known):
                stats["known"] += 1
                continue
            if figure_is_known(name, queued_names) or any(figure_is_known(name, [b]) for b in batch):
                stats["queued_dup"] += 1
                continue
            if minor_name_suspect(title, blocklist) or minor_name_suspect(f"{name} {summ}", blocklist) \
                    or any(n.lower() in name.lower() for n in blocklist):
                stats["minor"] += 1
                continue
            batch.append(_fig_norm_name(name))
            cands.append({
                "type": "public_figure_candidate",
                "name": name,
                "role_guess": role,
                "kind_hint": figure_kind_hint(text),
                "headline": title,
                "source_name": outlet,
                "source_url": link,
                "published": published,
                "found_in": label,
                "detected_at": detected,
                "review_status": "pending_editorial_review",
            })
    return cands, stats


# --------------------------------------------------------------------------- 6. Public-voice candidate detection (repeated non-official names)
# Free, regex-only: finds full personal names (2-3 capitalised tokens) that appear in 2+ distinct
# case-related headlines from different outlets after the cutoff, excluding titled officials
# (handled by the figures detector). Queued as type "public_voice_candidate" for editorial review
# of a "Public Voices" section. Nothing here is published on the site.
_VOICE_TOKEN = r"[A-ZÀ-Þ][\w'’.-]*"
_VOICE_NAME_RE = re.compile(r"(?<![\w'’-])(" + _VOICE_TOKEN + r"(?:\s+" + _VOICE_TOKEN + r"){1,2})(?![\w-])")

# Small stoplist: places, organisations, generic headline phrases, victim/family references.
_VOICE_VERBS = set("""drop spewing posted emerge honor raises accuse accuses halted disappears goes face faces banned bans ban pulled pulls pull blocked blocks dropped drops sparked sparks
risks risks slammed slam slams brushes apologizes apologises apologize fears fear demands demand criticizes
criticises blasts blast wants calls call urges urge mourn mourns visits reacts react granted grants rejects
rejected denies denied walks walk gets offered offers offer says said tells told seeks sought skips skipped
announcing announced announces requested requests delays delayed hearing ruled rules finds found blames blamed
responds spoke speaks joined joins attend attends attending rally rallies marched marches gather gathers
sign signed signs petition petitions considering release released charged charges accused indicted shouting
flare stay stays kept moved moved """.split())

_VOICE_STOP_PHRASES = {
    "music platforms", "streaming platforms", "slow response", "model resident", "group home", "false allegations",
    "false claims", "huge spike", "each other", "spacex job", "deportation proceedings", "parody account",
    "jacky liang", "jie cai liang", "liang jie cai", "jacky jie cai", "jie cai", "liang jie", "jacky jie",
    "new york", "new york city", "york city", "fort hamilton", "sunset park", "brooklyn bridge",
    "long island", "staten island", "san francisco", "los angeles", "bay area", "city hall",
    "chinatown", "family court", "supreme court", "national guard", "white house", "asian american",
    "asian americans", "asian american leaders", "chinese americans", "chinese american", "fact check",
    "fake video", "teen suspect", "teen suspects", "times square", "union square", "foley square",
    "hong kong", "south china", "north america", "united states", "district attorney", "attorney general",
    "public advocate", "borough president", "council member", "social media", "meet press",
}
_VOICE_STOP_TOKENS = set("""music platforms streaming platform allegations claims spike response resident home evidence witnesses sympathy eyebrows petition signatures job scholarship college proceedings account than more remark raises him them other emotionless completely thug fallout tirade vile nasty cant wait sony hall spacex a an the of to in on for at by with from as and or is are was were be been after over about
into its his her their that this who whom which what how why it he she they we you i us our not did does do
new york nyc brooklyn manhattan queens bronx china chinese national day family court supreme subway chef slain
killed death dies died murder attack attacked beating immigrant rally rallies vigil march protesters supporters
suspect suspects teen teens teenager judge prosecutors prosecution police nypd mta mayor governor senator
congressman lawmakers lawmaker officials official council assembly state city county case killing homicide
funeral fundraiser gofundme video shows saying said says fact check fake news post posts remarks racist rant
show concert gig postponed canceled cancelled backlash outrage justice demand demands community communities
american americans asian park bridge hamilton sunset fort island francisco angeles bay area hall square
street avenue station platform train trains transit safety crime crimes laws albany washington california
boston houston chicago philadelphia toronto london canada taiwan beijing embassy press times post daily news
tribune journal herald chronicle globe guardian cnn nbc abc cbs fox yahoo deadline gothamist nypost
january february march april may june july august september october november december monday tuesday
wednesday thursday friday saturday sunday first second third one two three lost star actor actress rapper
singer comedian host tv film movie celebrity celebrities donald trump president administration federal
parents minor minors boy girl child children son daughter wife mother father cousin attorney lawyer
attorneys lawyers defense defence release detention hearing charges charged accused indicted murder
against amid following follow live watch update updates explained opinion editorial analysis exclusive
breaking report reports reported column podcast interview statement statements demand demanded change
performative politician political politics party democrats republicans democrat republican woke left right
""".split())


def _voice_norm_tokens(name):
    s = unicodedata.normalize("NFKD", html.unescape(str(name or "")))
    s = "".join(c for c in s if not unicodedata.combining(c)).lower().replace("\u2019", "'")
    s = re.sub(r"'s?\b", "", s)          # possessives: banks' / liang's
    s = re.sub(r"[^a-z. -]+", " ", s)
    return [t.strip(".-") for t in s.split() if t.strip(".-")]


def _voice_outlet_tokens(outlets):
    toks = set()
    for o in outlets:
        for t in _voice_norm_tokens(o):
            if len(t) > 2:
                toks.add(t)
    return toks


def extract_voice_names(headline, outlet_tokens=frozenset()):
    """Return cleaned 2-3 token personal-name candidates from a headline.

    Capitalised runs are split at non-name words (stop tokens, outlets, verbs); each remaining
    segment of 2-3 tokens is a candidate. Middle initials ("Stephen A. Smith") are kept."""
    out = []
    text = html.unescape(headline or "").replace("\u2019", "'")
    initial = re.compile(r"^[A-Z]\.$")

    def norm1(w):
        wl = _voice_norm_tokens(w)
        return wl[0] if wl else ""

    def bad(w):
        if initial.match(w) or re.fullmatch(r"[A-Z]", w):
            return False
        t = norm1(w)
        if not t or t in _VOICE_STOP_TOKENS or t in _VOICE_VERBS or t in outlet_tokens:
            return True
        if w.isupper() and len(w) > 1:
            return True
        return False

    for run in re.finditer(r"(?<![\w'’-])" + _VOICE_TOKEN + r"(?:\s+" + _VOICE_TOKEN + r")+(?![\w-])", text):
        words = [w.strip(",;:!?“”" + chr(34)) for w in run.group(0).split()]
        words = [w[:-2] if re.search(r"'s$", w) else (w[:-1] if w.endswith("'") else w) for w in words]
        segments, cur = [], []
        for w in words:
            w2 = w.rstrip(".") if not initial.match(w) else w
            if bad(w2):
                if cur:
                    segments.append(cur)
                cur = []
            else:
                cur.append(w2)
        if cur:
            segments.append(cur)
        for seg in segments:
            while seg and initial.match(seg[0]):
                seg = seg[1:]
            while seg and initial.match(seg[-1]):
                seg = seg[:-1]
            if not (2 <= len(seg) <= 3):
                continue
            name = " ".join(seg)
            nt = _voice_norm_tokens(name)
            if " ".join(nt) in _VOICE_STOP_PHRASES or any(t in ("liang", "jacky", "jiecai") for t in nt):
                continue
            if name not in out:
                out.append(name)
    return out


def _voice_same_person(a, b):
    """Same full name, or same first+last with middle name/initial differing, or surname-only."""
    if not a or not b:
        return False
    if a == b:
        return True
    if len(a) == 1 or len(b) == 1:
        return a[-1] == b[-1]
    return a[0] == b[0] and a[-1] == b[-1]


def voice_known_names(d):
    known = [k for k in figure_known_names(d)]
    pv = d.get("public_voices")
    if isinstance(pv, dict):
        pv = pv.get("voices") or pv.get("items") or pv.get("entries") or list(pv.values())
    for v in pv if isinstance(pv, list) else []:
        if isinstance(v, dict) and v.get("name"):
            n = _voice_norm_tokens(v["name"])
            if n:
                known.append(n)
        elif isinstance(v, str):
            known.append(_voice_norm_tokens(v))
    return known


def detect_voices(d, items, baseline, queued):
    """items: list of (feed_label, (title, outlet, published, link, summary)). Returns (candidates, stats)."""
    known = voice_known_names(d)
    queued_names = [_voice_norm_tokens(it["name"]) for it in (queued or [])
                    if isinstance(it, dict) and it.get("name")
                    and it.get("type") in ("public_voice_candidate", "public_figure_candidate")]
    blocklist = load_blocklist()
    base_utc = parse_when(baseline)
    stats = {"scanned": 0, "old": 0, "names": 0, "single": 0, "titled": 0, "known": 0,
             "queued_dup": 0, "minor": 0}
    outlet_tokens = _voice_outlet_tokens({it[1][1] for it in items if isinstance(it, tuple)})
    groups = []   # each: {"toks": [...], "name": str, "hits": [(title, outlet, published, link)]}
    seen_items = set()
    for label, (title, outlet, published, link, summary) in items:
        key = norm_title(title)
        if key in seen_items:
            continue
        seen_items.add(key)
        stats["scanned"] += 1
        when = parse_when(published)
        if when is None or (base_utc is not None and when <= base_utc):
            stats["old"] += 1
            continue
        titled = {_voice_norm_tokens(n)[-1] for n, _ in extract_figures(title) if _voice_norm_tokens(n)}
        for name in extract_voice_names(title, outlet_tokens):
            toks = _voice_norm_tokens(name)
            if not toks:
                continue
            g = next((g for g in groups if _voice_same_person(toks, g["toks"]) and len(toks) > 1), None)
            if g is None:
                g = {"toks": toks, "name": name, "hits": [], "titled": False, "minor": False}
                groups.append(g)
            elif len(toks) > len(g["toks"]):
                g["toks"], g["name"] = toks, name   # prefer the fullest form ("Daniel Dae Kim")
            if toks[-1] in titled:
                g["titled"] = True
            if minor_name_suspect(title, blocklist) or any(n.lower() in name.lower() for n in blocklist):
                g["minor"] = True
            if all(norm_title(title) != norm_title(h[0]) for h in g["hits"]):
                g["hits"].append((title, outlet, published, link, when))
    stats["names"] = len(groups)
    cands, batch = [], []
    detected = now_pt().isoformat()
    for g in groups:
        hits = sorted(g["hits"], key=lambda h: h[4])
        outlets = {(h[1] or "").strip().lower() for h in hits}
        if len(hits) < 2 or len(outlets) < 2:
            stats["single"] += 1
            continue
        if g["titled"]:
            stats["titled"] += 1
            continue
        if any(_voice_same_person(g["toks"], k) for k in known):
            stats["known"] += 1
            continue
        if any(_voice_same_person(g["toks"], q) for q in queued_names + batch):
            stats["queued_dup"] += 1
            continue
        if g["minor"]:
            stats["minor"] += 1
            continue
        batch.append(g["toks"])
        first = hits[0]
        cands.append({
            "type": "public_voice_candidate",
            "name": g["name"],
            "headlines": [h[0] for h in hits[:3]],
            "source_name": first[1],
            "source_url": first[3],
            "published": first[2],
            "distinct_headlines": len(hits),
            "distinct_sources": len(outlets),
            "detected_at": detected,
            "review_status": "pending",
        })
    return cands, stats


# --------------------------------------------------------------------------- validation / IO
def key_paths(o, p=""):
    out = set()
    if isinstance(o, dict):
        for k, v in o.items():
            out.add(p + "." + k)
            out |= key_paths(v, p + "." + k)
    elif isinstance(o, list):
        for v in o:
            out |= key_paths(v, p + "[]")
    return out


def embed_json(d):
    # identical escaping to i18n-src/build_v22.py so index.html stays byte-compatible
    return json.dumps(d, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def atomic_write(path, text):
    folder = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(dir=folder, prefix=".tmp-", suffix=".part")
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except Exception:
        if os.path.exists(tmp):
            os.unlink(tmp)
        raise



def mt_step(root, news_res, write):
    """v3.13: machine-translate new/untranslated news text into translations.json
    (zero tokens, no API key). Never raises; failures leave English headlines."""
    mt_texts = []
    for n in (news_res.get("added") or []):
        if isinstance(n, dict) and n.get("headline"):
            mt_texts.append(n["headline"])
    try:
        sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
        import mt_translate
        if not write:
            # dry-run: the dataset on disk does not include newly added items yet
            pass
        mt_texts += mt_translate.untranslated_feed_texts(root)
        if not mt_texts:
            return False
        st = mt_translate.fill_translations(root, mt_texts, write=write)
        log("MT: " + json.dumps(st, ensure_ascii=False) + ("" if write else " (dry-run: translations.json not written)"))
        return bool(st.get("changed"))
    except Exception as e:
        warn(f"MT: translation step failed ({type(e).__name__}: {e}); headlines stay English until translated.")
        return False


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    g = ap.add_mutually_exclusive_group()
    g.add_argument("--dry-run", action="store_true", help="report only; never write (default)")
    g.add_argument("--write", action="store_true", help="write dataset.json and rebuild index.html if changed")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    help="site directory containing dataset.json, template.html, index.html")
    ap.add_argument("--max-news", type=int, default=5)
    ap.add_argument("--skip-gofundme", action="store_true")
    ap.add_argument("--skip-news", action="store_true")
    ap.add_argument("--skip-bills", action="store_true")
    ap.add_argument("--skip-watch", action="store_true")
    ap.add_argument("--skip-voices", action="store_true",
                    help="skip repeated-name public-voice candidate detection (runs inside the watch step)")
    ap.add_argument("--skip-figures", action="store_true",
                    help="skip public-figure candidate detection (runs inside the watch step)")
    ap.add_argument("--timeout", type=int, default=25)
    a = ap.parse_args()
    write = bool(a.write)
    root = a.root
    p_data, p_tmpl, p_index = (os.path.join(root, n) for n in ("dataset.json", "template.html", "index.html"))

    log(f"auto_refresh: mode={'WRITE' if write else 'DRY-RUN'} root={root}")
    try:
        with open(p_data, encoding="utf-8") as f:
            original = json.load(f)
        with open(p_tmpl, encoding="utf-8") as f:
            template = f.read()
    except Exception as e:
        print(f"ERROR: cannot read inputs: {e}")
        return 1
    if template.count("@@DATA@@") != 1:
        print(f"ERROR: template.html must contain exactly one @@DATA@@ token (found {template.count('@@DATA@@')}).")
        return 1

    d = copy.deepcopy(original)
    baseline = original.get("last_updated") or (original.get("meta") or {}).get("last_updated")
    results = {}
    checks = (("gofundme", a.skip_gofundme, lambda: check_gofundme(d, a.timeout)),
              ("news", a.skip_news, lambda: check_news(d, a.timeout, max(0, a.max_news), baseline)),
              ("bills", a.skip_bills, lambda: check_bills(d, a.timeout)),
              ("watch", a.skip_watch, lambda: check_watch(d, a.timeout, baseline, a.skip_figures, write, a.skip_voices)))
    for name, skip, fn in checks:
        if skip:
            continue
        try:
            results[name] = fn()
        except Exception as e:
            warn(f"{name} check crashed: {type(e).__name__}: {e}; skipping.")

    changed = [k for k, r in results.items() if r.get("changed")]
    log("Summary: " + "; ".join(f"{k}: {r.get('status')}" for k, r in results.items()))
    news_res = results.get("news") or {}
    watch_res = results.get("watch") or {}
    cutoff_changed = False
    if news_res.get("next_cutoff") and isinstance(d.get("meta"), dict):
        if d["meta"].get("news_rss_cutoff") != news_res["next_cutoff"]:
            d["meta"]["news_rss_cutoff"] = news_res["next_cutoff"]
            cutoff_changed = True
            log(f"News: cursor news_rss_cutoff -> {news_res['next_cutoff']}"
                + (" (held headlines kept eligible)" if len(news_res.get('added') or []) < news_res.get('candidates', 0) else ""))

    fig_new = len(watch_res.get("figure_candidates") or [])
    voice_new = len(watch_res.get("voice_candidates") or [])
    queue_new = bool(watch_res.get("new_items")) or bool(fig_new) or bool(voice_new)
    qdesc = f"{len(watch_res.get('new_items') or [])} watch item(s) + {fig_new} public-figure candidate(s) + {voice_new} public-voice candidate(s)"
    if not changed and not cutoff_changed:
        log("No real data changes. dataset.json / index.html left untouched.")
        if mt_step(root, news_res, write) and write:
            try:
                import subprocess
                subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_index.py")], check=True, cwd=root)
                log("WRITE: rebuilt index.html with new machine translations.")
            except Exception as e:
                warn(f"build_index.py failed ({type(e).__name__}: {e}).")
        if queue_new and write:
            write_watch_queue(watch_res)
            log(f"WRITE: appended {qdesc} to scripts/watch_queue.json (not published).")
        elif queue_new:
            log(f"DRY-RUN: would append {qdesc} to scripts/watch_queue.json; no files were modified.")
        return 0
    if cutoff_changed and "news" not in changed:
        changed.append("news_cursor")

    t = now_pt()
    d["last_updated"] = t.isoformat()
    if isinstance(d.get("meta"), dict):
        if "last_updated" in d["meta"]:
            d["meta"]["last_updated"] = t.isoformat()
        if "last_updated_display" in d["meta"]:
            d["meta"]["last_updated_display"] = display_pt(t)

    lost = key_paths(original) - key_paths(d)
    if lost:
        print(f"ERROR: refusing to write; keys would be lost: {sorted(lost)[:20]}")
        return 1
    for k, v in original.items():
        if isinstance(v, list) and isinstance(d.get(k), list) and len(d[k]) < len(v):
            print(f"ERROR: refusing to write; {k} shrank.")
            return 1
    out = json.dumps(d, ensure_ascii=False, indent=2)
    try:
        rt = json.loads(out)
        assert rt == d
    except Exception as e:
        print(f"ERROR: JSON round-trip validation failed: {e}")
        return 1
    mt_step(root, news_res, write)
    new_index = template.replace("@@DATA@@", embed_json(rt))
    m = re.search(r'<script id="case-data" type="application/json">(.*?)</script>', new_index, re.S)
    if not m or json.loads(m.group(1)) != d:
        print("ERROR: rebuilt index.html embedded data failed validation.")
        return 1

    log(f"Changed sections: {', '.join(changed)}. New last_updated {t.isoformat()} ({display_pt(t)}).")
    if not write:
        log("DRY-RUN: would write dataset.json and rebuild index.html, but no files were modified.")
        if queue_new:
            log(f"DRY-RUN: would append {qdesc} to scripts/watch_queue.json; no files were modified.")
        return 0
    atomic_write(p_data, out)
    atomic_write(p_index, new_index)
    log("WRITE: dataset.json updated and index.html rebuilt from template.html.")
    try:
        import subprocess
        subprocess.run([sys.executable, os.path.join(os.path.dirname(os.path.abspath(__file__)), "build_index.py")], check=True, cwd=root)
    except Exception as e:
        warn(f"build_index.py after refresh failed ({type(e).__name__}: {e}); run it manually.")
    if queue_new:
        write_watch_queue(watch_res)
        log(f"WRITE: appended {qdesc} to scripts/watch_queue.json (not published).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

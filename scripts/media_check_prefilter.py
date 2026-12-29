#!/usr/bin/env python3
"""
media_check_prefilter.py - zero-AI pre-filter and compact packet builder for Media Check.

Python 3 stdlib only (safe to run inside the free 6-hour GitHub Action).

Pipeline (no AI tokens anywhere in this file):
  1. Ground truth : scripts/ground_truth_facts.json, a ~2 KB digest generated deterministically
                    from dataset.json (defendants, courts, charges, DA Dec 14 sequence, hate-crime
                    status, bills, verified fund figures). The AI reviewer reads this instead of
                    dataset.json.
  2. Discovery    : candidate URLs = newly auto-published news + review-queue items from
                    auto_refresh.py + Bing News RSS (direct publisher URLs, works when Google News
                    links cannot be resolved). Links already checked (scripts/media_check_seen.json),
                    already carded (fact_check_rebuttals) or on the link-audit minor list are skipped.
  3. HTTP gate    : fetch with timeout; HTTP != 200 (403 paywall, 404, timeout) is dropped.
  4. Privacy gate : a page that prints a blocklisted minor name, or the home state of the
                    15-year-old accused, is never stored or linked (outlet + reason only).
  5. Rules        : strip boilerplate, then classify:
                      tier1_framing_alert  probable framing problem / factual error
                      tier2_new_claim      new $ figure, campaign, fund, bill, ruling, official statement
                      tier3_skip           routine / accurate repeat coverage (skipped_clean)
  6. Packet       : Tier 1/2 only -> scripts/media_check_candidates.json with a compact packet
                    (title, lead, claim sentences, ground-truth refs, audit excerpt).

CLI:
  python3 scripts/media_check_prefilter.py --rebuild-ground-truth [--write]
  python3 scripts/media_check_prefilter.py --check-urls URL [URL ...] [--offline-dir DIR]
  python3 scripts/media_check_prefilter.py --discover [--write]        (Bing News RSS discovery)
  python3 scripts/media_check_prefilter.py --status                   (pending counts)
  python3 scripts/media_check_prefilter.py --mark-reviewed URL [...]  (after editorial review)
  python3 scripts/media_check_prefilter.py --benchmark [--offline-dir DIR] [--out FILE]
"""
import argparse
import datetime as dt
import difflib
import gzip
import hashlib
import html
import json
import os
import re
import sys
import time
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
      "(KHTML, like Gecko) Chrome/131.0 Safari/537.36")
VERSION = "1.0"

GT_PATH = os.path.join(HERE, "ground_truth_facts.json")
SEEN_PATH = os.path.join(HERE, "media_check_seen.json")
CAND_PATH = os.path.join(HERE, "media_check_candidates.json")

# Home state of the 15-year-old accused must not appear in visible site text (link_minor_check.py).
# Candidate packets are committed, so pages that print it are withheld rather than stored.
STATE_TERMS = tuple(w[::-1] for w in ("tucitcennoc", "drofmats"))  # reversed: the script does not spell the withheld terms

MAX_FETCH_PER_RUN = 25
MAX_PENDING = 30
MAX_DEFERRED = 60
PACKET_MAX_BYTES = 3200


def now_iso():
    try:
        from zoneinfo import ZoneInfo
        return dt.datetime.now(ZoneInfo("America/Los_Angeles")).replace(microsecond=0).isoformat()
    except Exception:
        return dt.datetime.now().replace(microsecond=0).isoformat()


def log(msg):
    print(msg, flush=True)


def read_json(path, default):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f)
    except Exception:
        return default


def write_json(path, obj):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf-8") as f:
        if os.path.basename(path) == "ground_truth_facts.json":
            json.dump(obj, f, ensure_ascii=False, separators=(",", ":"))
        else:
            json.dump(obj, f, ensure_ascii=False, indent=1)
        f.write("\n")
    os.replace(tmp, path)


def norm_url(u):
    u = (u or "").strip()
    if not u:
        return ""
    p = urllib.parse.urlsplit(u)
    host = p.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    q = [(k, v) for k, v in urllib.parse.parse_qsl(p.query) if not k.lower().startswith("utm")]
    path = p.path.rstrip("/")
    return urllib.parse.urlunsplit(("https", host, path, urllib.parse.urlencode(q), ""))


def host_of(u):
    h = urllib.parse.urlsplit(u or "").netloc.lower()
    return h[4:] if h.startswith("www.") else h


def norm_text(s):
    s = html.unescape(s or "")
    s = unicodedata.normalize("NFKC", s)
    s = (s.replace("\u2019", "'").replace("\u2018", "'").replace("\u201c", '"').replace("\u201d", '"')
          .replace("\u2014", " - ").replace("\u2013", "-").replace("\u00a0", " "))
    return re.sub(r"\s+", " ", s).strip()


# --------------------------------------------------------------------------- privacy
_MASKER = [None]


def masker():
    if _MASKER[0] is None:
        try:
            sys.path.insert(0, HERE)
            import news_guard
            block, adult = news_guard.load_name_lists(ROOT)
            cfg = news_guard.load_allowlist(ROOT)
            _MASKER[0] = news_guard.Masker(block, adult, cfg.get("mask_surname_exempt", [])) if block else False
        except Exception:
            _MASKER[0] = False
    return _MASKER[0] or None


def has_minor_name(text):
    m = masker()
    return bool(m and text and m.has_name(text))


def scrub(text):
    m = masker()
    if m and text:
        try:
            return m.scrub(text)[0]
        except Exception:
            return text
    return text


def has_state(text):
    t = (text or "").lower()
    return any(s in t for s in STATE_TERMS)


def is_amny(url=None, outlet=None, *more_urls):
    """Owner instruction: amny.com articles are never dropped or withheld by the minor-name / link-audit
    gates below. Stored snippet/headline text is still scrubbed, and an amNY URL whose slug prints a
    blocklisted name is stored only as a hash, so no minor's name is written to repo files."""
    o = re.sub(r"\s+", " ", (outlet or "").strip().lower())
    if o in AMNY_OUTLET_NAMES or "amny" in o:
        return True
    for u in (url,) + more_urls:
        if is_amny_host(u):
            return True
    return False


AMNY_OUTLET_NAMES = {"amny", "amny metro", "amnewyork", "am new york"}


def is_amny_host(u):
    """Strict host match on the parsed hostname: amny.com or any subdomain."""
    u = (u or "").strip()
    try:
        host = urllib.parse.urlparse(u).hostname
        if not host and u and "://" not in u:
            host = urllib.parse.urlparse("//" + u).hostname
    except ValueError:
        return False
    host = (host or "").lower().rstrip(".")
    return host == "amny.com" or host.endswith(".amny.com")


def url_slug_named(url):
    return has_minor_name(urllib.parse.unquote(url or "").replace('-', ' ').replace('_', ' '))


def url_key(nu):
    return "sha1:" + hashlib.sha1(nu.encode()).hexdigest()[:16]


_AUDIT = [None]


def audit_flagged():
    """URLs the link audit flagged for naming Family Court minors (optional local file; absent in CI)."""
    if _AUDIT[0] is None:
        flagged = set()
        for p in (os.environ.get("JL_LINK_AUDIT", ""), "/workspace/jl-link-audit.json",
                  os.path.join(ROOT, "link_audit.json")):
            if p and os.path.exists(p):
                for r in read_json(p, []):
                    if isinstance(r, dict) and (r.get("family_court_minor_hits") or 0) > 0:
                        flagged.add(norm_url(r.get("url")))
                break
        _AUDIT[0] = flagged
    return _AUDIT[0]


# --------------------------------------------------------------------------- HTTP
def fetch(url, timeout=15):
    """Return (status, text, final_url). status is None on network failure / timeout."""
    headers = {"User-Agent": UA, "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
               "Accept-Language": "en-US,en;q=0.9", "Accept-Encoding": "gzip"}
    try:
        req = urllib.request.Request(url, headers=headers)
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read(4_000_000)
            if r.headers.get("Content-Encoding") == "gzip":
                raw = gzip.decompress(raw)
            cs = r.headers.get_content_charset() or "utf-8"
            return r.status, raw.decode(cs, errors="replace"), r.geturl()
    except urllib.error.HTTPError as e:
        return e.code, "", url
    except Exception as e:
        return None, type(e).__name__, url


# --------------------------------------------------------------------------- extraction
_SKIP = {"script", "style", "noscript", "svg", "nav", "footer", "header", "aside", "form", "button",
         "iframe", "figcaption", "select", "textarea"}
_JUNK = re.compile(r"(sign up|subscribe|newsletter|all rights reserved|cookie|advertisement|click here|"
                   r"follow us|read more:|related:|download the app|terms of (use|service)|privacy policy|"
                   r"this material may not be published|reproduction in any form)", re.I)


class _P(HTMLParser):
    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.skip = 0
        self.inp = 0
        self.buf = []
        self.paras = []
        self.meta = {}
        self.title = ""
        self.intitle = False
        self.ld = []
        self.inld = False
        self.ldbuf = []
        self.canon = ""

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        if tag == "meta":
            k = (a.get("property") or a.get("name") or "").lower()
            if k in ("og:title", "twitter:title", "og:description", "description", "article:published_time",
                     "og:site_name", "og:url") and a.get("content"):
                self.meta.setdefault(k, a["content"])
        if tag == "link" and (a.get("rel") or "").lower() == "canonical" and a.get("href"):
            self.canon = a["href"]
        if tag == "script" and "ld+json" in (a.get("type") or ""):
            self.inld = True
            self.ldbuf = []
        if tag in _SKIP:
            self.skip += 1
        if tag == "title":
            self.intitle = True
        if tag in ("p", "h2") and self.skip == 0:
            self.inp += 1
            self.buf = []

    def handle_endtag(self, tag):
        if tag == "script" and self.inld:
            self.inld = False
            self.ld.append("".join(self.ldbuf))
        if tag in _SKIP and self.skip:
            self.skip -= 1
        if tag == "title":
            self.intitle = False
        if tag in ("p", "h2") and self.inp:
            self.inp -= 1
            t = norm_text(" ".join(self.buf))
            if t:
                self.paras.append(t)
            self.buf = []

    def handle_data(self, d):
        if self.inld:
            self.ldbuf.append(d)
            return
        if self.intitle:
            self.title += d
        if self.inp and not self.skip:
            self.buf.append(d)


def _ld_walk(lds):
    bodies, heads, dates = [], [], []

    def walk(o):
        if isinstance(o, dict):
            if isinstance(o.get("articleBody"), str):
                bodies.append(o["articleBody"])
            if isinstance(o.get("headline"), str):
                heads.append(o["headline"])
            if isinstance(o.get("datePublished"), str):
                dates.append(o["datePublished"])
            for v in o.values():
                walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
    for x in lds:
        try:
            walk(json.loads(x.strip()))
        except Exception:
            pass
    return bodies, heads, dates


def split_sentences(paras):
    out = []
    for p in paras:
        for s in re.split(r"(?<=[.!?\"'])\s+(?=[\"'(\[A-Z0-9$])", p):
            s = s.strip()
            if len(s) > 15:
                out.append(s)
    return out


def extract(page):
    """Return dict(title, paras, sentences, published, site, canonical, description, words)."""
    p = _P()
    try:
        p.feed(page or "")
    except Exception:
        pass
    bodies, heads, dates = _ld_walk(p.ld)
    paras = [t for t in p.paras if len(t) >= 40 and not _JUNK.search(t)]
    if bodies:
        body = max(bodies, key=len)
        ld_paras = [norm_text(x) for x in re.split(r"\n+", body)]
        ld_paras = [x for x in ld_paras if len(x) >= 40 and not _JUNK.search(x)]
        if len(ld_paras) <= 1 and ld_paras:
            # one long block: regroup sentences into ~paragraph-sized chunks
            ss = split_sentences(ld_paras)
            ld_paras = [" ".join(ss[i:i + 3]) for i in range(0, len(ss), 3)]
        if sum(map(len, ld_paras)) > 0.6 * sum(map(len, paras)) or len(paras) < 3:
            paras = ld_paras or paras
    # de-duplicate repeated paragraphs (related-article rails often repeat)
    seen, uniq = set(), []
    for t in paras:
        k = t[:120].lower()
        if k not in seen:
            seen.add(k)
            uniq.append(t)
    paras = uniq
    title = p.meta.get("og:title") or (heads[0] if heads else "") or p.title
    title = norm_text(title)
    title = re.sub(r"\s+[|\-]\s+(Fox News Video|FOX 5 New York|[^|\-]{0,30}(News|Times|Post))$", "", title) \
        if title.count("|") == 1 and len(title) > 60 else title
    published = p.meta.get("article:published_time") or (dates[0] if dates else "")
    desc = norm_text(p.meta.get("og:description") or p.meta.get("description") or "")
    sents = split_sentences(paras)
    return {"title": title, "paras": paras, "sentences": sents, "published": published[:25],
            "site": norm_text(p.meta.get("og:site_name") or ""), "canonical": p.canon,
            "description": desc, "words": sum(len(t.split()) for t in paras)}


# --------------------------------------------------------------------------- ground truth
DA_DEC14 = "https://www.brooklynda.org/2026/12/14/brooklyn-teenager-to-be-prosecuted-as-an-adult-for-murder-and-other-charges-in-fatal-beating-of-subway-passenger/"


def _src_url(o):
    for s in (o or {}).get("sources") or []:
        if isinstance(s, dict) and s.get("source_url"):
            return s["source_url"]
    return ""


def _walk_urls(o, out):
    if isinstance(o, dict):
        for k, v in o.items():
            if isinstance(v, str) and v.startswith("http") and ("url" in k or k == "link"):
                out.add(norm_url(v))
            else:
                _walk_urls(v, out)
    elif isinstance(o, list):
        for v in o:
            _walk_urls(v, out)


def build_ground_truth(d):
    jp = d.get("judicial_proceedings") or {}
    defs = []
    for x in jp.get("defendants") or []:
        label = x.get("defendant", "")
        age = 17 if "Gaddist" in label else (13 if "13-year-old" in label else (15 if "15-year-old" in label else None))
        court = x.get("court", "")
        court_short = "adult court (Kings Supreme Ct, Youth Part)" if "adult" in court.lower() \
            else ("Family Court" if "family" in court.lower() else court)
        item = {"who": "Naizaya Gaddist, 17" if age == 17 else f"the {age}-year-old accused"
                + (" (12 at the time of the attack)" if age == 13 else ""),
                "court": court_short,
                "charges": "; ".join(c.replace(" in the second degree", " 2nd deg.").replace(" in the first degree", " 1st deg.")
                                      .replace(" in the third degree", " 3rd deg.").replace("all misdemeanors; original attempted-murder charge dropped", "misdemeanors") for c in (x.get("charges") or []))}
        st = x.get("status", "")
        if age == 17:
            item["status"] = "Indicted Dec 7; pleaded not guilty Dec 14; kept in adult court; no bail; next Feb 8, 2027."
        elif age == 13:
            item["status"] = "Cannot be tried as an adult; kept in non-secure facility Dec 17; next Jan 11, 2027."
        elif age == 15:
            item["status"] = "Released Dec 17 to her mother over prosecutors' objection; next Jan 11, 2027."
        defs.append(item)
    hc = d.get("hate_crime_question") or {}
    bills = d.get("bills_introduced") or {}
    ff = d.get("family_fundraiser") or {}
    gt = {
        "_about": "Verified baseline for Media Check, auto-built from dataset.json.",
        "incident": {"date": "2026-11-25", "place": "D train, Fort Hamilton Pkwy station, Brooklyn",
                     "victim": "Liang 'Jacky' Jie Cai, 42, Brooklyn chef", "died": "2026-12-04",
                     "medical_examiner": "homicide, blunt force trauma to the head"},
        "charged_count": len(defs),
        "defendants": defs,
        "da_dec14_release": {
            "url": DA_DEC14,
            "sequence": "DA: the 17-year-old and another accosted Liang unprovoked; he kicked toward the assailant and was surrounded; he pushed past them and ran off the train at Fort Hamilton; the 17-year-old was allegedly first to chase him; both punched and stomped his head, even after he lay motionless (~15 s).",

            "fatal_blow": "DA: both punched and stomped him; a judge said it is not yet clear whose strikes killed Liang; 'youngest landed the fatal blow' was a defense argument."
        },
        "hate_crime_status": hc.get("status", ""),
        "hate_crime_rule": "OK: 'not charged as / not deemed a hate crime', 'no evidence so far / at this time'. Misleading: flat 'not a hate crime' or 'no evidence' without a time qualifier.",
        "official_positions": ["DA Gonzalez (Dec 7): evidence not sufficient to show bias; open to hate-crime charges if evidence emerges; not ruling it out.",
                               "Mayor Mamdani (Dec 13, Meet the Press): 'no evidence' so far of specific hate animus.",
                               "Family attorney Jennifer Wu (Dec 8): agrees no evidence of a hate crime based on what is known."],
        "prior_arrests_17yo": {"count": 7, "basis": "CBS News (Dec 9) itemized sealed records: seven prior arrests."},
        "bills": [f"{b.get('bill')} ({(b.get('sponsor') or '').split(' (')[0]}): " + cap_words((b.get("status") or "").split(";")[0], 10)
                  for b in bills.get("bills") or []],
        "bills_note": "Lanza announced a separate 'Jacky's Law' Dec 16; no bill number in official records yet.",
        "fundraiser": {"platform": "GoFundMe", "total_usd": (ff.get("total") or {}).get("value"),
                       "donations": (ff.get("donations") or {}).get("value"), "as_of": (ff.get("as_of") or "")[:10]},
        "other_funds": [],
        "known_figures_usd": [],
    }
    # other verified funds / campaigns already recorded anywhere in dataset (small scan)
    blob = json.dumps(d, ensure_ascii=False)
    for label, pat in (("TAAF Asian American Safety Fund", r"\$25\s?(?:million|M)\b"),
                       ("NYC Anti-Hate campaign", r"\$2\s?(?:million|M)\b[^.]{0,80}Anti-Hate|Anti-Hate[^.]{0,80}\$2\s?(?:million|M)\b")):
        if re.search(pat, blob, re.I):
            gt["other_funds"].append(label)
    figs = set()
    for m in re.finditer(r"\$\s?(\d+(?:\.\d+)?)\s?(million|M\b|billion)", blob):
        v = float(m.group(1)) * (1e9 if m.group(2).lower().startswith("b") else 1e6)
        if v >= 1_000_000:
            figs.add(int(v))
    for m in re.finditer(r"\$\s?(\d{1,3}(?:,\d{3})+)", blob):
        v = int(m.group(1).replace(",", ""))
        if v >= 1_000_000:
            figs.add(v)
    if gt["fundraiser"]["total_usd"]:
        figs.add(int(gt["fundraiser"]["total_usd"]))
    kept = []  # collapse running GoFundMe totals into one value per ~3% band
    for v in sorted(figs):
        if not kept or v > kept[-1] * 1.03:
            kept.append(v)
    gt["known_figures_usd"] = kept
    return gt


def load_ground_truth(d=None):
    gt = read_json(GT_PATH, None)
    if gt is None and d is not None:
        gt = build_ground_truth(d)
    return gt or {}


# --------------------------------------------------------------------------- rules
NUMW = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7, "eight": 8, "nine": 9,
        "ten": 10, "eleven": 11, "twelve": 12}
CASE_TERMS = re.compile(r"liang|jacky|jie cai|subway|chef|gaddist|train|brooklyn", re.I)

R_HC_CLAIM = re.compile(r"\b(?:no|not|zero)\s+(?:\w+\s+){0,2}evidence\b[^.]{0,90}\bhate[- ]crime|"
                        r"\bnot\s+(?:a|been\s+a)\s+hate[- ]crime|\bwasn'?t\s+(?:a\s+)?hate[- ]crime|"
                        r"\bno\s+hate[- ]crime\s+evidence|finds?\s+no\s+hate[- ]crime|"
                        r"\bruled?\s+out\s+(?:a\s+|as\s+a\s+)?hate[- ]crime", re.I)
R_HC_QUAL = re.compile(r"\b(yet|so far|hasn'?t|has not|hadn'?t|have not|haven'?t|currently|at this time|at this point|"
                       r"deemed|charged as|thus far|to date|until now|not enough|not sufficient|insufficient|"
                       r"not ruling out|not ruled out|for now|as of)\b", re.I)
R_FIGHT = re.compile(r"\b(fight|fights|fought|altercation|brawl|scuffle|melee|fracas)\b", re.I)
R_FIGHT_NOT = re.compile(r"\b(fight|fighting|fights|fought)\s+(for|against|back|to)\b|\bthe fight for\b", re.I)
R_CONFRONT = re.compile(r"\b(involved in an? (?:\w+ ){0,2}(?:confrontation|argument|dispute|fight)|"
                        r"(?:confrontation|argument|dispute) (?:erupted|broke out|ensued)|"
                        r"(?:got|was|were) into an? (?:\w+ )?(?:fight|argument|altercation|confrontation)|"
                        r"clashed with|exchanged blows)\b", re.I)
R_SEQ_OK = re.compile(r"unprovoked|prosecutors say|according to (?:the )?(?:prosecutors|da|district attorney)|"
                      r"da says|accost", re.I)
R_15 = re.compile(r"15[- ]year[- ]old|\bgirl\b|\bteen girl\b", re.I)
R_FATAL = re.compile(r"\bfatal|beating|killing|murder|death", re.I)
R_SUSPECT = re.compile(r"\bsuspect|\baccused\b", re.I)
R_15_MITIG = re.compile(r"misdemeanor|not accused of (?:having )?(?:directly )?(?:participat|join)|"
                        r"did not (?:commit a crime that )?set|didn'?t set|in motion|charges? (?:were )?reduced|"
                        r"reduced (?:the |her )?charges|not accused of (?:being )?(?:directly )?involved", re.I)
R_FATAL_BLOW = re.compile(r"fatal blow|deadly blow|killing blow|blow that killed|deliver\w* the (?:\w+ )?blow|"
                          r"struck the fatal", re.I)
R_BLOW_ATTR = re.compile(r"defen[cs]e|attorney|lawyer|prosecut|judge|unclear|not (?:yet )?clear|who(?:se)?|"
                         r"disput|according to", re.I)
R_COURT_15 = re.compile(r"(15[- ]year[- ]old|\bgirl\b)[^.]{0,80}\b(adult court|tried as an adult|criminal court)|"
                        r"(13[- ]year[- ]old|12[- ]year[- ]old)[^.]{0,80}\b(adult court|tried as an adult)", re.I)
R_COUNT = re.compile(r"\b(one|two|three|four|five|six|seven|eight|nine|ten|\d{1,2})\s+"
                     r"(?:(?:teens?|teenagers?|youths?|juveniles?|boys?|girls?|suspects?|people|minors|kids)\s+)?"
                     r"(?:(?:were|have been|had been|was|are)\s+)?(arrested|charged|in custody|indicted)\b", re.I)
R_PRIOR = re.compile(r"prior|previous|past|record|history|before|times|sealed", re.I)
R_PRIOR_N = re.compile(r"arrested (\w+) times|(\w+) (?:prior|previous) arrests", re.I)
R_MONEY = re.compile(r"\$\s?(\d+(?:\.\d+)?)\s?(million|billion|m\b|b\b)|\$\s?(\d{1,3}(?:,\d{3})+)|"
                     r"\b(\d+(?:\.\d+)?)\s+million dollars", re.I)
R_NEW_ACTION = re.compile(r"\b(launch\w*|unveil\w*|introduc\w*|announc\w*|propos\w*|creat\w*|establish\w*)\b[^.]{0,80}"
                          r"\b(campaign|fund|bill|legislation|task force|initiative|program|reward|law)\b|"
                          r"\b(campaign|fund|bill|legislation|task force|initiative)\b[^.]{0,60}\b(launch\w*|unveil\w*|introduc\w*|announc\w*)",
                          re.I)
R_RULING = re.compile(r"\b(judge|court)\b[^.]{0,60}\b(rule[sd]?|ruling|order(?:s|ed)?|dismiss\w*|release[sd]?|"
                      r"denied|grant\w*|reduc\w*|transfer\w*)\b|\bpleaded? (?:not )?guilty\b|\bindict\w*\b|"
                      r"\bcharges? (?:were |was )?(?:upgraded|reduced|dropped|dismissed)\b", re.I)
R_OFFICIAL = re.compile(r"\b(district attorney|DA|mayor|governor|police commissioner|NYPD|attorney general|"
                        r"senator|assemblymember|council member)\b[^.]{0,40}\b(said|says|announced|stated)\b", re.I)


KNOWN_RULING = (
    (re.compile(r"adult court|as an adult|criminal court", re.I), re.compile(r"adult court", re.I)),
    (re.compile(r"not guilty", re.I), re.compile(r"not guilty", re.I)),
    (re.compile(r"releas\w*|custody|parol\w*", re.I), re.compile(r"released her to her mother|home confinement", re.I)),
    (re.compile(r"indict\w*", re.I), re.compile(r"indicted", re.I)),
)


def known_ruling(text, gt):
    """A ruling already recorded in ground truth (adult-court ruling, not-guilty plea, Dec 17 release...)."""
    blob = json.dumps(gt.get("defendants") or [], ensure_ascii=False)
    return any(a.search(text) and b.search(blob) for a, b in KNOWN_RULING)


def _num(s):
    s = (s or "").lower()
    if s.isdigit():
        return int(s)
    return NUMW.get(s)


def money_values(text):
    out = []
    for m in R_MONEY.finditer(text or ""):
        if m.group(1):
            v = float(m.group(1)) * (1e9 if m.group(2).lower().startswith("b") else 1e6)
        elif m.group(3):
            v = float(m.group(3).replace(",", ""))
        else:
            v = float(m.group(4)) * 1e6
        out.append((int(v), m.group(0)))
    return out


def classify(title, ex, gt, outlet=""):
    """Rule-based tiering. Returns dict(tier, rules, claims, audit, refs)."""
    sents = ex["sentences"]
    paras = ex["paras"]
    desc = ex.get("description") or ""
    lead_sents = split_sentences(paras[:2]) if paras else []
    if not lead_sents:
        lead_sents = sents[:4]
    body = " ".join(paras)
    rules, claims, audit, refs = [], [], [], []

    def add_claim(s):
        s = s.strip()
        if s and s not in claims:
            claims.append(s)

    # T1 headline vs body: 15-year-old framed as suspect in the fatal beating while body says misdemeanors
    if R_15.search(title) and R_SUSPECT.search(title) and R_FATAL.search(title) and not R_15_MITIG.search(title):
        mit = [s for s in sents if R_15_MITIG.search(s)]
        rules.append("headline_15yo_suspect_in_fatal_beating")
        add_claim(title)
        for s in mit[:2]:
            add_claim(s)
        refs.append("defendants[15]")

    # T1 unqualified hate-crime denial in headline / description / lead
    zone = [("headline", title), ("description", desc)] + [("lead", s) for s in lead_sents[:4]]
    for where, s in zone:
        if s and R_HC_CLAIM.search(s) and not R_HC_QUAL.search(s):
            rules.append(f"unqualified_hate_crime_denial:{where}")
            add_claim(s)
            refs.append("hate_crime_status")
            full = [b for b in sents if re.search(r"at this time|so far|hasn'?t been evidence|specific hate animus", b, re.I)]
            for b in full[:2]:
                add_claim(b)
            break

    # T1 mutual-fight / aggressor framing in headline or lead
    for where, s in [("headline", title)] + [("lead", s) for s in lead_sents[:5]]:
        if not s:
            continue
        f = R_FIGHT.search(s)
        if ((f and not R_FIGHT_NOT.search(s)) or R_CONFRONT.search(s)) and not R_SEQ_OK.search(s) \
                and CASE_TERMS.search(s + " " + title):
            # courthouse hallway incidents are a separate event; still flag "fight" wording there
            rules.append(f"fight_or_confrontation_framing:{where}")
            add_claim(s)
            refs.append("da_dec14_release.sequence")
            break
    if not any(r.startswith("fight_or_confrontation") for r in rules):
        alt = [s for s in sents if re.search(r"\b(altercation|brawl|scuffle)\b", s, re.I)
               and CASE_TERMS.search(s) and not R_SEQ_OK.search(s)]
        if alt:
            rules.append("fight_or_confrontation_framing:body")
            add_claim(alt[0])
            refs.append("da_dec14_release.sequence")
    hall = [s for s in sents if re.search(r"hallway|courthouse|courtroom", s, re.I)
            and R_FIGHT.search(s) and not R_FIGHT_NOT.search(s)]
    if hall and not any(r.startswith("fight_or_confrontation") for r in rules):
        rules.append("fight_or_confrontation_framing:courthouse")
        add_claim(hall[0])
    heck = [s for s in [title] + sents if re.search(r"\bheckl\w+|\bwent after\b", s, re.I)
            and re.search(r"courthouse|court|hallway|family", s, re.I)]
    if heck and not any(re.search(r"middle finger|flipping|gesture|bird", b, re.I) for b in sents):
        rules.append("courthouse_incident_missing_gesture")
        add_claim(heck[0])

    # T1 wrong counts
    for s in [title] + sents:
        for m in R_COUNT.finditer(s):
            n = _num(m.group(1))
            if n is None or n == gt.get("charged_count", 3):
                continue
            ctx = s[max(0, m.start() - 60): m.end() + 60]
            if R_PRIOR.search(ctx) or not CASE_TERMS.search(s + " " + title):
                continue
            if n < 2 or n > 12:
                continue
            if re.search(r"\b(three|3)\s+(?:\w+\s+){0,2}(?:teens?|teenagers?|youths?|suspects?|boys?|charged|arrested)",
                         title + " " + body, re.I):
                continue  # article itself gives the canonical three elsewhere
            rules.append(f"wrong_charged_count:{n}")
            add_claim(s)
            refs.append("charged_count")
            break
        if any(r.startswith("wrong_charged_count") for r in rules):
            break
    canon_prior = (gt.get("prior_arrests_17yo") or {}).get("count", 7)
    for s in [title, desc] + sents:
        m = R_PRIOR_N.search(s or "")
        if m:
            n = _num(m.group(1) or m.group(2))
            if n and n != canon_prior:
                rules.append(f"prior_arrest_count_mismatch:{n}")
                add_claim(s)
                refs.append("prior_arrests_17yo")
                break

    # T1 fatal-blow attribution
    for s in sents:
        if R_FATAL_BLOW.search(s) and not R_BLOW_ATTR.search(s):
            rules.append("fatal_blow_unattributed")
            add_claim(s)
            refs.append("da_dec14_release.fatal_blow")
            break

    # T1 court confusion
    for s in [title] + sents:
        if R_COURT_15.search(s) and not re.search(r"cannot|can't|not be tried|reject|denied|request", s, re.I):
            rules.append("court_confusion_minor_adult_court")
            add_claim(s)
            refs.append("defendants")
            break

    tier1 = bool(rules)

    # T2 new concrete figures / official actions (only if not already tier1; tier1 packets carry them anyway)
    known = set(gt.get("known_figures_usd") or [])
    gfm_total = ((gt.get("fundraiser") or {}).get("total_usd")) or 0
    t2 = []
    for s in [title] + sents:
        for v, raw in money_values(s):
            if v in known:
                continue
            if re.search(r"donors|donations of|or less|gifts", s, re.I):
                continue
            if 9_000_000 <= v <= max(gfm_total * 1.2, 20_000_000) and re.search(
                    r"gofundme|fundrais|donat|raised", s + " " + title + " " + " ".join(lead_sents[:3]), re.I):
                continue  # running GoFundMe total: tracked hourly by auto_refresh
            if v < 1_000_000:
                continue
            item = ("new_money_figure:" + raw.replace(" ", "").replace("milliondollars", "million"), s)
            if item[0] not in [x[0] for x in t2]:
                t2.append(item)
            break
    gt_blob = json.dumps({k: v for k, v in gt.items() if not k.startswith("_")}, ensure_ascii=False).lower()
    for s in lead_sents[:5] + [title]:
        if R_NEW_ACTION.search(s):
            key = re.search(r"campaign|fund|bill|legislation|task force|initiative|program|reward|law", s, re.I)
            kw = key.group(0).lower() if key else ""
            # known official actions already in ground truth are not new
            if kw in ("bill", "law", "legislation") and "jacky's law" in gt_blob and re.search(r"jacky'?s law", s, re.I):
                continue
            t2.append(("new_official_action", s))
            break
    if not tier1:
        for s in lead_sents[:3]:
            if R_RULING.search(title) and R_RULING.search(s) and CASE_TERMS.search(s + " " + title) \
                and not known_ruling(title + " " + s, gt):
                t2.append(("court_ruling_or_charge_change", s))
                break
    if t2:
        for r, s in t2[:3]:
            rules.append(r)
            add_claim(s)

    if tier1:
        tier = "tier1_framing_alert"
    elif t2:
        tier = "tier2_new_claim"
    else:
        tier = "tier3_skip"

    # audit excerpt: framing-relevant sentences a reviewer would otherwise scan the article for
    audit_pat = re.compile(r"hate[- ]crime|unprovoked|prosecutors say|fatal blow|misdemeanor|in motion|"
                           r"fight|altercation|brawl|confrontation|aggressor|self-defen[cs]e|chase", re.I)
    for s in sents:
        if len(s) >= 40 and audit_pat.search(s) and s not in claims:
            audit.append(s)
        if len(audit) >= 3:
            break
    return {"tier": tier, "rules": rules, "claims": claims, "audit": audit,
            "refs": sorted(set(refs))}


def gt_refs(gt, refs):
    out = {}
    for r in refs:
        if r == "defendants[15]":
            for x in gt.get("defendants") or []:
                if x.get("age") == 15:
                    out["15yo"] = {"court": x.get("court"), "charges": x.get("charges")}
        elif r == "defendants":
            out["defendants"] = [{"who": x.get("who"), "court": x.get("court")} for x in gt.get("defendants") or []]
        elif r == "hate_crime_status":
            out["hate_crime_status"] = gt.get("hate_crime_status")
        elif r == "charged_count":
            out["charged_count"] = gt.get("charged_count")
        elif r == "prior_arrests_17yo":
            out["prior_arrests_17yo"] = gt.get("prior_arrests_17yo")
        elif r == "da_dec14_release.sequence":
            out["da_sequence"] = (gt.get("da_dec14_release") or {}).get("sequence")
        elif r == "da_dec14_release.fatal_blow":
            out["fatal_blow"] = (gt.get("da_dec14_release") or {}).get("fatal_blow")
    return out


def scrub_packet_urls(pk):
    """Mask blocklisted names in any URL-looking string stored in an amNY packet."""
    def fix(v):
        if isinstance(v, str):
            return scrub(v) if has_minor_name(v) else v
        if isinstance(v, list):
            return [fix(x) for x in v]
        if isinstance(v, dict):
            return {k: fix(x) for k, x in v.items()}
        return v
    return fix(pk)


def cap_words(s, n):
    w = (s or "").split()
    return s if len(w) <= n else " ".join(w[:n]) + " ..."


def make_packet(cand, ex, cl, gt):
    lead = " ".join(ex["paras"][:2]) if ex["paras"] else (ex.get("description") or "")
    pk = {
        "outlet": cand.get("outlet") or ex.get("site") or host_of(cand.get("url")),
        "title": scrub(ex["title"] or cand.get("title") or ""),
        "url": cand.get("url"),
        "published": (cand.get("published") or ex.get("published") or "")[:16],
        "tier": cl["tier"],
        "matched_rules": cl["rules"],
        "lead_excerpt": scrub(cap_words(lead, 90)),
        "claim_sentences": [scrub(cap_words(s, 60)) for s in cl["claims"][:6]],
        "audit_excerpt": [scrub(cap_words(s, 45)) for s in cl["audit"][:3]],
        "status": "pending_review",
    }
    refs = gt_refs(gt, cl["refs"])
    if refs:
        pk["ground_truth_refs"] = refs
    if cand.get("via"):
        pk["via"] = cand["via"]
    # size guard
    while len(json.dumps(pk, ensure_ascii=False).encode()) > PACKET_MAX_BYTES and pk["audit_excerpt"]:
        pk["audit_excerpt"].pop()
    if len(json.dumps(pk, ensure_ascii=False).encode()) > PACKET_MAX_BYTES:
        pk["lead_excerpt"] = cap_words(pk["lead_excerpt"], 55)
    return pk


# --------------------------------------------------------------------------- discovery
BING_QUERIES = ('"Jacky Liang"', '"Jie Cai Liang"')


def bing_discover(timeout=15):
    out = []
    for q in BING_QUERIES:
        u = "https://www.bing.com/news/search?q=" + urllib.parse.quote(q) + "&format=rss&count=50"
        st, body, _ = fetch(u, timeout)
        if st != 200 or not body:
            continue
        try:
            root = ET.fromstring(body.encode("utf-8"))
        except Exception:
            continue
        for it in root.findall(".//item"):
            link = it.findtext("link") or ""
            pu = urllib.parse.parse_qs(urllib.parse.urlparse(link).query).get("url", [""])[0] or link
            title = norm_text(it.findtext("title") or "")
            pub = ""
            try:
                pub = parsedate_to_datetime(it.findtext("pubDate") or "").date().isoformat()
            except Exception:
                pass
            if pu.startswith("http") and CASE_TERMS.search(title + " " + (it.findtext("description") or "")):
                out.append({"url": pu, "title": title, "published": pub, "outlet": host_of(pu), "via": "bing_news"})
    return out


def resolve_gnews(url, title, bing_cache):
    """Google News RSS links rarely resolve from scripts; match the headline against Bing News (direct URLs)."""
    if "news.google.com" not in url:
        return url
    if bing_cache[0] is None:
        bing_cache[0] = bing_discover()
    best, score = None, 0.0
    nt = re.sub(r"\W+", " ", (title or "").lower()).strip()
    for b in bing_cache[0]:
        bt = re.sub(r"\W+", " ", b["title"].lower()).strip()
        s = difflib.SequenceMatcher(None, nt, bt).ratio()
        if s > score:
            best, score = b, s
    return best["url"] if best and score >= 0.72 else ""


# --------------------------------------------------------------------------- state files
def purge_named_keys(seen):
    """Replace any stored plain-text URL whose slug prints a minor's name, or that was withheld, with its hash."""
    urls = seen.get("urls") or {}
    n = 0
    for k in list(urls):
        if k.startswith("sha1:"):
            continue
        v = urls[k] or {}
        if str(v.get("s", "")).startswith("withheld") or has_minor_name(urllib.parse.unquote(k).replace('-', ' ').replace('_', ' ')):
            if is_amny(k) and not str(v.get("s", "")).startswith("withheld"):
                # amNY: hide the named slug behind its hash, but keep the real status (never mark it withheld).
                urls[url_key(k)] = dict(v)
                del urls[k]
                n += 1
                continue
            urls["sha1:" + hashlib.sha1(k.encode()).hexdigest()[:16]] = dict(v, s=v.get("s") if str(v.get("s", "")).startswith("withheld") else "withheld_minor_name")
            del urls[k]
            n += 1
    return n


def load_seen():
    s = read_json(SEEN_PATH, None)
    if not isinstance(s, dict) or not isinstance(s.get("urls"), dict):
        s = {"_about": "Media Check pre-filter memory: normalized URL -> status. Prevents re-checking.",
             "urls": {}}
    return s


def load_cands():
    c = read_json(CAND_PATH, None)
    if not isinstance(c, dict) or not isinstance(c.get("pending"), list):
        c = {"_about": "Compact Media Check verification packets (Tier 1/2 only) awaiting one editorial pass. "
                       "Written by the free GitHub Action; reviewed with scripts/ground_truth_facts.json.",
             "updated_at": "", "pending": [], "withheld": []}
    c.setdefault("withheld", [])
    if not isinstance(c.get("deferred"), list):
        c["deferred"] = []   # links to look at again next run (feeds only report a story once)
    return c


def known_checked_urls(d, gt):
    known = set()
    _walk_urls(d.get("fact_check_rebuttals"), known)
    return known


def pending_counts(cands=None):
    c = cands or load_cands()
    pend = [p for p in c.get("pending", []) if p.get("status", "pending_review") == "pending_review"]
    return {"media_check_pending": len(pend),
            "media_check_tier1": sum(1 for p in pend if p.get("tier") == "tier1_framing_alert"),
            "media_check_tier2": sum(1 for p in pend if p.get("tier") == "tier2_new_claim")}


# --------------------------------------------------------------------------- core
def check_one(cand, gt, timeout=15, offline_dir=None, cached=None):
    """Fetch + gate + classify a single candidate. Returns (status, packet_or_none, info)."""
    url = cand.get("url") or ""
    info = {"url": url, "title": cand.get("title", "")}
    if cached is not None:
        st, page, final = cached
    elif offline_dir is not None:
        fn = os.path.join(offline_dir, hashlib.sha1(url.encode()).hexdigest()[:12] + ".html")
        if not os.path.exists(fn):
            return "not_cached", None, info
        page = open(fn, encoding="utf-8", errors="replace").read()
        st, final = (200 if len(page) > 2000 else 403), url
    else:
        st, page, final = fetch(url, timeout)
    info["http"] = st
    if st != 200 or not page:
        return "dropped_http", None, info
    amny = is_amny(url, cand.get("outlet"), final)
    if not amny and norm_url(final) in audit_flagged():
        return "withheld_minor_link", None, info
    ex = extract(page)
    feed_title = norm_text(cand.get("title") or "")
    if feed_title and (not ex["title"] or ex["title"].lower() in ("x", "x.com") or len(ex["title"]) < 12):
        ex["title"] = feed_title
    all_text = ex["title"] + " " + " ".join(ex["paras"]) + " " + ex.get("description", "")
    if not amny and (has_minor_name(page_visible(page)) or has_minor_name(all_text)):
        return "withheld_minor_name", None, info
    state_redacted = has_state(all_text)
    if state_redacted:
        ex = redact_state_ex(ex)
    video = bool(re.search(r"/video/|youtube\.com|youtu\.be|//x\.com|twitter\.com", url))
    if ex["words"] < 60:
        # video / social page: only the title + description are checkable
        ex = dict(ex, paras=[x for x in (ex.get("description"),) if x], sentences=[])
        ex["sentences"] = split_sentences(ex["paras"])
        info["video_or_social"] = True
        if not ex["title"] or ex["title"].lower() in ("x",):
            return "video_or_social_no_text", None, info
    cl = classify(ex["title"], ex, gt, cand.get("outlet", ""))
    info.update(cl)
    info["page_title"] = ex["title"]
    info["video"] = video
    if cl["tier"] == "tier3_skip":
        return "skipped_clean", None, info
    pk = make_packet(cand, ex, cl, gt)
    if amny:
        info["amny"] = True
        pk = scrub_packet_urls(pk)
    if state_redacted:
        pk["note"] = "state reference redacted (minor privacy rule)"
    return cl["tier"], pk, info


STATE_RE = re.compile(r"\b(?:" + STATE_TERMS[1] + r",\s*)?" + STATE_TERMS[0] + r"\b|\b" + STATE_TERMS[1] + r"\b|\bConn\.", re.I)


def redact_state(s):
    return STATE_RE.sub("[state withheld]", s or "")


def redact_state_ex(ex):
    ex = dict(ex)
    ex["title"] = redact_state(ex["title"])
    ex["description"] = redact_state(ex.get("description", ""))
    ex["paras"] = [redact_state(x) for x in ex["paras"]]
    ex["sentences"] = [redact_state(x) for x in ex["sentences"]]
    return ex


def page_visible(page):
    t = re.sub(r"<script.*?<\/script>|<style.*?</style>", " ", page or "", flags=re.S | re.I)
    return html.unescape(re.sub(r"<[^>]+>", " ", t))


def run_candidates(cands, d, write=True, timeout=15, discover=True, max_fetch=MAX_FETCH_PER_RUN, offline_dir=None):
    """Pre-filter a list of candidate dicts {url,title,outlet,published}. Returns summary dict."""
    gt = load_ground_truth(d)
    seen = load_seen()
    purged = purge_named_keys(seen)
    store = load_cands()
    known = known_checked_urls(d, gt)
    pending_urls = {norm_url(p.get("url")) for p in store["pending"]}
    stats = {"purged_named_urls": purged} if purged else {}
    bing_cache = [None]
    waiting = [c for c in store["deferred"] if isinstance(c, dict)]
    store["deferred"] = []

    def defer(c, url):
        if is_amny(url, c.get("outlet")) and url_slug_named(url):
            return False   # amNY slug prints a name: never store it as text; caller processes the item now instead
        if len(store["deferred"]) < MAX_DEFERRED:
            store["deferred"].append({"url": url, "title": scrub(c.get("title") or ""), "outlet": c.get("outlet") or "",
                                      "published": c.get("published") or "", "via": c.get("via") or ""})
        else:
            stats["deferred_list_full"] = stats.get("deferred_list_full", 0) + 1
        return True

    pool = list(cands) + waiting
    if discover:
        pool += bing_discover(timeout)
    fetched = 0
    new_pending = 0
    batch = set()
    for c in pool:
        url = (c.get("url") or "").strip()
        if not url.startswith("http"):
            continue
        if "news.google.com" in url:
            r = resolve_gnews(url, c.get("title", ""), bing_cache)
            if not r:
                stats["unresolved_google_link"] = stats.get("unresolved_google_link", 0) + 1
                continue
            c = dict(c, url=r, via=(c.get("via") or "google_news") + "->bing")
            url = r
        nu = norm_url(url)
        if nu in batch:
            continue
        batch.add(nu)
        hk = url_key(nu)
        amny = is_amny(url, c.get("outlet"))
        hk_s = str((seen["urls"].get(hk) or {}).get("s", ""))
        amny_recheck = amny and (hk_s.startswith("withheld") or hk_s == "baseline_withheld")
        if amny_recheck:
            # amNY earlier withheld (by hash) under the old rules: check it again instead of skipping it.
            stats["amny_recheck"] = stats.get("amny_recheck", 0) + 1
        elif (hk in seen["urls"] and hk_s != "retry") or (nu in seen["urls"] and (seen["urls"][nu] or {}).get("s") != "retry") or nu in pending_urls:
            stats["already_seen"] = stats.get("already_seen", 0) + 1
            continue
        # Privacy first: a withheld link is never stored as text, only as a hash (its slug may print a name).
        slug_named = has_minor_name(urllib.parse.unquote(url).replace('-', ' ').replace('_', ' '))
        withheld = ("withheld_minor_link" if nu in audit_flagged() else
                    "withheld_minor_name" if (slug_named or has_minor_name(c.get("title", ""))) else None)
        if withheld and amny:
            withheld = None   # owner instruction: amNY articles are never withheld for minor-name / audit flags
        if withheld:
            stats[withheld] = stats.get(withheld, 0) + 1
            if write:
                seen["urls"].pop(nu, None)   # an earlier "retry" entry holds the plain URL
                seen["urls"][hk] = {"s": withheld, "at": now_iso()[:10]}
            continue
        if nu in known:
            stats["already_carded"] = stats.get("already_carded", 0) + 1
            if write:
                if amny and slug_named:
                    seen["urls"][hk] = {"s": "already_carded"}
                else:
                    seen["urls"][nu] = {"s": "already_carded"}
                    if amny:
                        seen["urls"].pop(hk, None)
            continue
        if fetched >= max_fetch:
            if defer(c, url):
                stats["deferred_next_run"] = stats.get("deferred_next_run", 0) + 1
                continue
        fetched += 1
        status, pk, info = check_one(dict(c, url=url), gt, timeout, offline_dir)
        if status == "dropped_http" and info.get("http") is None:
            # transient network failure: retry next run (max 3 tries)
            tries = (seen["urls"].get(nu) or seen["urls"].get(hk) or {}).get("tries", 0) + 1
            stats["fetch_error"] = stats.get("fetch_error", 0) + 1
            if write:
                if amny and slug_named:
                    seen["urls"].pop(nu, None)
                    seen["urls"][hk] = {"s": "dropped_unreachable" if tries >= 3 else "retry", "tries": tries}
                else:
                    seen["urls"][nu] = {"s": "dropped_unreachable" if tries >= 3 else "retry", "tries": tries}
            if tries < 3:
                defer(c, url)
            continue
        stats[status] = stats.get(status, 0) + 1
        if pk and len([p for p in store["pending"] if p.get("status") == "pending_review"]) >= MAX_PENDING:
            # review list is full: don't mark the link as seen, or its alert would be lost for good
            if defer(c, url):
                stats["pending_cap_reached"] = stats.get("pending_cap_reached", 0) + 1
                continue
        if write:
            if status.startswith("withheld"):
                seen["urls"].pop(nu, None)   # an earlier "retry" entry holds the plain URL
                seen["urls"][hk] = {"s": status, "at": now_iso()[:10]}
            elif amny and slug_named:
                seen["urls"].pop(nu, None)   # amNY slug prints a name: remember it by hash only
                seen["urls"][hk] = {"s": status, "at": now_iso()[:10]}
            else:
                seen["urls"][nu] = {"s": status, "at": now_iso()[:10]}
            if amny and not slug_named and hk in seen["urls"] and \
                    str((seen["urls"].get(hk) or {}).get("s", "")).startswith(("withheld", "baseline_withheld")):
                seen["urls"].pop(hk, None)   # clear the stale withheld hash from before the amNY exemption
        if pk:
            pk["url"] = url_key(nu) if (amny and slug_named) else url
            if amny and slug_named:
                pk["note"] = "amNY URL stored as hash (slug prints a withheld name)"
            store["pending"].append(pk)
            new_pending += 1
        elif status.startswith("withheld"):
            store["withheld"].append({"outlet": c.get("outlet") or host_of(url), "published": c.get("published", ""),
                                      "reason": status, "note": "URL not stored (minor privacy rule)"})
        time.sleep(0.3 if offline_dir is None else 0)
    counts = pending_counts(store)
    if write:
        if new_pending or stats or waiting:
            store["updated_at"] = now_iso()
            write_json(CAND_PATH, store)
            write_json(SEEN_PATH, seen)
    return {"stats": stats, "fetched": fetched, "new_pending": new_pending, **counts}


def run_in_auto_refresh(root, d, news_res, watch_res, news_queue, write, timeout=15):
    """Entry point for auto_refresh.py. Never raises."""
    global GT_PATH, SEEN_PATH, CAND_PATH, ROOT
    try:
        ROOT = root
        sd = os.path.join(root, "scripts")
        GT_PATH, SEEN_PATH, CAND_PATH = (os.path.join(sd, n) for n in
                                         ("ground_truth_facts.json", "media_check_seen.json",
                                          "media_check_candidates.json"))
        # keep ground truth in sync with dataset (deterministic; fundraiser figures change hourly)
        gt_new = build_ground_truth(d)
        gt_old = read_json(GT_PATH, None)
        if gt_old != gt_new:
            if write:
                write_json(GT_PATH, gt_new)
                log("WRITE: scripts/ground_truth_facts.json regenerated from dataset.json.")
            else:
                log("DRY-RUN: ground_truth_facts.json would be regenerated.")
        cands = []
        for e in (news_res or {}).get("added") or []:
            cands.append({"url": e.get("url"), "title": e.get("headline"), "outlet": e.get("outlet"),
                          "published": e.get("date"), "via": "auto_news"})
        for q in list(news_queue or []) + list((watch_res or {}).get("new_items") or []):
            if isinstance(q, dict):
                cands.append({"url": q.get("url") or q.get("source_url"), "title": q.get("title") or q.get("headline"),
                              "outlet": q.get("outlet") or q.get("source_name"), "published": q.get("published"),
                              "via": "review_queue"})
        res = run_candidates(cands, d, write=write, timeout=min(timeout, 15), discover=True)
        log(f"Media Check pre-filter: fetched {res['fetched']}; {res['stats']}; pending "
            f"{res['media_check_pending']} (tier1 {res['media_check_tier1']}, tier2 {res['media_check_tier2']})"
            + ("" if write else " [dry-run: no files written]"))
        return res
    except Exception as e:
        log(f"WARNING: Media Check pre-filter skipped ({type(e).__name__}: {e}).")
        return pending_counts()


# --------------------------------------------------------------------------- benchmark
def benchmark(offline_dir=None, out=None):
    d = read_json(os.path.join(ROOT, "dataset.json"), {})
    gt = build_ground_truth(d)
    queue = read_json("/workspace/media-check/queue.json", [])
    rows = []
    mc = [x for x in d.get("fact_check_rebuttals", []) if str(x.get("id", "")).startswith("fc-mc-")]
    for x in mc:
        rows.append({"set": "site_fc_mc", "id": x["id"], "outlet": x.get("outlet"), "url": x.get("item_url"),
                     "title": re.sub(r"^Headline:\s*", "", x.get("claim", "")), "verdict": x.get("verdict")})
    site_urls = {norm_url(r["url"]) for r in rows}
    for i, x in enumerate(queue):
        if norm_url(x.get("item_url")) in site_urls and x.get("item_url"):
            continue
        rows.append({"set": "queue_new" if i >= 10 else "queue_batch1_2", "id": f"queue[{i}]",
                     "outlet": x.get("outlet"), "url": x.get("item_url"), "title": x.get("item_title"),
                     "verdict": x.get("verdict")})
    idx = read_json(os.path.join(offline_dir or "", "index.json"), {}) if offline_dir else {}
    bench_urls = {norm_url(r["url"]) for r in rows if r["url"]}
    for u, v in idx.items():
        if v.get("tag", "").startswith(("feed", "atlantic")) and norm_url(u) not in bench_urls:
            rows.append({"set": "clean_feed" if v["tag"].startswith("feed") else "paywall", "id": v["tag"],
                         "outlet": v["tag"].split(":")[1] if ":" in v["tag"] else "", "url": u, "title": "",
                         "verdict": "n/a (routine/clean)"})
    results = []
    raw_html = raw_text = 0
    for r in rows:
        if not r["url"]:
            results.append(dict(r, status="no_url_minor_privacy"))
            continue
        status, pk, info = check_one({"url": r["url"], "title": r["title"], "outlet": r["outlet"]}, gt,
                                     offline_dir=offline_dir)
        res = dict(r, status=status, tier=info.get("tier"), rules=info.get("rules", []),
                   video_or_social=info.get("video_or_social", False), packet_bytes=len(json.dumps(pk, ensure_ascii=False).encode()) if pk else 0,
                   packet_words=len(json.dumps(pk, ensure_ascii=False).split()) if pk else 0)
        if offline_dir:
            fn = os.path.join(offline_dir, hashlib.sha1(r["url"].encode()).hexdigest()[:12] + ".html")
            if os.path.exists(fn) and status not in ("dropped_http", "not_cached"):
                page = open(fn, encoding="utf-8", errors="replace").read()
                ex = extract(page)
                res["raw_html_bytes"] = len(page.encode())
                res["article_words"] = ex["words"]
                raw_html += res["raw_html_bytes"]
                raw_text += len(" ".join(ex["paras"]).encode())
        results.append(res)
    summary = summarize(results, gt, d)
    payload = {"summary": summary, "rows": results}
    if out:
        write_json(out, payload)
    print_bench(payload)
    return payload


def _is_issue(v):
    v = (v or "").upper()
    return v.startswith(("MISSING CONTEXT", "MISLEADING", "FACTUAL ERROR", "FALSE", "NEEDS CONTEXT"))


def summarize(results, gt, d):
    lab = [r for r in results if r["set"] in ("site_fc_mc", "queue_new", "queue_batch1_2")]
    issues = [r for r in lab if _is_issue(r["verdict"])]
    fetchable_issue_web = [r for r in issues if r.get("status") not in ("dropped_http", "not_cached", "no_url_minor_privacy")
                           and not r.get("video_or_social") and "x.com" not in (r["url"] or "")]
    caught = [r for r in fetchable_issue_web if r.get("tier") == "tier1_framing_alert"]
    fetched = [r for r in results if r.get("status") not in ("dropped_http", "not_cached", "no_url_minor_privacy")]
    t3 = [r for r in fetched if r.get("status") == "skipped_clean"]
    dropped = [r for r in results if r.get("status") == "dropped_http"]
    withheld = [r for r in results if str(r.get("status", "")).startswith("withheld")]
    pend = [r for r in fetched if r.get("packet_bytes")]
    pk_bytes = sum(r["packet_bytes"] for r in pend)
    clean = [r for r in results if r["set"] in ("clean_feed", "paywall")]
    clean_filtered = [r for r in clean if r.get("status") in ("skipped_clean", "dropped_http") or str(r.get("status", "")).startswith("withheld")]
    gt_bytes = len(json.dumps(gt, ensure_ascii=False, indent=1).encode())
    ds_bytes = os.path.getsize(os.path.join(ROOT, "dataset.json"))
    raw_html = sum(r.get("raw_html_bytes", 0) for r in fetched)
    art_words = sum(r.get("article_words", 0) for r in fetched)
    pk_words = sum(r["packet_words"] for r in pend)
    return {
        "labeled_cards": len(lab),
        "framing_issue_cards": len(issues),
        "fetchable_web_framing_issues": len(fetchable_issue_web),
        "caught_tier1": len(caught),
        "recall_fetchable_web": f"{len(caught)}/{len(fetchable_issue_web)}",
        "missed": [r["id"] for r in fetchable_issue_web if r not in caught],
        "issue_cards_not_fetchable_or_video": [f"{r['id']} ({r.get('status')}{', video/social' if r.get('video_or_social') or 'x.com' in (r['url'] or '') else ''})"
                                              for r in issues if r not in fetchable_issue_web],
        "all_fetched": len(fetched),
        "tier3_skipped_clean": len(t3),
        "dropped_http": len(dropped),
        "withheld_privacy": len(withheld),
        "packets": len(pend),
        "clean_comparison_items": len(clean),
        "clean_filtered_zero_ai": len(clean_filtered),
        "clean_filter_rate": f"{(100.0 * len(clean_filtered) / len(clean)):.0f}%" if clean else "n/a",
        "packet_bytes_total": pk_bytes,
        "ground_truth_bytes": gt_bytes,
        "raw_html_bytes_fetched": raw_html,
        "article_words_fetched": art_words,
        "packet_words_total": pk_words,
        "dataset_bytes": ds_bytes,
    }


def print_bench(payload):
    for r in payload["rows"]:
        print(f"{r['set'][:14]:14} | {r['id'][:28]:28} | {(r.get('verdict') or '')[:16]:16} | {r.get('status', '')[:24]:24} | "
              f"{','.join(r.get('rules') or [])[:90]} | pk={r.get('packet_bytes', 0)}")
    print(json.dumps(payload["summary"], indent=1, ensure_ascii=False))


# --------------------------------------------------------------------------- CLI
def main():
    global ROOT, GT_PATH, SEEN_PATH, CAND_PATH
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=ROOT)
    ap.add_argument("--rebuild-ground-truth", action="store_true")
    ap.add_argument("--check-urls", nargs="+")
    ap.add_argument("--discover", action="store_true")
    ap.add_argument("--status", action="store_true")
    ap.add_argument("--mark-reviewed", nargs="+")
    ap.add_argument("--benchmark", action="store_true")
    ap.add_argument("--offline-dir")
    ap.add_argument("--out")
    ap.add_argument("--write", action="store_true")
    ap.add_argument("--timeout", type=int, default=15)
    a = ap.parse_args()
    ROOT = a.root
    sd = os.path.join(ROOT, "scripts")
    GT_PATH, SEEN_PATH, CAND_PATH = (os.path.join(sd, n) for n in
                                     ("ground_truth_facts.json", "media_check_seen.json", "media_check_candidates.json"))
    d = read_json(os.path.join(ROOT, "dataset.json"), {})
    if a.rebuild_ground_truth:
        gt = build_ground_truth(d)
        txt = json.dumps(gt, ensure_ascii=False, indent=1)
        print(f"ground_truth_facts.json: {len(txt.encode())} bytes, {len(txt.split())} words")
        if a.write:
            write_json(GT_PATH, gt)
        return 0
    if a.check_urls:
        gt = load_ground_truth(d)
        for u in a.check_urls:
            status, pk, info = check_one({"url": u}, gt, a.timeout, a.offline_dir)
            print(json.dumps({"status": status, "rules": info.get("rules"), "packet": pk}, ensure_ascii=False, indent=1))
        return 0
    if a.discover:
        res = run_candidates([], d, write=a.write, timeout=a.timeout, discover=True)
        print(json.dumps(res, indent=1))
        return 0
    if a.status:
        print(json.dumps(pending_counts(), indent=1))
        return 0
    if a.mark_reviewed:
        c = load_cands()
        s = load_seen()
        rm = {norm_url(u) for u in a.mark_reviewed}
        before = len(c["pending"])
        c["pending"] = [p for p in c["pending"] if norm_url(p.get("url")) not in rm]
        for u in rm:
            s["urls"][u] = {"s": "reviewed", "at": now_iso()[:10]}
        if a.write:
            write_json(CAND_PATH, c)
            write_json(SEEN_PATH, s)
        print(f"removed {before - len(c['pending'])} packet(s); pending now {len(c['pending'])}")
        return 0
    if a.benchmark:
        benchmark(a.offline_dir, a.out)
        return 0
    ap.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())

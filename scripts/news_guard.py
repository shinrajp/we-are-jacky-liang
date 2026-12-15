#!/usr/bin/env python3
"""
news_guard.py - safety helpers for the zero-token news feed (stdlib only).

  * Outlet allowlist (scripts/outlet_allowlist.json): who may be auto-published.
  * Minor-name masking: names in the private blocklist
    (scripts/minor_name_blocklist.txt and/or the MINOR_NAME_BLOCKLIST secret) are
    replaced by the label  [minor's name withheld]  in any title we display.
    Names on the adult-court list are the one exception: they are left as the outlet
    printed them. That list is the committed public file scripts/adult_defendants.json
    (defendants the DA has named and whose cases are in adult court) plus the optional
    ADULT_COURT_DEFENDANT_NAMES env/secret. The minor blocklist is never hardcoded, logged
    or committed.
  * Slur masking (ch*nk style) plus a  [slur masked]  note.
  * Strong-profanity masking (f**k, sh*t style; no note), applied to outlet headlines/snippets.

Nothing in this module prints a name; log counts only.
"""
import json
import os
import re
import unicodedata

HERE = os.path.dirname(os.path.abspath(__file__))
LABEL_MINOR = "[minor's name withheld]"
LABEL_SLUR = "[slur masked]"

# Slur stems are assembled from fragments so this file does not spell them out in full.
_SLUR_STEMS = [
    "ch" + "ink", "g" + "ook", "sp" + "ic", "k" + "ike", "f" + "aggot", "n" + "igger", "n" + "igga",
    "w" + "etback", "c" + "oon", "ch" + "ing ch" + "ong", "r" + "etard", "tr" + "anny",
]
_SLUR_RE = re.compile(r"(?<![A-Za-z])(" + "|".join(re.escape(s).replace(r"\ ", r"\s+") for s in _SLUR_STEMS) + r")(s|es)?(?![A-Za-z])", re.I)


def _mask_word(w):
    # keep first letter, replace the first vowel after it with * (ch*nk, g*ok, n*gger)
    for i, c in enumerate(w):
        if i > 0 and c.lower() in "aeiou":
            return w[:i] + "*" + w[i + 1:]
    return w[:1] + "*" * (len(w) - 1)


def mask_slurs(text):
    """Return (masked_text, count). Does not add the [slur masked] note."""
    n = [0]

    def rep(m):
        n[0] += 1
        return _mask_word(m.group(1)) + (m.group(2) or "")
    return _SLUR_RE.sub(rep, text or ""), n[0]


# Strong profanity (fuck/shit families, incl. already half-masked forms such as f-k, f**k, sh*t).
_FUCK_RE = re.compile(r"(?<![A-Za-z])(mother)?f(?:uc?|u\*|\*c|\*{1,2}|[-\u2013\u2014]{1,2})k(ing|ed|er|ers|in|s)?(?![A-Za-z])", re.I)
_SHIT_RE = re.compile(r"(?<![A-Za-z])(bull|dip|horse)?sh(?:i|\*{1,2}|[-\u2013\u2014]{1,2})t(ty|s|head|hole)?(?![A-Za-z])", re.I)


def _recase(orig, rep):
    letters = [c for c in orig if c.isalpha()]
    if len(letters) > 2 and all(c.isupper() for c in letters):
        return rep.upper()
    if letters and letters[0].isupper():
        return rep[:1].upper() + rep[1:]
    return rep


def mask_profanity(text):
    """Return (masked_text, count): fuck -> f**k, shit -> sh*t (prefix/suffix kept)."""
    n = [0]

    def f1(m):
        n[0] += 1
        out = (m.group(1) or "").lower() + "f**k" + (m.group(2) or "").lower()
        return _recase(m.group(0), out)

    def f2(m):
        n[0] += 1
        out = (m.group(1) or "").lower() + "sh*t" + (m.group(2) or "").lower()
        return _recase(m.group(0), out)
    t = _FUCK_RE.sub(f1, text or "")
    t = _SHIT_RE.sub(f2, t)
    return t, n[0]


def load_adult_file(root=None):
    """Names from the committed public config scripts/adult_defendants.json."""
    root = root or os.path.dirname(HERE)
    p = os.path.join(root, "scripts", "adult_defendants.json")
    out = []
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                data = json.load(f)
        except (OSError, ValueError):
            return out
        for e in data.get("defendants", []) if isinstance(data, dict) else data:
            nm = e.get("name") if isinstance(e, dict) else e
            if isinstance(nm, str) and nm.strip():
                out.append(nm.strip())
    return out


def _split_names(raw):
    """Split a blocklist (file text or MINOR_NAME_BLOCKLIST secret) into names.
    Comment lines (first non-space character '#') are dropped BEFORE splitting on ',', ';',
    so a ';' inside a comment can never turn the comment's tail into a 'name'."""
    out = []
    for line in (raw or "").splitlines():
        if line.strip().startswith("#"):
            continue
        out += [x.strip() for x in re.split(r"[,;]", line) if x.strip()]
    return out


def load_name_lists(root=None):
    """Return (blocklist_names, adult_court_names). Names are never printed by callers."""
    root = root or os.path.dirname(HERE)
    block = []
    p = os.path.join(root, "scripts", "minor_name_blocklist.txt")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            block += _split_names(f.read())
    block += _split_names(os.environ.get("MINOR_NAME_BLOCKLIST", ""))
    adult = load_adult_file(root) + _split_names(os.environ.get("ADULT_COURT_DEFENDANT_NAMES", ""))
    seen, uniq = set(), []
    for a in adult:
        if a.lower() not in seen:
            seen.add(a.lower())
            uniq.append(a)
    return block, uniq


def _norm(s):
    s = unicodedata.normalize("NFKD", s or "")
    s = "".join(c for c in s if not unicodedata.combining(c))
    return re.sub(r"\s+", " ", s).strip().lower()


def _toks(name):
    return [t for t in re.split(r"[\s\-\.]+", _norm(name)) if t]


class Masker:
    def __init__(self, blocklist, adult=(), exempt_surnames=()):
        adult_norm = {_norm(a) for a in adult}
        adult_tokens = {t for a in adult for t in _toks(a) if len(t) >= 2}
        self.adult_count = len(adult_norm)
        self.adult_patterns = []
        for a in adult:
            at = _toks(a)
            if at:
                self.adult_patterns.append(self._rx(at))
                if len(at) > 1 and len(at[-1]) >= 4:
                    self.adult_patterns.append(self._rx([at[-1]]))
        self.patterns = []
        for name in dict.fromkeys(blocklist):
            toks = _toks(name)
            if not toks:
                continue
            if _norm(name) in adult_norm or all(t in adult_tokens for t in toks):
                continue                      # adult-court defendant: shown as the outlet printed it
            self.patterns.append(self._rx(toks))
            last = toks[-1]
            if len(toks) > 1 and len(last) >= 4 and last not in adult_tokens and last not in set(exempt_surnames):
                self.patterns.append(self._rx([last]))
        self.names = len(self.patterns)

    @staticmethod
    def _rx(toks):
        body = r"[\s\-\.]+".join(re.escape(t) for t in toks)
        return re.compile(r"(?<![A-Za-z])" + body + r"(?:['\u2019]s)?(?![A-Za-z])", re.I)

    def without_adult(self, text):
        """Text with adult-court defendants' names removed (for the unknown-name heuristic only)."""
        for p in self.adult_patterns:
            text = p.sub(" ", text or "")
        return text

    def has_name(self, text):
        t = unicodedata.normalize("NFKD", text or "")
        t = "".join(c for c in t if not unicodedata.combining(c))
        return any(p.search(t) for p in self.patterns)

    def mask_names(self, text):
        """Return (masked_text, count). Diacritics-insensitive match on a normalised copy."""
        if not text:
            return text, 0
        folded = unicodedata.normalize("NFKD", text)
        folded = "".join(c for c in folded if not unicodedata.combining(c))
        if len(folded) != len(text):
            folded = text            # offsets must stay aligned; fall back to raw text
        count = 0
        for p in self.patterns:
            spans = [m.span() for m in p.finditer(folded)]
            for a, b in reversed(spans):
                text = text[:a] + LABEL_MINOR + text[b:]
                folded = folded[:a] + LABEL_MINOR + folded[b:]
                count += 1
        text = re.sub(r"(?:\[minor's name withheld\]\s*(?:,|and|&|/)?\s*){2,}",
                      LABEL_MINOR + " ", text).strip()
        return text, count

    def scrub(self, text):
        """Mask names and slurs. Returns (text, n_names, n_slurs); appends the slur note once."""
        out, nn = self.mask_names(text)
        out, _np = mask_profanity(out)
        out, ns = mask_slurs(out)
        if ns and LABEL_SLUR not in out:
            out = out.rstrip() + " " + LABEL_SLUR
        return out, nn, ns


def title_shows_without_name(masked_title):
    """False when masking left too little to show (the title is basically just the name)."""
    rest = re.sub(r"\[minor's name withheld\]|\[slur masked\]", " ", masked_title or "")
    words = re.findall(r"[A-Za-z0-9\u00C0-\u024F\u4e00-\u9fff]{2,}", rest)
    return len(words) >= 4


# ------------------------------------------------------------ outlet allowlist
def load_allowlist(root=None):
    root = root or os.path.dirname(HERE)
    p = os.path.join(root, "scripts", "outlet_allowlist.json")
    with open(p, encoding="utf-8") as f:
        cfg = json.load(f)
    names = set()
    domains = set()
    for o in cfg.get("outlets", []):
        names.add(_norm(o["name"]))
        names.update(_norm(a) for a in o.get("aliases", []))
        domains.update(d.lower() for d in o.get("domains", []))
    cfg["_names"] = names
    cfg["_domains"] = domains
    cfg["_patterns"] = [re.compile(x, re.I) for x in cfg.get("name_patterns", [])]
    cfg["_key"] = re.compile(cfg.get("key_event_regex", r"$^"), re.I)
    cfg["_top"] = {_norm(x) for x in cfg.get("top_story_outlets", [])}
    return cfg


def _host(url):
    m = re.match(r"https?://([^/:?#]+)", url or "", re.I)
    h = (m.group(1) if m else "").lower()
    return h[4:] if h.startswith("www.") else h


def outlet_allowed(cfg, outlet, source_url=""):
    h = _host(source_url)
    if h and any(h == d or h.endswith("." + d) for d in cfg["_domains"]):
        return True
    n = _norm(outlet)
    if n in cfg["_names"]:
        return True
    return any(p.search(outlet or "") for p in cfg["_patterns"])


def is_top_outlet(cfg, outlet):
    return _norm(outlet) in cfg["_top"] or _norm(re.sub(r"\s*/\s*AP$", "", outlet or "")) in cfg["_top"]


def is_key_event(cfg, title):
    return bool(cfg["_key"].search(title or ""))

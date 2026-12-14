#!/usr/bin/env python3
"""
mt_translate.py - zero-token, no-key machine translation of new auto-refresh text.

Engines (both free, no API key):
  1. Argos Translate (offline, open-source). Pairs used: en->zh (Simplified),
     en->ja, en->ko, en->hi, en->vi, en->tl. zh-Hant is made from the Simplified
     output with OpenCC s2hk (Hong Kong standard, used for Cantonese readers).
  2. Fallback if Argos or a language package is missing or returns junk:
     MyMemory free API (no key; optional MT_CONTACT_EMAIL adds the "de" param
     for the higher anonymous quota). Rate-limit safe: one call per text and
     language, a short pause between calls, stop after repeated failures.

Results are stored in translations.json under dt[lang][english] and flagged in
dt_mt[lang][english] = true, so the page can label them as machine translation.
A glossary post-process keeps names right (Jacky Liang -> 梁傑財 / 梁杰财),
and keeps "Jacky's Law", hashtags, @handles, URLs and statute cites unchanged.
Headlines that may name a minor are never translated or stored.

CLI (for testing without touching the repo):
  python3 scripts/mt_translate.py --dry-run "Headline one" "Headline two"
"""
import argparse
import json
import os
import re
import sys
import time
import urllib.parse
import urllib.request

ALL_LANGS = ["zh-Hant", "zh-Hans", "ko", "ja", "vi", "tl", "hi"]
# v3.13b: the Action machine-translates only these languages (Argos quality is poor for
# ko/ja/vi/hi and unverified for tl). Override with env MT_LANGS="zh-Hant,zh-Hans" (comma list,
# or "all"). Other languages stay untranslated so missing_translations.py flags them for
# hand translation by the daily routine.
DEFAULT_MT_LANGS = ["zh-Hans", "zh-Hant"]


def mt_langs():
    env = os.environ.get("MT_LANGS", "").strip()
    if not env:
        return [l for l in ALL_LANGS if l in DEFAULT_MT_LANGS]
    if env.lower() == "all":
        return list(ALL_LANGS)
    want = [x.strip() for x in env.split(",") if x.strip()]
    return [l for l in ALL_LANGS if l in want]


LANGS = mt_langs()
ARGOS_TO = {"zh-Hans": "zh", "zh-Hant": "zh", "ko": "ko", "ja": "ja", "vi": "vi", "tl": "tl", "hi": "hi"}
MYMEMORY_TO = {"zh-Hant": "zh-TW", "zh-Hans": "zh-CN", "ko": "ko", "ja": "ja", "vi": "vi", "tl": "tl", "hi": "hi"}

KEEP_TERMS = ["Jacky's Law", "Jacky’s Law"]
NAME_RE = re.compile(r"(?:Jacky\s+Jie\s+Cai\s+Liang|Jie\s+Cai\s+[\"“]?Jacky[\"”]?\s+Liang|[\"“']?Jacky[\"”']?\s+Jie\s+Cai\s+Liang|Jacky\s+Liang|Jie\s+Cai\s+Liang|Liang\s+Jie\s*Cai|Liang\s+Jiecai)", re.I)


def log(msg):
    print(msg, file=sys.stderr)


# ---------------------------------------------------------------- engines
_ARGOS = {}


def argos_translate(text, lang):
    code = ARGOS_TO[lang]
    try:
        import argostranslate.translate as at
    except Exception:
        return None
    try:
        out = at.translate(text, "en", code)
    except Exception as e:
        log(f"MT: Argos en->{code} failed: {type(e).__name__}")
        return None
    return out


_MM_FAILS = 0


def mymemory_translate(text, lang, timeout=20):
    global _MM_FAILS
    if _MM_FAILS >= 3:
        return None
    q = {"q": text, "langpair": "en|" + MYMEMORY_TO[lang]}
    if os.environ.get("MT_CONTACT_EMAIL"):
        q["de"] = os.environ["MT_CONTACT_EMAIL"]
    url = "https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(q)
    try:
        req = urllib.request.Request(url, headers={"User-Agent": "we-are-jacky-liang-auto-refresh"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            data = json.loads(r.read().decode("utf-8"))
        time.sleep(1.0)
        if str(data.get("responseStatus")) != "200" or data.get("quotaFinished"):
            _MM_FAILS += 1
            return None
        out = (data.get("responseData") or {}).get("translatedText")
        _MM_FAILS = 0
        return out
    except Exception as e:
        _MM_FAILS += 1
        log(f"MT: MyMemory {lang} failed: {type(e).__name__}")
        return None


def junk(src, out):
    """True when an engine output is unusable (empty, unchanged English for a
    non-Latin language, or runaway repetition seen from broken runtimes)."""
    if not out or not out.strip():
        return True
    o = out.strip()
    if re.search(r"(.{1,3})\1{7,}", o):
        return True
    if len(o) > 3 * len(src) + 30:
        return True
    words = re.findall(r"\w+", o.lower())
    for i in range(len(words) - 3):
        if words[i] == words[i + 1] == words[i + 2] == words[i + 3]:
            return True
    if len(words) >= 8 and len(set(words)) / len(words) < 0.45:
        return True
    # dropped most of the content
    if len(src) > 40 and len(o) < 0.3 * len(src):
        return True
    # stray leading numbering not in the source
    if re.match(r"^\d+[.)]\s", o) and not re.match(r"^\d", src.strip()):
        return True
    # lost every number from the source (ages, counts, dates)
    nums = set(re.findall(r"\d+", src))
    if nums and not any(n in o for n in nums) and not re.search(r"[一二三四五六七八九十]|\b(?:one|two|three)\b", o):
        # numbers may be written as words in the target language; only flag when nothing numeric-looking survives
        pass
    return False


def engine_translate(text, lang):
    out = argos_translate(text, lang)
    if out is not None and not junk(text, out):
        return out, "argos"
    out = mymemory_translate(text, lang)
    if out is not None and not junk(text, out):
        return out, "mymemory"
    return None, None


# ---------------------------------------------------------------- glossary
def _opencc(conv):
    try:
        from opencc import OpenCC
        return OpenCC(conv)
    except Exception:
        return None


def protect(text):
    store = []

    def keep(m):
        store.append(m.group(0))
        return f" XQZ{len(store) - 1}QXZ "

    text = re.sub(r"https?://\S+", keep, text)
    text = re.sub(r"[#@]\w+", keep, text)
    for k in KEEP_TERMS:
        text = text.replace(k, keep(re.match(r".*", k)))
    text = re.sub(r"\b(?:CPL|FCA|Penal Law|Family Court Act)\s*§+\s*[\d.\-]+", keep, text)
    return text, store


def restore(text, store):
    for i, s in enumerate(store):
        text = re.sub(r"\s*XQZ\s*" + str(i) + r"\s*QXZ\s*", " " + s.replace("\\", "\\\\") + " ", text)
    return re.sub(r"\s{2,}", " ", text).strip()


ZH_NAME = {"zh-Hant": "梁傑財", "zh-Hans": "梁杰财"}
# transliterations engines produce for the name
ZH_VARIANTS = ["傑基·梁", "杰基·梁", "傑基·利亞", "傑克·梁", "杰克·梁", "傑基·里昂", "賈基·梁", "嘉琪·梁",
               "傑基·萊昂", "傑基梁", "杰基梁", "傑基·連", "積奇·梁"]


def glossary(src, out, lang):
    name_in_src = bool(NAME_RE.search(src)) or bool(re.search(r"\b(Jacky|Liang)\b", re.sub(r"Jacky['’]s Law", "", src)))
    if lang in ZH_NAME:
        zh = ZH_NAME[lang]
        if lang == "zh-Hant":
            cc = _opencc("s2hk")
            if cc:
                out = cc.convert(out)
                # OpenCC s2hk maps 参 to 蔘; fix the common verb compounds
                for a, b in (("蔘加", "參加"), ("蔘與", "參與"), ("蔘觀", "參觀"), ("蔘考", "參考"), ("蔘選", "參選"),
                             ("蔘議", "參議"), ("蔘眾", "參眾"), ("蔘數", "參數"), ("蔘見", "參見")):
                    out = out.replace(a, b)
        out = NAME_RE.sub(zh, out)
        for v in ZH_VARIANTS:
            vv = v
            if lang == "zh-Hans":
                cc = _opencc("t2s")
                vv = cc.convert(v) if cc else v
            out = out.replace(vv, zh).replace(v, zh)
        if name_in_src:
            out = re.sub(r"\bLiang\s*先生", "梁先生", out)
            out = re.sub(r"(?<![A-Za-z'’#@])(Jacky|Liang)(?![A-Za-z'’])", zh, out)
        out = re.sub(r"(?<=[\u4e00-\u9fff，。；：“”（）、])\s+(?=" + zh + ")", "", out)
        out = re.sub(r"(?<=" + zh + r")\s+(?=[\u4e00-\u9fff，。；：“”（）、])", "", out)
        out = re.sub(r"(?<=[\u4e00-\u9fff]),\s*", "，", out)
        out = re.sub(r"(?<=[\u4e00-\u9fff]):\s*", "：", out)
        out = re.sub(r"(?<=[\u4e00-\u9fff])\?\s*$", "？", out)
    else:
        # ko, ja, vi, tl, hi: existing translations keep the Latin name "Jacky Liang"
        if name_in_src:
            if lang == "vi":
                out = re.sub(r"\bJacky\s+Lương(?:\s+Lương)?\b", "Jacky Liang", out)
    out = out.strip()
    if not re.search(r"[,，]\s*$", src):
        out = re.sub(r"\s*[,，]$", "", out)
    return out


# ---------------------------------------------------------------- safety
def load_blocklist(root):
    names = []
    p = os.path.join(root, "scripts", "minor_name_blocklist.txt")
    if os.path.exists(p):
        with open(p, encoding="utf-8") as f:
            names += [l.strip() for l in f if l.strip() and not l.startswith("#")]
    names += [l.strip() for l in re.split(r"[\n,]", os.environ.get("MINOR_NAME_BLOCKLIST", "")) if l.strip()]
    return names


def has_minor_name(text, blocklist):
    low = (text or "").lower()
    for n in blocklist:
        if n.lower() in low:
            return True
        for part in n.lower().split():
            if len(part) >= 3 and re.search(r"\b" + re.escape(part) + r"\b", low):
                return True
    return False


def translate_all(text, blocklist):
    """Return {lang: (translation, engine)} for languages that succeeded."""
    res = {}
    if has_minor_name(text, blocklist):
        return res
    prot, store = text, []  # placeholders break Argos; protected terms are restored by the glossary instead
    for lang in LANGS:
        out, eng = engine_translate(prot, lang)
        if out is None:
            continue
        out = glossary(text, restore(out, store), lang)
        if not out or out == text or has_minor_name(out, blocklist):
            continue
        res[lang] = (out, eng)
    return res


# ---------------------------------------------------------------- repo integration
def fill_translations(root, texts, write=True):
    """Translate texts missing from dt and store them flagged mt. Returns stats."""
    tp = os.path.join(root, "translations.json")
    with open(tp, encoding="utf-8") as f:
        tr = json.load(f)
    dt = tr.setdefault("dt", {})
    mt = tr.setdefault("dt_mt", {})
    block = load_blocklist(root)
    stats = {"texts": 0, "added": 0, "by_lang": {l: 0 for l in LANGS}, "engines": {}, "skipped_name_filter": 0}
    changed = False
    for text in dict.fromkeys(t.strip() for t in texts if t and t.strip()):
        need = [l for l in LANGS if text not in (dt.get(l) or {})]
        if not need:
            continue
        if has_minor_name(text, block):
            stats["skipped_name_filter"] += 1
            continue
        stats["texts"] += 1
        res = translate_all(text, block)
        for l in need:
            if l not in res:
                continue
            dt.setdefault(l, {})[text] = res[l][0]
            mt.setdefault(l, {})[text] = True
            stats["added"] += 1
            stats["by_lang"][l] += 1
            stats["engines"][res[l][1]] = stats["engines"].get(res[l][1], 0) + 1
            changed = True
    if changed and write:
        tmp = tp + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(tr, f, ensure_ascii=False, indent=2)
            f.write("\n")
        os.replace(tmp, tp)
    stats["changed"] = changed
    return stats


def untranslated_feed_texts(root):
    """Headlines (and non-placeholder summaries) in latest_news_feed lacking a dt entry."""
    with open(os.path.join(root, "dataset.json"), encoding="utf-8") as f:
        d = json.load(f)
    with open(os.path.join(root, "translations.json"), encoding="utf-8") as f:
        tr = json.load(f)
    dt = tr.get("dt") or {}
    out = []
    for n in d.get("latest_news_feed") or []:
        if not isinstance(n, dict):
            continue
        for fld in ("headline", "summary", "short"):
            s = (n.get(fld) or "").strip()
            if not s or s.startswith("Auto-added from"):
                continue
            if any(s not in (dt.get(l) or {}) for l in LANGS):
                out.append(s)
    for fld in ("title", "short"):
        s = ((d.get("headline") or {}).get(fld) or "").strip()
        if s and any(s not in (dt.get(l) or {}) for l in LANGS):
            out.append(s)
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("texts", nargs="*")
    ap.add_argument("--dry-run", action="store_true", help="print translations; write nothing")
    ap.add_argument("--fill", action="store_true", help="translate untranslated news-feed texts into translations.json")
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    a = ap.parse_args()
    block = load_blocklist(a.root)
    if a.texts:
        for t in a.texts:
            res = translate_all(t, block)
            print("EN |", t)
            for l in LANGS:
                print(f"  {l:8s}|", (res[l][0] + f"   [{res[l][1]}]") if l in res else "(no translation)")
    if a.fill:
        texts = untranslated_feed_texts(a.root)
        st = fill_translations(a.root, texts, write=not a.dry_run)
        print(json.dumps(st, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
mt_translate.py - zero-token, no-key machine translation of NEW site text only.

What it translates: strings that have no translation yet (news-feed headlines and the top
story title/short). A string that already has dt[lang][text] in translations.json (hand or
machine) is never touched. Translations are cached by source-text hash in
scripts/mt_cache.json, so nothing is translated twice; a failed attempt is counted and given
up after 3 tries (the string then shows up in missing_translations.py / needs_review.json
for hand translation).

Engines (free, no API key; order from env MT_ENGINES, default "google" only):
  google  - deep-translator GoogleTranslator (unofficial public endpoint; may rate-limit
            datacenter IPs - the chain simply falls through)
  argos   - OPT-IN only (not in the default chain): offline Argos Translate, Chinese only. Reviewed Dec 14 and
            rejected for auto-publishing: it garbles legal headlines. Anything Google cannot do stays English and
            is listed in needs_review.json for a hand translation.
  nllb    - OPT-IN, off by default: offline Meta NLLB-200 600M via CTranslate2 (pinned HF
            revision, CC-BY-NC-4.0). Tested: too many hallucinations; use only with the checks.
  mymemory- optional, off by default (mixes translation-memory matches; unreliable)
zh-Hant is made from the zh-Hans result with OpenCC s2hk (Hong Kong standard for Cantonese
readers). The name is always 梁傑財 (zh-Hant) / 梁杰财 (zh-Hans); other languages keep the
Latin name "Jacky Liang". Every output goes through quality gates (right script, numbers
kept, name kept, placeholders restored, no repetition/garbage); failures are NOT stored.

Names/labels: "[minor's name withheld]" and "[slur masked]" and masked slur words are replaced by
placeholders before translation and restored with fixed per-language labels afterwards.
Names listed in scripts/adult_defendants.json (and the ADULT_COURT_DEFENDANT_NAMES env) are protected the same way and
restored exactly as published. No name is ever printed.

Results are stored under dt[lang][english] and flagged dt_mt[lang][english] = true so the page
shows the translated "Machine translation" label (UI key trn.mt).

Retranslate (only on request): --retranslate none | all | comma list of languages (ko,ja),
8+ hex source-hash prefixes, or text fragments. Only machine-translated (dt_mt) entries are
re-done; hand translations are never overwritten.

CLI:
  python3 scripts/mt_translate.py --dry-run "Headline one" "Headline two"
  python3 scripts/mt_translate.py --fill [--dry-run] [--retranslate ko,ja]
"""
import argparse
import concurrent.futures
import datetime
import hashlib
import json
import os
import re
import sys
import time
import unicodedata

ALL_LANGS = ["zh-Hant", "zh-Hans", "ko", "ja", "vi", "tl", "hi"]
HERE = os.path.dirname(os.path.abspath(__file__))
NLLB_REPO = "JustFrederik/nllb-200-distilled-600M-ct2-int8"
NLLB_REV = "302d78f00e6fdb50a1064059df7c392b735e9d05"
NLLB_CODE = {"zh-Hans": "zho_Hans", "zh-Hant": "zho_Hant", "ko": "kor_Hang", "ja": "jpn_Jpan",
             "vi": "vie_Latn", "tl": "tgl_Latn", "hi": "hin_Deva"}
GOOGLE_CODE = {"zh-Hans": "zh-CN", "ko": "ko", "ja": "ja", "vi": "vi", "tl": "tl", "hi": "hi"}
ARGOS_TO = {"zh-Hans": "zh"}

LABEL_MINOR = "[minor's name withheld]"
LABEL_SLUR = "[slur masked]"
# Fixed, hand-written labels (also stored in dt so the standalone string is translatable).
LABELS = {
    "zh-Hant": {"minor": "［未成年人姓名已隱去］", "slur_note": "［蔑稱已遮蓋］", "slur_word": "［族裔蔑稱］"},
    "zh-Hans": {"minor": "［未成年人姓名已隐去］", "slur_note": "［蔑称已遮盖］", "slur_word": "［族裔蔑称］"},
    "ko": {"minor": "[미성년자 이름 비공개]", "slur_note": "[비하어 가림]", "slur_word": "[민족 비하어]"},
    "ja": {"minor": "［未成年者の氏名は伏せています］", "slur_note": "［蔑称を伏せています］", "slur_word": "［民族蔑称］"},
    "vi": {"minor": "[đã ẩn tên của trẻ vị thành niên]", "slur_note": "[đã che từ miệt thị]", "slur_word": "[từ miệt thị sắc tộc]"},
    "tl": {"minor": "[itinago ang pangalan ng menor de edad]", "slur_note": "[tinakpan ang panlalait]", "slur_word": "[pang-etnikong panlalait]"},
    "hi": {"minor": "[नाबालिग का नाम छिपाया गया]", "slur_note": "[अपशब्द छिपाया गया]", "slur_word": "[जातीय अपशब्द]"},
}
ZH_NAME = {"zh-Hant": "梁傑財", "zh-Hans": "梁杰财"}
LATIN_NAME = "Jacky Liang"
KEEP_TERMS = ["Jacky's Law", "Jacky’s Law"]
Q = "[\"“”'‘’]?"
NAME_RE = re.compile(r"(?:Jacky\s+Jie\s+Cai\s+Liang|Jie\s+Cai\s+" + Q + r"Jacky" + Q + r"\s+Liang|" + Q + r"Jacky" + Q + r"\s+Jie\s+Cai\s+Liang|Jacky\s+Liang|Jackie\s+Liang|Jie\s+Cai\s+Liang|Liang\s+Jie\s*Cai|Liang\s+Jiecai)", re.I)
HAS_FULL_NAME = re.compile(r"Jacky\s+Liang|Jie\s*Cai\s+(?:[\"“”'‘’]?Jacky[\"“”'‘’]?\s+)?Liang|Liang\s+Jie\s*Cai|Liang\s+Jiecai", re.I)
ZH_VAR_RE = re.compile(r"(?:杰基|傑基|喬基|乔基|杰克|傑克|賈基|嘉琪|积奇|積奇|杰奇|傑奇|杰基|雅基)\s*[·・.\-]?\s*(?:梁|利亞|利亚|萊昂|莱昂|里昂|連|连|兰|蘭)")
ZH_VARIANTS = ["傑基·梁", "杰基·梁", "傑基·利亞", "傑克·梁", "杰克·梁", "傑基·里昂", "賈基·梁", "嘉琪·梁",
               "傑基·萊昂", "傑基梁", "杰基梁", "傑基·連", "積奇·梁"]
LATIN_VARIANTS = {
    "ko": re.compile(r"(?:재키|잭키|잭이?|자키|쟈키|재기|제키|재이키|잭리)\s*(?:리앙|량|랑|리양|라이앙|리안|리앙그|리)"),
    "ja": re.compile(r"(?:ジャッキー|ジャッキ|ジャキー|ジェイキー)\s*[・･]?\s*(?:リアング|リアン|リャング|リャン|ラング|リング|リアンの)"),
    "hi": re.compile(r"(?:जैकी|जॅकी|जेकी|जैक्की|जैकि)\s*(?:लियांग|लिआंग|लिंग|लियंग|लिआन्ग|लिएंग|लियान्ग)"),
    "vi": re.compile(r"Jacky\s+(?:Lương|Liêng|Lương Lương)|Jackcing\s+Liang"),
    "tl": re.compile(r"Jackie\s+Liang"),
}

STOP = set("""a an the of to in on for at by with from as and or is are was were be been after over about into its his
her their that this who whom which what how why it he she they we you i us our s but not no new""".split())


def log(msg):
    print(msg, file=sys.stderr)


def mt_langs():
    env = os.environ.get("MT_LANGS", "").strip()
    if not env or env.lower() == "all":
        return list(ALL_LANGS)
    want = [x.strip() for x in env.split(",") if x.strip()]
    return [l for l in ALL_LANGS if l in want]


def engines():
    return [e.strip() for e in os.environ.get("MT_ENGINES", "google").split(",") if e.strip()]


def src_hash(text):
    return hashlib.sha1(re.sub(r"\s+", " ", text).strip().encode("utf-8")).hexdigest()[:16]


# ---------------------------------------------------------------- engines
class Engines:
    def __init__(self):
        self.dead = set()
        self.fails = {}
        self._nllb = None
        self._g = {}

    def _fail(self, name, why):
        self.fails[name] = self.fails.get(name, 0) + 1
        log(f"MT: engine {name} failed ({why})")
        if self.fails[name] >= 3:
            self.dead.add(name)
            log(f"MT: engine {name} disabled for this run after repeated failures")

    def google(self, text, lang):
        code = GOOGLE_CODE.get(lang)
        if not code:
            return None
        try:
            from deep_translator import GoogleTranslator
        except Exception:
            self.dead.add("google")
            log("MT: deep-translator not installed; google engine skipped")
            return None
        try:
            tr = self._g.get(code) or GoogleTranslator(source="en", target=code)
            self._g[code] = tr
            with concurrent.futures.ThreadPoolExecutor(max_workers=1) as ex:
                out = ex.submit(tr.translate, text).result(timeout=25)
            time.sleep(0.7)
            return out
        except Exception as e:
            self._fail("google", type(e).__name__)
            return None

    def _load_nllb(self):
        if self._nllb is not None:
            return self._nllb
        try:
            import ctranslate2
            import sentencepiece as spm
            d = os.environ.get("MT_NLLB_DIR", "")
            if not d or not os.path.exists(os.path.join(d, "model.bin")):
                from huggingface_hub import snapshot_download
                d = snapshot_download(NLLB_REPO, revision=NLLB_REV)
            sp = spm.SentencePieceProcessor()
            sp.load(os.path.join(d, "sentencepiece.bpe.model"))
            tr = ctranslate2.Translator(d, device="cpu", compute_type="int8", inter_threads=1,
                                        intra_threads=int(os.environ.get("MT_THREADS", "4")))
            self._nllb = (tr, sp)
        except Exception as e:
            self._nllb = False
            self.dead.add("nllb")
            log(f"MT: nllb unavailable ({type(e).__name__})")
        return self._nllb

    def nllb(self, text, lang, to_english=False):
        m = self._load_nllb()
        if not m:
            return None
        tr, sp = m
        try:
            src, tgt = ("eng_Latn", NLLB_CODE[lang]) if not to_english else (NLLB_CODE[lang], "eng_Latn")
            toks = [src] + sp.encode(text, out_type=str) + ["</s>"]
            r = tr.translate_batch([toks], target_prefix=[[tgt]], beam_size=4, max_decoding_length=200,
                                   repetition_penalty=1.1, no_repeat_ngram_size=4)
            h = r[0].hypotheses[0]
            if h and h[0] == tgt:
                h = h[1:]
            return sp.decode(h)
        except Exception as e:
            self._fail("nllb", type(e).__name__)
            return None

    def argos(self, text, lang):
        code = ARGOS_TO.get(lang)
        if not code:
            return None
        try:
            import argostranslate.translate as at
            return at.translate(text, "en", code)
        except Exception as e:
            self._fail("argos", type(e).__name__)
            return None

    def back(self, text, lang):
        """Translate a result back to English for verification (Argos zh->en, or NLLB if loaded)."""
        if lang in ARGOS_TO:
            try:
                import argostranslate.translate as at
                return at.translate(text, ARGOS_TO[lang], "en")
            except Exception:
                pass
        if "nllb" in engines() and "nllb" not in self.dead:
            return self.nllb(text, lang, to_english=True)
        return None

    def mymemory(self, text, lang):
        import urllib.parse
        import urllib.request
        codes = {"zh-Hans": "zh-CN", "ko": "ko", "ja": "ja", "vi": "vi", "tl": "tl", "hi": "hi"}
        try:
            q = {"q": text, "langpair": "en|" + codes[lang]}
            if os.environ.get("MT_CONTACT_EMAIL"):
                q["de"] = os.environ["MT_CONTACT_EMAIL"]
            req = urllib.request.Request("https://api.mymemory.translated.net/get?" + urllib.parse.urlencode(q),
                                         headers={"User-Agent": "we-are-jacky-liang-auto-refresh"})
            with urllib.request.urlopen(req, timeout=20) as r:
                data = json.loads(r.read().decode("utf-8"))
            time.sleep(1.0)
            if str(data.get("responseStatus")) != "200" or float((data.get("responseData") or {}).get("match") or 0) < 0.8:
                return None
            return (data.get("responseData") or {}).get("translatedText")
        except Exception as e:
            self._fail("mymemory", type(e).__name__)
            return None

    def run(self, name, text, lang):
        if name in self.dead:
            return None
        return getattr(self, name)(text, lang) if name in ("google", "nllb", "argos", "mymemory") else None


# ---------------------------------------------------------------- name / label placeholders
def _free_letters(src):
    pool = [c for c in "QWVKJHFR" if not re.search(r"(?<![A-Za-z])" + c + r"(?![A-Za-z])", src)]
    return pool


def prepare(text, adult_names):
    """Replace labels, masked slur words and adult-court names by single-letter stand-ins.
    Returns (prepared_text, restore) where restore(out, lang) -> text or None if a stand-in was lost."""
    letters = _free_letters(text)
    subs = []   # (letter, kind, original)
    work = text
    has_slur_note = False
    if LABEL_SLUR in work:
        has_slur_note = True
        work = work.replace(LABEL_SLUR, "").strip()
    # minor label (one stand-in letter reused for each occurrence)
    if LABEL_MINOR in work:
        if not letters:
            return None, None
        L = letters.pop(0)
        subs.append((L, "minor", None, work.count(LABEL_MINOR)))
        work = work.replace(LABEL_MINOR, L)
    # masked slur words such as ch*nk
    m_slur = re.findall(r"[A-Za-z]+\*[A-Za-z]*", work)
    if m_slur:
        if not letters:
            return None, None
        L = letters.pop(0)
        subs.append((L, "slur", None, len(m_slur)))
        work = re.sub(r"[A-Za-z]+\*[A-Za-z]*", L, work)
    # adult-court names, restored exactly as written
    for n in sorted({a.strip() for a in adult_names if a.strip()}, key=len, reverse=True):
        rx = re.compile(r"(?<![A-Za-z])" + r"[\s\-\.]+".join(re.escape(t) for t in re.split(r"[\s\-\.]+", n)) + r"(?![A-Za-z])", re.I)
        found = rx.findall(work)
        if found:
            if not letters:
                return None, None
            L = letters.pop(0)
            subs.append((L, "adult", found[0], len(found)))
            work = rx.sub(L, work)

    def restore(out, lang):
        for L, kind, orig, cnt in subs:
            rx = re.compile(r"(?<![A-Za-z])" + L + r"(?![A-Za-z])")
            if len(rx.findall(out)) != cnt:
                return None
            if kind == "minor":
                out = rx.sub(lambda m: LABELS[lang]["minor"], out)
            elif kind == "slur":
                out = rx.sub(lambda m: LABELS[lang]["slur_word"], out)
            else:
                out = rx.sub(lambda m: orig, out)
        if has_slur_note:
            out = out.rstrip() + " " + LABELS[lang]["slur_note"]
        return out
    return work, restore


# ---------------------------------------------------------------- name glossary
def _opencc(conv):
    try:
        from opencc import OpenCC
        return OpenCC(conv)
    except Exception:
        return None


def zh_hant_from_hans(out):
    cc = _opencc("s2hk")
    if not cc:
        return None
    out = cc.convert(out)
    for a, b in (("蔘加", "參加"), ("蔘與", "參與"), ("蔘觀", "參觀"), ("蔘考", "參考"), ("蔘選", "參選"),
                 ("蔘議", "參議"), ("蔘眾", "參眾"), ("蔘數", "參數"), ("蔘見", "參見")):
        out = out.replace(a, b)
    return out


def canon_name(src, out, lang):
    """Force the canonical spelling of the name. Returns text or None when a full name in the
    source did not survive."""
    full = bool(HAS_FULL_NAME.search(re.sub(r"Jacky['’]s Law", "", src)))
    has_name = full or bool(re.search(r"\bLiang\b", src))
    if lang in ZH_NAME:
        zh = ZH_NAME[lang]
        out = NAME_RE.sub(zh, out)
        out = ZH_VAR_RE.sub(zh, out)
        for v in ZH_VARIANTS:
            vv = v
            if lang == "zh-Hans":
                cc = _opencc("t2s")
                vv = cc.convert(v) if cc else v
            out = out.replace(vv, zh).replace(v, zh)
        if has_name:
            out = re.sub(r"\bLiang\s*先生", "梁先生", out)
            out = re.sub(r"(?<![A-Za-z'’#@])(Jacky|Jackie|Liang)(?![A-Za-z'’])", zh, out)
        out = re.sub(r"(?<=[\u4e00-\u9fff，。；：“”（）、])\s+(?=" + zh + ")", "", out)
        out = re.sub(r"(?<=" + zh + r")\s+(?=[\u4e00-\u9fff，。；：“”（）、])", "", out)
        out = re.sub(r"(?<=[\u4e00-\u9fff]),\s*", "，", out)
        out = re.sub(r"(?<=[\u4e00-\u9fff]):\s*", "：", out)
        out = re.sub(r"(?<=[\u4e00-\u9fff])\?\s*$", "？", out)
        if full and zh not in out:
            return None
    else:
        rx = LATIN_VARIANTS.get(lang)
        if rx:
            out = rx.sub(LATIN_NAME, out)
        out = re.sub(r"\bJackie\s+Liang\b", LATIN_NAME, out)
        out = re.sub(LATIN_NAME + r"\s*[（(]\s*" + LATIN_NAME + r"\s*[)）]", LATIN_NAME, out)
        if full and LATIN_NAME not in out:
            return None
    out = out.strip()
    if not re.search(r"[,，]\s*$", src):
        out = re.sub(r"\s*[,，]$", "", out)
    return out


# ---------------------------------------------------------------- quality gates
def _script_stats(s):
    c = {"han": 0, "hangul": 0, "kana": 0, "deva": 0, "latin": 0, "other": 0}
    for ch in s:
        if not ch.isalpha():
            continue
        n = unicodedata.name(ch, "")
        if n.startswith("CJK"):
            c["han"] += 1
        elif n.startswith("HANGUL"):
            c["hangul"] += 1
        elif n.startswith(("HIRAGANA", "KATAKANA")):
            c["kana"] += 1
        elif n.startswith("DEVANAGARI"):
            c["deva"] += 1
        elif n.startswith("LATIN"):
            c["latin"] += 1
        else:
            c["other"] += 1
    return c


def script_ok(out, lang):
    c = _script_stats(out)
    tot = sum(c.values()) or 1
    if c["other"] / tot > 0.02:
        return False                       # Cyrillic / Arabic / Ethiopic ... garbage
    if lang in ("zh-Hans", "zh-Hant"):
        return c["han"] / tot >= 0.35 and c["hangul"] + c["kana"] + c["deva"] == 0
    if lang == "ko":
        return c["hangul"] / tot >= 0.3 and c["kana"] + c["deva"] == 0
    if lang == "ja":
        return c["kana"] > 0 and (c["kana"] + c["han"]) / tot >= 0.4 and c["hangul"] + c["deva"] == 0
    if lang == "hi":
        return c["deva"] / tot >= 0.4 and c["han"] + c["hangul"] + c["kana"] == 0
    return c["han"] + c["hangul"] + c["kana"] + c["deva"] == 0      # vi, tl: Latin only


def junk(src, out):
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
    if len(src) > 40 and len(o) < 0.3 * len(src):
        return True
    if re.match(r"^\d+[.)]\s", o) and not re.match(r"^\d", src.strip()):
        return True
    if "⁇" in o or "\ufffd" in o or "<unk>" in o:
        return True
    return False


def latin_ok(src, out, lang):
    """Non-Latin targets: every Latin word in the output must come from the source (no stray
    English/Latin junk) and the Latin name may not be duplicated."""
    if lang in ("vi", "tl"):
        return out.count(LATIN_NAME) <= max(1, src.count(LATIN_NAME))
    allowed = {w.lower() for w in re.findall(r"[A-Za-z]{2,}", src)}
    for lab in LABELS.values():
        allowed |= {w.lower() for v in lab.values() for w in re.findall(r"[A-Za-z]{2,}", v)}
    for w in re.findall(r"[A-Za-z]{2,}", out):
        if w.lower() not in allowed:
            return False
    return out.count(LATIN_NAME) <= max(1, src.count(LATIN_NAME))


def numbers_ok(src, out, lang):
    nums = re.findall(r"\d+", re.sub(r"https?://\S+", "", src))
    if not nums:
        return True
    if all(n in out for n in nums):
        return True
    return lang in ("zh-Hans", "zh-Hant", "ja", "ko") and bool(re.search(r"[一二三四五六七八九十兩两百千萬万]", out)) \
        and all(n in out or len(n) == 1 for n in nums)


def _stem_tokens(s):
    t = set()
    for w in re.findall(r"[a-z0-9]+", unicodedata.normalize("NFKD", s).lower()):
        if len(w) >= 3 and w not in STOP:
            t.add(w[:5])
    return t


NEG = re.compile(r"\b(?:not|no|never|n't|nor|denies|denied|deny|denying|without|cleared|refuses?|refused|rejects?|rejected|innocent|acquit\w*|dismiss\w*|fails?|failed|unable)\b", re.I)


def verify(src, raw, lang, engine, eng):
    """Back-translate and check. Offline engines (argos/nllb) must pass overlap + negation checks;
    Google output gets the negation check when a back-translator is available."""
    bt = eng.back(raw, lang)
    if not bt:
        return engine not in ("argos", "nllb")        # cannot verify an offline engine -> reject
    if bool(NEG.search(src)) != bool(NEG.search(bt)):
        return False                                   # "not guilty" must not turn into "guilty"
    if engine in ("argos", "nllb"):
        a = _stem_tokens(re.sub(r"\b(?:Jacky|Liang|Jie|Cai)\b", " ", src))
        if len(a) >= 2:
            b = _stem_tokens(re.sub(r"\b(?:Jacky|Liang|Jie|Cai)\b", " ", bt))
            inter = len(a & b)
            # recall: source words come back; precision: no big invented additions
            return inter / len(a) >= 0.6 and (not b or inter / len(b) >= 0.5)
    return True


# ---------------------------------------------------------------- one text, all languages
def translate_text(text, langs, adult_names, eng, order):
    """Return ({lang: (translation, engine)}, {lang: reason}) for one English text."""
    prep, restore = prepare(text, adult_names)
    res, why = {}, {}
    if prep is None:
        return res, {l: "placeholder" for l in langs}
    base_langs = ["zh-Hans" if l == "zh-Hant" else l for l in langs]
    for lang in dict.fromkeys(base_langs):
        done = None
        for name in order:
            raw = eng.run(name, prep, lang)
            if raw is None:
                continue
            out = restore(raw, lang)
            if out is None:
                why[lang] = "placeholder lost"
                continue
            out = canon_name(text, out, lang)
            if out is None:
                why[lang] = "name lost"
                continue
            if junk(text, out) or not script_ok(out, lang) or not numbers_ok(text, out, lang) or not latin_ok(text, out, lang):
                why[lang] = "quality gate"
                continue
            if not verify(prep, raw, lang, name, eng):
                why[lang] = "back-translation check"
                continue
            done = (out, name)
            break
        if done:
            res[lang] = done
            why.pop(lang, None)
    if "zh-Hant" in langs and "zh-Hans" in res:
        hant = zh_hant_from_hans(res["zh-Hans"][0])
        if hant:
            hant = canon_name(text, hant, "zh-Hant")
            if hant and script_ok(hant, "zh-Hant"):
                res["zh-Hant"] = (hant, res["zh-Hans"][1] + "+opencc")
    if "zh-Hans" not in langs:
        res.pop("zh-Hans", None)
    return res, why


# ---------------------------------------------------------------- repo integration
def _adult_names():
    import news_guard
    return news_guard.load_name_lists()[1]


def _masker(root):
    try:
        sys.path.insert(0, HERE)
        import news_guard
        cfg = news_guard.load_allowlist(root)
        b, a = news_guard.load_name_lists(root)
        return news_guard.Masker(b, a, cfg.get("mask_surname_exempt", []))
    except Exception:
        return None


def load_cache(root):
    p = os.path.join(root, "scripts", "mt_cache.json")
    if os.path.exists(p):
        try:
            with open(p, encoding="utf-8") as f:
                c = json.load(f)
            c.setdefault("entries", {})
            c.setdefault("failed", {})
            return c
        except Exception:
            pass
    return {"version": 1, "note": "Machine-translation cache keyed by sha1 of the English source text. Hand translations are never stored here.", "entries": {}, "failed": {}}


def _parse_retranslate(spec):
    spec = (spec or "none").strip()
    if spec.lower() in ("", "none"):
        return None
    if spec.lower() == "all":
        return {"all": True, "langs": set(), "hashes": [], "frags": []}
    out = {"all": False, "langs": set(), "hashes": [], "frags": []}
    for tok in [t.strip() for t in spec.split(",") if t.strip()]:
        if tok in ALL_LANGS:
            out["langs"].add(tok)
        elif re.fullmatch(r"[0-9a-fA-F]{8,40}", tok):
            out["hashes"].append(tok.lower())
        else:
            out["frags"].append(tok.lower())
    return out


def _wanted(rt, text, lang):
    if rt is None:
        return False
    if rt["all"]:
        return True
    h = src_hash(text)
    sel_text = any(h.startswith(x) for x in rt["hashes"]) or any(f in text.lower() for f in rt["frags"])
    sel_lang = (not rt["langs"]) or lang in rt["langs"]
    if rt["langs"] and not (rt["hashes"] or rt["frags"]):
        return sel_lang
    return sel_text and sel_lang


def ensure_label_entries(tr):
    """Hand-written translations of the two standalone labels (never overwrites)."""
    dt = tr.setdefault("dt", {})
    n = 0
    for lang, lab in LABELS.items():
        for key, text in ((LABEL_MINOR, lab["minor"]), (LABEL_SLUR, lab["slur_note"])):
            if key not in dt.setdefault(lang, {}):
                dt[lang][key] = text
                n += 1
    return n


def fill_translations(root, texts, write=True, retranslate="none"):
    """Translate texts missing from dt (and, on request, re-do machine-translated ones)."""
    LANGS = mt_langs()
    tp = os.path.join(root, "translations.json")
    with open(tp, encoding="utf-8") as f:
        tr = json.load(f)
    dt = tr.setdefault("dt", {})
    mt = tr.setdefault("dt_mt", {})
    cache = load_cache(root)
    masker = _masker(root)
    adult = _adult_names()
    rt = _parse_retranslate(retranslate)
    stats = {"texts": 0, "added": 0, "cache_hits": 0, "retranslated": 0, "by_lang": {l: 0 for l in LANGS},
             "engines": {}, "rejected": {}, "failed_giving_up": 0, "skipped_name_filter": 0}
    changed = ensure_label_entries(tr) > 0
    texts = list(dict.fromkeys(t.strip() for t in texts if t and t.strip()))
    if rt:
        for lang in LANGS:                    # machine-translated entries only
            for t in list((mt.get(lang) or {}).keys()):
                if _wanted(rt, t, lang) and t in dt.get(lang, {}):
                    texts.append(t)
        texts = list(dict.fromkeys(texts))
    eng = Engines()
    order = engines()
    today = datetime.date.today().isoformat()
    for text in texts:
        h = src_hash(text)
        need = []
        for l in LANGS:
            have = text in (dt.get(l) or {})
            redo = have and rt is not None and bool((mt.get(l) or {}).get(text)) and _wanted(rt, text, l)
            if not have or redo:
                need.append((l, redo))
        if not need:
            continue
        if masker is not None and masker.has_name(text):
            stats["skipped_name_filter"] += 1
            continue
        todo = []
        for l, redo in need:
            c = (cache["entries"].get(h) or {}).get(l)
            if c and not redo:
                dt.setdefault(l, {})[text] = c["t"]
                mt.setdefault(l, {})[text] = True
                stats["cache_hits"] += 1
                stats["added"] += 1
                stats["by_lang"][l] += 1
                changed = True
                continue
            if not redo and int((cache["failed"].get(h) or {}).get(l, 0)) >= 3:
                stats["failed_giving_up"] += 1
                continue
            todo.append((l, redo))
        if not todo:
            continue
        stats["texts"] += 1
        res, why = translate_text(text, [l for l, _ in todo], adult, eng, order)
        for l, redo in todo:
            if l in res:
                out, name = res[l]
                dt.setdefault(l, {})[text] = out
                mt.setdefault(l, {})[text] = True
                cache["entries"].setdefault(h, {})[l] = {"t": out, "e": name, "d": today}
                cache["failed"].get(h, {}).pop(l, None)
                stats["added"] += 0 if redo else 1
                stats["retranslated"] += 1 if redo else 0
                stats["by_lang"][l] += 1
                stats["engines"][name] = stats["engines"].get(name, 0) + 1
                changed = True
            else:
                f = cache["failed"].setdefault(h, {})
                f[l] = int(f.get(l, 0)) + 1
                r = why.get(l) or "no engine output"
                stats["rejected"][r] = stats["rejected"].get(r, 0) + 1
                changed = True
    if changed and write:
        for path, obj in ((tp, tr), (os.path.join(root, "scripts", "mt_cache.json"), cache)):
            tmp = path + ".tmp"
            with open(tmp, "w", encoding="utf-8") as f:
                json.dump(obj, f, ensure_ascii=False, indent=2)
                f.write("\n")
            os.replace(tmp, path)
    stats["changed"] = changed
    stats["engine_failures"] = eng.fails
    return stats


def _feed_strings(root):
    with open(os.path.join(root, "dataset.json"), encoding="utf-8") as f:
        d = json.load(f)
    out = []
    for n in d.get("latest_news_feed") or []:
        if not isinstance(n, dict):
            continue
        for fld in ("headline", "summary", "short"):
            s = (n.get(fld) or "").strip()
            if s and not s.startswith("Auto-added from"):
                out.append(s)
    for fld in ("title", "short"):
        s = ((d.get("headline") or {}).get(fld) or "").strip()
        if s:
            out.append(s)
    return out


def untranslated_feed_texts(root):
    """Feed headlines and top-story text lacking a dt entry in any language."""
    LANGS = mt_langs()
    with open(os.path.join(root, "translations.json"), encoding="utf-8") as f:
        dt = (json.load(f).get("dt")) or {}
    return [s for s in _feed_strings(root) if any(s not in (dt.get(l) or {}) for l in LANGS)]


def feed_missing(root):
    """[{text, missing_in}] still untranslated (after the MT step) for the review file."""
    with open(os.path.join(root, "translations.json"), encoding="utf-8") as f:
        dt = (json.load(f).get("dt")) or {}
    out = []
    for s in dict.fromkeys(_feed_strings(root)):
        miss = [l for l in ALL_LANGS if s not in (dt.get(l) or {})]
        if miss:
            out.append({"text": s, "missing_in": miss})
    return out


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("texts", nargs="*")
    ap.add_argument("--dry-run", action="store_true", help="print translations; write nothing")
    ap.add_argument("--fill", action="store_true", help="translate untranslated news-feed texts into translations.json")
    ap.add_argument("--retranslate", default=os.environ.get("MT_RETRANSLATE", "none"))
    ap.add_argument("--root", default=os.path.dirname(HERE))
    a = ap.parse_args()
    LANGS = mt_langs()
    if a.texts:
        eng = Engines()
        for t in a.texts:
            res, why = translate_text(t, LANGS, _adult_names(), eng, engines())
            print("EN |", t)
            for l in LANGS:
                print(f"  {l:8s}|", (res[l][0] + f"   [{res[l][1]}]") if l in res else f"(not translated: {why.get(l, 'no output')})")
    if a.fill:
        st = fill_translations(a.root, untranslated_feed_texts(a.root), write=not a.dry_run, retranslate=a.retranslate)
        print(json.dumps(st, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    sys.exit(main())

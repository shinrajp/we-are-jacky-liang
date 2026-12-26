#!/usr/bin/env python3
"""
missing_translations.py - list dataset.json strings that have no entry in the
"dt" dictionary of translations.json, so new text (e.g. auto-added headlines)
can be translated cheaply by the daily routine.

Stdlib only. Read-only: never writes any file.

Usage:
  python3 scripts/missing_translations.py                 # JSON to stdout
  python3 scripts/missing_translations.py --root DIR      # other site directory
  python3 scripts/missing_translations.py --all           # also list untranslated
                                                          # strings from fields that
                                                          # are normally not translated
  python3 scripts/missing_translations.py --summary       # counts only (to stderr too)

Output JSON:
  {"languages": [...],
   "missing": [{"text": "...", "fields": ["headline"], "missing_in": ["zh-Hans", ...],
                "kind": "headline" | "text"}],
   "counts": {...}}

A string counts as translated for a language when dt[lang] has it as a key, or
when the English UI dictionary (translations.json "en") maps some key to it and
that language has its own value for the key. Headlines and quotes are shown in
English on purpose with a translation underneath; they are still listed when no
translation exists, because the translation underneath needs a dt entry.
"""
import argparse
import json
import os
import re
import sys

LANGS = ["zh-Hans", "zh-Hant", "ko", "ja", "vi", "tl", "hi"]

# Fields whose strings are identifiers, URLs, file paths, names of outlets or
# machine values; they are not translated and are skipped unless --all is given.
SKIP_FIELDS = {
    "id", "url", "source_url", "href", "handle", "file", "original_file", "path",
    "relative_path", "sha256", "review_status", "timezone", "date", "dates",
    "window", "auto_added_at", "last_updated", "outlet", "source_name",
    "sourceName", "platform", "state", "year", "party", "name", "thumb_ref", "auto", "icon", "figures", "link_anchor", "source_label", "post_url", "as_of", "anchor", "courthouse_anchor", "prior_anchor", "poster", "youtube_id",
}
URLISH = re.compile(r"^(https?:|data:|\./|/|#|assets/)")
DATEISH = re.compile(r"^\d{4}-\d{2}-\d{2}")
# Lines the page translates by itself, whatever the figures or dates are: the GoFundMe lines (DTM in
# template.html) and "Dec 26, 2026, 7:53 AM PT" timestamps (dtDates). They need no dt entry.
_D = r"[A-Z][a-z]{2} \d{1,2}"
AUTO_TRANSLATED = re.compile(
    r"^(?:\$[\d,]+ GoFundMe \(page, " + _D + r"\)"
    r"|\$[\d,]+ raised of \$[\d.,]+[KMB]? goal \(page retrieved " + _D + r", \d{4}\)"
    r"|About [\d.,]+[KM]? donations \(GoFundMe page, " + _D + r"; exact count [\d,]+\)"
    r"|" + _D + r", \d{4}, \d{1,2}:\d{2} [AP]M PT)$")


def collect(obj, key, out):
    if isinstance(obj, dict):
        for k, v in obj.items():
            collect(v, k, out)
    elif isinstance(obj, list):
        for v in obj:
            collect(v, key, out)
    elif isinstance(obj, str):
        s = obj.strip()
        if len(s) < 3 or URLISH.match(s) or DATEISH.match(s):
            return
        if not re.search(r"[A-Za-z]{3}", s):
            return
        out.setdefault(s, set()).add(key or "")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--all", action="store_true")
    ap.add_argument("--summary", action="store_true")
    a = ap.parse_args()

    with open(os.path.join(a.root, "dataset.json"), encoding="utf-8") as f:
        data = json.load(f)
    with open(os.path.join(a.root, "translations.json"), encoding="utf-8") as f:
        tr = json.load(f)
    dt = tr.get("dt") or {}
    langs = [l for l in LANGS if l in dt] or sorted(dt)

    # strings covered by the keyed UI dictionary
    keyed = {l: set() for l in langs}
    for k, v in (tr.get("en") or {}).items():
        if isinstance(v, str):
            for l in langs:
                lv = (tr.get(l) or {}).get(k)
                if isinstance(lv, str) and lv != v:
                    keyed[l].add(v.strip())

    found = {}
    collect(data, "", found)

    missing = []
    skipped = 0
    for s, fields in found.items():
        if not a.all and fields and fields <= SKIP_FIELDS:
            skipped += 1
            continue
        if not a.all and AUTO_TRANSLATED.match(s):
            skipped += 1
            continue
        miss = [l for l in langs if s not in (dt.get(l) or {}) and s not in keyed[l]]
        if miss:
            missing.append({
                "text": s,
                "fields": sorted(fields),
                "missing_in": miss,
                "kind": "headline" if "headline" in fields else "text",
            })
    # v3.13: explicit check of the fields readers see as English + translation line:
    # news-feed headlines and summaries (including auto_added items), latest/top story
    # title and short, timeline titles. Reported separately so the daily routine
    # catches a headline the generic scan might skip.
    rendered = []
    def need(s, where):
        s = (s or "").strip() if isinstance(s, str) else ""
        if not s or s.startswith("Auto-added from"):
            return
        miss = [l for l in langs if s not in (dt.get(l) or {}) and s not in keyed[l]]
        if miss:
            rendered.append({"text": s, "where": where, "missing_in": miss})
    for i, n in enumerate(data.get("latest_news_feed") or []):
        if isinstance(n, dict):
            tag = "latest_news_feed[%d]" % i + (" auto_added" if n.get("auto_added") else "")
            need(n.get("headline"), tag + ".headline")
            need(n.get("summary"), tag + ".summary")
            need(n.get("short"), tag + ".short")
    hl = data.get("headline") or {}
    if isinstance(hl, dict):
        need(hl.get("title"), "headline.title")
        need(hl.get("short"), "headline.short")
    for i, e in enumerate(data.get("case_timeline") or []):
        if isinstance(e, dict):
            need(e.get("title"), "case_timeline[%d].title" % i)
    # Verdict subheadings: the fact-check card shows only the part of "verdict" after the
    # dash (e.g. "FALSE — NO EVIDENCE OFFERED" renders "NO EVIDENCE OFFERED"), looked up on
    # its own in dt. A translation of the whole verdict string does not cover it, so check
    # the remainder separately. Keep this regex identical to fcVerdict() in template.html.
    verdict_rest = []
    # Label-agnostic: whatever the verdict label is (FALSE, NEEDS CONTEXT, CONTEXT, or a new
    # one), the subheading is the text after the first dash separator. This mirrors what
    # fcVerdict() in template.html renders for every recognised label, and also catches
    # labels the renderer does not know yet.
    VRX = re.compile(r"^(.+?)\s*[\u2014\u2013]\s*(.+)$|^(.+?)\s+-\s+(.+)$", re.S)
    for i, x in enumerate(data.get("fact_check_rebuttals") or []):
        if not isinstance(x, dict) or not isinstance(x.get("verdict"), str):
            continue
        m = VRX.match(x["verdict"].strip())
        rest = ((m.group(2) if m.group(1) is not None else m.group(4)) or "").strip() if m else ""
        if not rest:
            continue
        miss = [l for l in langs if rest not in (dt.get(l) or {}) and rest not in keyed[l]]
        if miss:
            verdict_rest.append({"text": rest, "where": "fact_check_rebuttals[%d].verdict (subheading)" % i,
                                 "missing_in": miss})
    for r_ in verdict_rest:
        missing.append({"text": r_["text"], "fields": [r_["where"]], "missing_in": r_["missing_in"],
                        "kind": "verdict_subheading"})
    # Reasoning-check lines (fact-check card field "reasoning": {text, more?, source_*}).
    # Rendered under the verdict via txh(pre+'reasoning', text) and looked up in dt like any
    # other card text. Also verify the keyed UI label "fc.reasoning" exists in every language.
    reasoning = []
    for i, x in enumerate(data.get("fact_check_rebuttals") or []):
        r0 = x.get("reasoning") if isinstance(x, dict) else None
        if r0 is None:
            continue
        if not isinstance(r0, dict) or not isinstance(r0.get("text"), str) or not r0["text"].strip():
            reasoning.append({"text": "(malformed reasoning field)", "where": "fact_check_rebuttals[%d].reasoning" % i,
                              "missing_in": list(langs)})
            continue
        for fld in ("text", "more"):
            v = r0.get(fld)
            if isinstance(v, str) and v.strip():
                v = v.strip()
                miss = [l for l in langs if v not in (dt.get(l) or {}) and v not in keyed[l]]
                if miss:
                    reasoning.append({"text": v, "where": "fact_check_rebuttals[%d].reasoning.%s" % (i, fld),
                                      "missing_in": miss})
        if not r0.get("source_url"):
            reasoning.append({"text": "(reasoning line has no source_url)", "where": "fact_check_rebuttals[%d].reasoning" % i,
                              "missing_in": []})
    if any(isinstance(x, dict) and x.get("reasoning") for x in (data.get("fact_check_rebuttals") or [])):
        lbl_miss = [l for l in langs if not (tr.get(l) or {}).get("fc.reasoning")
                    or (tr.get(l) or {}).get("fc.reasoning") == (tr.get("en") or {}).get("fc.reasoning")]
        if lbl_miss:
            reasoning.append({"text": "UI label fc.reasoning", "where": "translations.json", "missing_in": lbl_miss})
    for r_ in reasoning:
        missing.append({"text": r_["text"], "fields": [r_["where"]], "missing_in": r_["missing_in"],
                        "kind": "reasoning"})
    known = {m["text"] for m in missing}
    for r_ in rendered:
        if r_["text"] not in known:
            missing.append({"text": r_["text"], "fields": [r_["where"]], "missing_in": r_["missing_in"],
                            "kind": "headline" if "headline" in r_["where"] or "title" in r_["where"] else "text"})
            known.add(r_["text"])
    missing.sort(key=lambda m: (m["kind"] != "headline", m["fields"], m["text"]))
    result = {
        "languages": langs,
        "counts": {
            "dataset_strings_checked": len(found),
            "skipped_non_translatable_fields": skipped,
            "missing": len(missing),
            "missing_headlines": sum(1 for m in missing if m["kind"] == "headline"),
            "missing_rendered_news_timeline": len(rendered),
            "missing_verdict_subheadings": len(verdict_rest),
            "missing_reasoning_lines": len(reasoning),
        },
        "missing": missing,
    }
    if a.summary:
        print(json.dumps(result["counts"]), file=sys.stderr)
    json.dump(result, sys.stdout, ensure_ascii=False, indent=1)
    sys.stdout.write("\n")


if __name__ == "__main__":
    main()

#!/usr/bin/env python3
"""
build_index.py - rebuild index.html from template.html, translations.json and dataset.json.

Stdlib only. Steps:
  1. Copy translations.json (without its "_meta" key) into the
     <script type="application/json" id="i18n-data"> block of template.html,
     but only if that block differs (so template.html is not rewritten needlessly).
  2. Replace the single @@DATA@@ token in template.html with dataset.json
     and write index.html.

The JSON is escaped the same way as scripts/auto_refresh.py (embed_json:
"<", ">" and "&" become \\u003c, \\u003e, \\u0026), so a rebuild by the 6-hourly
auto-refresh produces the same index.html.

Usage:
  python3 scripts/build_index.py              # rebuild in the repo root
  python3 scripts/build_index.py --root DIR
  python3 scripts/build_index.py --check      # verify only, write nothing;
                                              # exit 1 if index.html is stale
"""
import argparse
import json
import os
import re
import sys


def embed_json(d):
    return json.dumps(d, ensure_ascii=False).replace("<", "\\u003c").replace(">", "\\u003e").replace("&", "\\u0026")


def main():
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--root", default=os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
    ap.add_argument("--check", action="store_true")
    a = ap.parse_args()
    p = lambda n: os.path.join(a.root, n)

    tr = json.load(open(p("translations.json"), encoding="utf-8"))
    tr.pop("_meta", None)
    ds = json.load(open(p("dataset.json"), encoding="utf-8"))
    tpl = open(p("template.html"), encoding="utf-8").read()

    m = re.search(r'(<script type="application/json" id="i18n-data">)(.*?)(<\/script>)', tpl, re.S)
    if not m:
        sys.exit("ERROR: template.html has no i18n-data block.")
    new_tpl = tpl[:m.start(2)] + embed_json(tr) + tpl[m.end(2):]
    if new_tpl.count("@@DATA@@") != 1:
        sys.exit("ERROR: template.html must contain exactly one @@DATA@@ token.")
    index = new_tpl.replace("@@DATA@@", embed_json(ds))
    json.loads(re.search(r'<script type="application/json" id="i18n-data">(.*?)<\/script>', index, re.S).group(1))

    cur_index = open(p("index.html"), encoding="utf-8").read() if os.path.exists(p("index.html")) else None
    if a.check:
        stale = (new_tpl != tpl) or (cur_index != index)
        print("stale" if stale else "up to date")
        sys.exit(1 if stale else 0)
    if new_tpl != tpl:
        open(p("template.html"), "w", encoding="utf-8").write(new_tpl)
        print("template.html: i18n-data refreshed from translations.json")
    if cur_index != index:
        open(p("index.html"), "w", encoding="utf-8").write(index)
        print("index.html rebuilt (%d bytes)" % len(index.encode("utf-8")))
    else:
        print("index.html already up to date")


if __name__ == "__main__":
    main()

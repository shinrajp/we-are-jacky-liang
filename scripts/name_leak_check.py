#!/usr/bin/env python3
"""
name_leak_check.py - fail (exit 1) if a published file contains a minor's name from the private
blocklist (MINOR_NAME_BLOCKLIST secret and/or scripts/minor_name_blocklist.txt). Names on
scripts/adult_defendants.json (+ the ADULT_COURT_DEFENDANT_NAMES env) are allowed. Prints COUNTS ONLY.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import news_guard  # noqa: E402

FILES = ["dataset.json", "translations.json", "template.html", "index.html",
         "scripts/watch_queue.json", "scripts/needs_review.json", "scripts/mt_cache.json"]


def main():
    cfg = news_guard.load_allowlist(ROOT)
    block, adult = news_guard.load_name_lists(ROOT)
    if not block:
        print("name_leak_check: no blocklist configured; nothing to check.")
        return 0
    m = news_guard.Masker(block, adult, cfg.get("mask_surname_exempt", []))
    bad = 0
    for rel in FILES:
        p = os.path.join(ROOT, rel)
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8", errors="replace") as f:
            txt = f.read()
        n = sum(1 for line in txt.splitlines() if m.has_name(line))
        if n:
            bad += n
            print(f"name_leak_check: {rel}: {n} line(s) contain a blocklisted name (value not shown)")
    if bad:
        print("name_leak_check: FAILED - not committing.")
        return 1
    print(f"name_leak_check: OK ({m.names} pattern(s), {len(FILES)} files).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

#!/usr/bin/env python3
"""
name_leak_check.py - fail (exit 1) if a published file contains a minor's name from the private
blocklist (MINOR_NAME_BLOCKLIST secret and/or scripts/minor_name_blocklist.txt).
Also renders index.html in all 8 languages and fails if unmasked strong profanity or slurs appear. Names on
scripts/adult_defendants.json (+ the ADULT_COURT_DEFENDANT_NAMES env) are allowed. Prints COUNTS ONLY.
"""
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, HERE)
import news_guard  # noqa: E402

FILES = ["dataset.json", "translations.json", "template.html", "index.html",
         "scripts/watch_queue.json", "scripts/needs_review.json", "scripts/mt_cache.json",
         "scripts/media_check_candidates.json", "scripts/media_check_seen.json",
         "scripts/ground_truth_facts.json"]


def main():
    cfg = news_guard.load_allowlist(ROOT)
    block, adult = news_guard.load_name_lists(ROOT)
    if not block and os.environ.get("GITHUB_ACTIONS") == "true":
        print("name_leak_check: FAILED - the MINOR_NAME_BLOCKLIST secret is missing or empty, so nothing can be published.")
        return 1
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
    # Rendered-output check: unmasked strong profanity or slurs on any of the 8 language pages fail the build.
    # Needs node + google-chrome (scripts/rendered_language_check.cjs). Set SKIP_RENDERED_CHECK=1 to skip.
    if not os.environ.get("SKIP_RENDERED_CHECK"):
        import shutil, subprocess
        chk = os.path.join(HERE, "rendered_language_check.cjs")
        if shutil.which("node") and shutil.which("google-chrome") and os.path.exists(chk):
            rc = subprocess.run(["node", chk, os.path.join(ROOT, "index.html")]).returncode
            if rc:
                bad += 1
        else:
            print("name_leak_check: rendered-language check skipped (node, google-chrome or script missing).")
    if bad:
        print("name_leak_check: FAILED - not committing.")
        return 1
    print(f"name_leak_check: OK ({m.names} pattern(s), {len(FILES)} files).")
    return 0


if __name__ == "__main__":
    sys.exit(main())

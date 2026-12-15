#!/usr/bin/env python3
"""CI check: fail if any <a href> in index.html (or URL in dataset/template) points at a
source flagged by the link audit for naming Family Court minors or giving their state.
Flagged = family_court_minor_hits > 0 or state_flag_visible_text true."""
import json, os, re, sys, html
root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
audit = sys.argv[1] if len(sys.argv) > 1 else '/workspace/jl-link-audit.json'
if not os.path.exists(audit):
    audit = os.path.join(root, 'link_audit.json')
rows = json.load(open(audit, encoding='utf-8'))
flagged = {r['url'].rstrip('/') for r in rows if (r.get('family_court_minor_hits') or 0) > 0 or r.get('state_flag_visible_text') is True}
banned = ('nypost.com', 'nbcnewyork.com', 'amny.com')
bad = []
page = os.path.join(root, 'index.html')
s = open(page, encoding='utf-8').read()
# strip JSON data blocks? No: embedded data URLs are not links; only href attributes count.
hrefs = [html.unescape(h) for h in re.findall(r'href="([^"]+)"', s)]
for h in hrefs:
    if h.rstrip('/') in flagged:
        bad.append(('index.html href', h))
    if any(b in h for b in banned) and 'nypost' not in h or ('nypost.com' in h) or 'nbcnewyork.com' in h or 'amny.com' in h:
        pass
for f in ('dataset.json', 'template.html'):
    t = open(os.path.join(root, f), encoding='utf-8').read()
    for h in re.findall(r'href=\\?"([^"\\]+)', t):
        if html.unescape(h).rstrip('/') in flagged:
            bad.append((f + ' href', h))
# dataset: flagged URLs still stored anywhere
d = open(os.path.join(root, 'dataset.json'), encoding='utf-8').read()
for u in flagged:
    if u in d or u.replace('/', '\\/') in d:
        bad.append(('dataset.json stored url', u))
tp = open(os.path.join(root, 'template.html'), encoding='utf-8').read()
for u in flagged:
    if u in tp:
        bad.append(('template.html stored url', u))
print(f'flagged set: {len(flagged)} URLs; hrefs checked: {len(hrefs)}')
for b in bad:
    print('FLAGGED', b[0], b[1])
print('OK' if not bad else f'FAIL: {len(bad)} problem(s)')
sys.exit(1 if bad else 0)

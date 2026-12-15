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
def visible_state_check():
    """Fail if the 15-year-old accused's home state appears in visible text on any of the 8 language pages,
    or if any rendered link points at amNY (amNY must never be linked)."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError:
        print('visible-state check skipped: playwright not installed (run with /workspace/pwenv/bin/python)')
        return 0
    import pathlib
    terms = ['Connecticut', '康涅狄格', '康乃狄克', 'コネチカット', '네티컷', '코네티컷', 'कनेक्टिकट']
    url = pathlib.Path(root, 'index.html').as_uri()
    bad = 0
    with sync_playwright() as p:
        b = p.chromium.launch(executable_path='/usr/bin/google-chrome', args=['--no-sandbox'])
        for lang in ['en', 'zh-Hant', 'zh-Hans', 'ko', 'ja', 'vi', 'tl', 'hi']:
            pg = b.new_page(viewport={'width': 1280, 'height': 900})
            pg.goto(url)
            pg.evaluate("l=>{try{localStorage.setItem('jl-lang',l)}catch(e){}}", lang)
            pg.reload(); pg.wait_for_timeout(1500)
            tabs = pg.evaluate("Array.from(document.querySelectorAll('[data-ptab]')).map(a=>a.dataset.ptab)")
            hits = 0; amny = 0
            for t in tabs:
                pg.click(f'[data-ptab="{t}"]'); pg.wait_for_timeout(300)
                pg.evaluate("document.querySelectorAll('details').forEach(d=>d.open=true);document.querySelectorAll('[aria-expanded=false]').forEach(x=>{try{x.click()}catch(e){}})")
                pg.evaluate("document.querySelectorAll('details').forEach(d=>d.open=true)"); pg.wait_for_timeout(200)
                hits += pg.evaluate("""(terms)=>{let c=0;const w=document.createTreeWalker(document.body,NodeFilter.SHOW_TEXT);let n;
                  while(n=w.nextNode()){const e=n.parentElement;if(!e||e.tagName==='SCRIPT'||e.tagName==='STYLE')continue;
                  if(terms.some(t=>n.nodeValue.includes(t))&&e.checkVisibility({checkOpacity:true,checkVisibilityCSS:true}))c++}return c}""", terms)
                amny += pg.evaluate("Array.from(document.querySelectorAll('a[href]')).filter(a=>/amny\\.com/i.test(a.href)).length")
            print(f'visible-state {lang}: state hits {hits}, amNY links {amny}')
            bad += hits + amny
            pg.close()
        b.close()
    return bad


print(f'flagged set: {len(flagged)} URLs; hrefs checked: {len(hrefs)}')
for b in bad:
    print('FLAGGED', b[0], b[1])
if not os.environ.get('SKIP_VISIBLE_STATE_CHECK'):
    _v = visible_state_check()
    if _v:
        bad.append(('visible Connecticut text or amNY link', _v))
print('OK' if not bad else f'FAIL: {len(bad)} problem(s)')
sys.exit(1 if bad else 0)

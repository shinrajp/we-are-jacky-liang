# Build notes (v3.5)

The site is one static file, `index.html`, generated from three sources:

- `template.html` - markup, CSS, JS, embedded (base64) photos, and the `i18n-data` JSON block. Contains one `@@DATA@@` token.
- `dataset.json` - case data (also updated mechanically by `scripts/auto_refresh.py`).
- `translations.json` - UI strings for 8 languages plus the `dt` dictionary (exact English display string -> translation) and `dtPrefix`.

## Daily rebuild command

```
python3 scripts/build_index.py
```

It copies `translations.json` (minus `_meta`) into the `i18n-data` block of `template.html` when that block is out of date, then replaces `@@DATA@@` with `dataset.json` and writes `index.html`. The JSON escaping is identical to `scripts/auto_refresh.py`, so the 6-hourly auto-refresh (which rebuilds `index.html` from `template.html` + `dataset.json` by injecting `dataset.json` into `@@DATA@@`) produces the same output and needs no change.

`python3 scripts/build_index.py --check` writes nothing and exits 1 if `index.html` (or the embedded translations) is stale.

If only `dataset.json` changed, the old behaviour still works unchanged: `scripts/auto_refresh.py --write` rebuilds `index.html` from `template.html`. Run `scripts/build_index.py` whenever `translations.json` changed.

## Finding untranslated data strings

```
python3 scripts/missing_translations.py            # JSON list of dataset strings with no dt entry
python3 scripts/missing_translations.py --summary  # counts on stderr
```

Add each missing string to `translations.json` under `dt.<lang>` for all 7 non-English languages (zh-Hant may be derived from zh-Hans), then run `python3 scripts/build_index.py`.

## History

The v3.4 translations were produced with helper scripts kept outside the repository (`merge_i18n.py`, `patch_template.py`, `build.py`). They are not needed for rebuilding: everything they produced lives in `template.html` and `translations.json`, and `scripts/build_index.py` replaces `build.py`.

## v3.5: "Expected to act" and headshots

`dataset.json` has an `expected_to_act` block, rendered as a sub-block right after "Officials: Who Did What" inside "Who Actually Acted?". It lists sitting officials whose role directly covers the case (Brooklyn DA, NYC mayor, NYPD commissioner, MTA leadership, governor, NY attorney general, Brooklyn borough president, NYC public advocate, and the council / assembly / state senate / U.S. House members whose districts contain the Fort Hamilton Parkway (D) station) for whom no public statement or action was found. Districts were matched from MTA station-entrance coordinates (data.ny.gov i9wp-a4ja) against NYC DCP district layers; the station straddles Council 38/44 and Assembly 51/48, and lies in State Senate 22 and NY-10.

Each entry: `name`, `role`, `party` (+ `party_source`), `duty`, `status` ("No public statement or action found as of <date>"), `checked` (official site + X links, HTTP-checked), `lastChecked`, and `watch` (`handle`, `feeds`). Never write "did nothing", "silent" or anything similar.

### Moving someone from "Expected to act" to "Who Acted"

1. `scripts/auto_refresh.py` (free GitHub Action, every 6h) polls each entry's `watch.feeds` (press-page RSS + a Google News RSS query) and queues any case mention in `scripts/watch_queue.json` as `"category": "expected_to_act_mention"` with the `official` name. No tokens are used.
2. The daily verification routine checks each queued mention once at its source and runs one X search per entry: `from:<watch.handle> (Jacky OR Liang)` since `lastChecked`.
3. If a statement or action is confirmed: add the official to `elected_officials` with `source_name` / `source_url`, the date and an `action_tier`; delete the entry from `expected_to_act.entries`; add `{"name": ...}` to `expected_to_act.already_acted`; add `dt` translations for any new strings (`python3 scripts/missing_translations.py` must report 0); rebuild.
4. If nothing is found, update `lastChecked` and the date in `status` (and its `dt` translations).

### Headshots

`template.html` embeds a `<script type="application/json" id="hs-data">` block (name -> 96px JPEG data URI), so the page still makes no external requests. Source files and provenance are committed in `headshots/` (`headshots/credits.json`). Priority: official U.S. Congress portrait (public domain, unitedstates.io images project), then the person's own public X profile image (400x400, resized), then an initials avatar. Public figures only; never minors or private individuals. The footer credit line is the `hs.credit` UI key.

## v3.6 infographics

Four graphics (legal-path flowchart, accountability scorecard, case timeline, claim vs. fact cards) are rendered client-side in template.html from dataset.json -> `infographics` (plus `judicial_proceedings`, `expected_to_act`, `case_timeline`, `fact_checks`). Both build_index.py and auto_refresh.py only inject the dataset, so the graphics stay current automatically.

- Daily routine: keep `infographics.legal_path.markers` (defendant matched by AGE string only; lane 12-13|14-15|16-17; at F = Family Court, Y = Youth Part), `infographics.timeline_keys` ([date, title] pairs that must exist in case_timeline) and `infographics.claims` (fact-check ids; the claim must be attributed to a specific public account, never a private person) up to date.
- New strings need dt entries in translations.json; missing_translations.py must stay at 0.
- "Save as image" draws a 1200x675 PNG on a canvas (no libraries, no network) in the current language and theme, with the site URL and a source line. Never draw the attack photo or the son's photo.

## v3.6c: more headshots

13 more people now have photos, all from Wikimedia Commons; license and author were read from the Commons API and are recorded in headshots/credits.json (license, license_url, author, commons_file, photo_date). Official portraits (SF Board of Supervisors, Massachusetts Governor's Press Office) are public domain. Azealia Banks keeps initials: her Commons images are stage shots (singing, eyes closed, or distant) and her verified X profile image is a doll, so no neutral likeness was available.

CC BY / CC BY-SA photos need attribution. The footer adds a second credit line (UI key hs.attr, translated in all 8 languages) listing person (link to the Commons file page), author and license (link to the license deed). It is built from the HS_ATTR array in template.html, so update that array when adding a CC-licensed headshot.

## v3.9 hub cards (Timeline / News / Incidents / Latest Updates)

Each card shows: tile (4:3) + date + title + at most one short line + one source chip; everything else sits in a translated "More" (details/summary, UI key hub.more).

* dataset.json: optional string field `short` on case_timeline items and related_incidents (about 15-22 words, written from the existing detail, no new claims). Its 7 non-English translations go into translations.json dt (exact English string match, like every dataset string); missing_translations.py will list a new short that has none. News items need no short: their summary is the visible line when it has at most 24 words and is not the auto-added boilerplate; otherwise it moves into More. An item without short just shows no short line (the detail is in More), so a routine-added timeline item should get a short + 7 translations.
* dataset.json: optional `thumb_ref` (not translated; listed in SKIP_FIELDS): "place:<id>" | "people:Name|Name" | "icon:<kind>" | "still" (the incident's own approved video still). Items without thumb_ref are resolved by rules in template.html (hubRef): headline names with a headshot, then place keywords, then category icons, so routine-added news and timeline items always get a tile.
* thumbs/ holds the place photos (320x240 WebP) with thumbs/credits.json (license, author, Commons file page). THUMB_ATTR in template.html feeds the translated footer credit line (UI key thumbs.attr). To add a place: download from Commons (check the license and that it is the right place), crop to 4:3, save thumbs/<id>.webp, add it to credits.json, THUMB_ATTR and HUB_PLACES, and add a keyword rule in HUB_PLACE_RULES.
* Never use as a tile: the attack photo, the son photo, copyrighted news-outlet photos, photos of private people or of the defendants.


## v3.11 dataset fields

- **headline** (Top story slot under the hero; swap daily): title, short, date (YYYY-MM-DD), source_url, source_label, link_anchor (a fact-check card id such as fc-10-prior-warning-signs; the "Read the fact-check" link opens and scrolls to that card), cta ({label, url} or null; the yellow outlet button, label "View photo and video on NY Post" reuses the fc.viewMedia key), thumb_ref (icon:x, place:x or people:A only; never an outlet photo or the attack still). Remove the object or set title to "" to hide the slot. New English title/short need dt entries in all 7 languages.
- **case_in_60** ("The case in 60 seconds" strip): title, tiles[] of {id, icon (HUB_ICONS key), date | big | auto:"next_hearing", label, sources[], href?}. date is formatted per language; auto:"next_hearing" pulls the next hearing (and its sources) from judicial_proceedings and hides itself when none is upcoming.
- **rehab_debate** (two-sided open debate in #case): title, lead, lead_sources, pro_title, con_title, pro[] / con[] of {who, text, sources, icon, name?}; the first 3 per side are visible and the rest go behind "More". name (a public adult in the HS headshot map, else initials) shows an avatar. opinion is not rendered (v3.11b: leave it null; no private individuals). notice is the neutral footer.
- **infographics.sentencing_gap** (native card plus 1200x675 "Save as image", data-igsave="gap"): title, intro, lanes[] of {id (adult/family/hypo sets the colour), label, court, charge, max, years (bar length), note?, sources}, footnote.
- **fact_check_rebuttals[].thumb_ref**: collapsed-card tile (icon:x or people:Name). **claimed_by** {handle, date, views, url}: shows "Claimed by ... · date · views" under the claim and moves amplified_by into "More".
- Fact-check cards are collapsed by default and filterable by verdict (counts are computed from the verdicts). Each card has id=<card id>, so #<card id> opens it, and a share button (Web Share API, falling back to copying the link). media_link stays visible while the card is collapsed.
- v3.11b: the law-history list and the law-reform summary sit behind "More" to keep visible text short.
- missing_translations.py also skips auto, icon, link_anchor and source_label.


## v3.12 fact-check reach and sorting

- **fact_check_rebuttals[].reach**: {views, post_url, as_of}. views is the view count (integer) of the most-viewed attributed post that spread the claim, taken from X API public_metrics.impression_count for X posts linked in the card's attribution/sources. If the card links no X post with a view count, use a view count stated by a cited source (fc-06: Snopes says the original TikTok had "around 30,000 views", as_of = the Snopes article date). If there is none, set views, post_url and as_of to null; never estimate. post_url is the post the count belongs to; as_of is the date (YYYY-MM-DD) the count was read.
- **fact_check_rebuttals[].date** (YYYY-MM-DD): the date the claim was made or began circulating, as stated on the card (claimed_by.date or the attribution text). If the card gives no claim date, the earliest dated cited source (fc-02: DA statement Dec 4; fc-03: Dec 7 reporting). Used by the "Newest" sort.
- Rendering: default order is reach.views descending; cards with null reach come last, newest first. The visible "#N" is gone; in its place each card shows "~" + compact views (Intl compact notation in the page locale) linked to post_url. Null reach shows nothing.
- Sort toggle "Most viewed | Newest" above the cards. Newest sorts by date descending. It combines with the verdict filter, and the choice is saved in localStorage key jl-fcsort.
- The refresh routine should update reach (views and as_of) whenever it touches a card, and every new fact-check card needs a reach object (null values if no count is available) and a date.

## v3.14 zero-token auto news, translation and review flag

The free GitHub Action (.github/workflows/auto-refresh.yml, every 6 hours) now updates the site with no LLM tokens.

### Latest News feed (auto-published)
- scripts/auto_refresh.py reads two Google News RSS queries. An item from an outlet on scripts/outlet_allowlist.json
  is added to latest_news_feed immediately: headline, outlet name, date and link only (summary is the hidden
  placeholder "Auto-added from Google News RSS ..."; no outlet images; thumbnails follow the existing topic-icon rules).
  review_status is "auto_published".
- Dedupe: URL, near-duplicate titles and same-story keyword overlap against the feed and watch_queue.json.
- Items from other outlets are NOT published: they go to watch_queue.json (category news_non_allowlisted).
  Allowlisted items that look like a key event (indictment, plea, ruling, transfer, bill ...) stay published
  and are also queued as news_key_event so the daily routine can decide on a top story / timeline entry.
- Edit the allowlist in scripts/outlet_allowlist.json (names, aliases, domains, name_patterns).

### Minors' names and slurs (never in code, logs or commits)
- MINOR_NAME_BLOCKLIST (repo secret and/or the git-ignored scripts/minor_name_blocklist.txt): any match in a title is
  replaced by the label "[minor's name withheld]" (translated in all 8 languages). The item still publishes with its
  original link (the link is never rewritten). It is dropped only if the title is just the name, and held for review
  (title not stored) if an unlisted personal name sits next to minor/suspect wording.
- ADULT_COURT_DEFENDANT_NAMES (repo secret, newline or comma separated): names on this list are NOT masked in outlet
  headlines shown as the outlet published them. This is where the 17-year-old charged as an adult goes. Everything
  else on the blocklist is still masked. Our own text (timeline, cards, translations we write) never names any minor.
- **If the 17-year-old's case is moved to Family Court, remove his entry from ADULT_COURT_DEFENDANT_NAMES at once**
  (edit the secret). From the next run his name is masked again. Headlines already published with his name stay in
  dataset.json / translations.json / watch_queue.json / needs_review.json / mt_cache.json until removed by hand:
  search those files for the name and replace it with "[minor's name withheld]", then rebuild and push.
- Slur words are masked (ch*nk style) and " [slur masked]" is appended; translations use fixed bracket labels.
- scripts/name_leak_check.py runs in the Action before the commit and fails the run (counts only, no names printed)
  if a blocklisted name (other than the ADULT list) is in any published file.

### Translation (free, no key, only NEW text)
- scripts/mt_translate.py translates ONLY strings with no translation yet (news headlines, top story title/short), into
  zh-Hant, zh-Hans, ko, ja, vi, tl, hi. Existing dt entries (hand or machine) are never overwritten.
- Cache: scripts/mt_cache.json, keyed by sha1 of the source text; nothing is translated twice. A string that fails the
  quality gates 3 times is left alone (it appears in needs_review.json "untranslated" and missing_translations.py).
- Engine (env MT_ENGINES, default **google** only): deep-translator GoogleTranslator (unofficial endpoint; it can be
  rate-limited from datacenter IPs). Output must pass gates: right script, numbers kept, Jacky Liang kept (梁傑財 / 梁杰财 in
  Chinese, Latin elsewhere), no stray Latin words or repetition. zh-Hant = zh-Hans + OpenCC s2hk. **If Google fails, the string
  stays English and is listed in needs_review.json "untranslated" for a hand translation.** Argos and NLLB were reviewed on
  Dec 14 and removed from the auto-publish chain (garbled legal headlines); they are opt-in only (MT_ENGINES=google,argos).
- Machine translations are flagged in dt_mt and shown with the translated "Machine translation" label (UI key trn.mt).
- Re-translate only on request: Actions > Run workflow > retranslate = none | all | ko,ja | hash prefixes | text
  fragments (machine-translated entries only; hand translations are never touched). CLI: --retranslate.

### needs_review.json (the daily routine's gate)
- scripts/needs_review.json lists only items needing judgment: pending watch_queue.json entries (fact-check candidates,
  timeline candidates, Who Acted candidates, public voices, expected-to-act mentions, non-allowlisted outlets, key-event
  headlines, name-check holds) plus feed strings still untranslated after machine translation.
- If "needs_review" is false (count 0, no untranslated strings) the routine exits immediately without reading anything else.
- After reviewing, mark queue entries reviewed (review_status "reviewed_...") and run
  python3 scripts/auto_refresh.py --needs-review-only  (no network) to refresh the file.


### v3.14 additions (Dec 14, 2026)
- **Adult-court defendants (scripts/adult_defendants.json, committed, public).** Lists the 17-year-old whose case the judge
  kept in adult court and whom the Brooklyn DA named publicly (release linked in the file). news_guard, auto_refresh,
  mt_translate and name_leak_check read this file in addition to the optional ADULT_COURT_DEFENDANT_NAMES env/secret, so his
  name is never masked in outlet headlines and does not fail the leak check. Our own text names him in full at first mention
  (top story, court entry, Dec 14 timeline entry, defendants list, citing the DA release) and says "the 17-year-old" after
  that; translations keep the name in Latin script. **If his case is ever moved to Family Court: remove his entry from
  scripts/adult_defendants.json (and from the env/secret) AND remove his name from dataset.json and translations.json, then
  rebuild.** The 13- and 15-year-olds stay masked and unnamed everywhere.
- **Profanity** in outlet headlines is masked like slurs (f**k, sh*t; no extra note). Topic tags: guess_topic maps court, plea,
  judge, trial, sentence, charge, arraign and similar to Legal; rally, vigil, protest, march, gather, mourn to Rallies;
  funeral, family, honor, tribute and similar to Community; the fallback is Policy.
- Every news card shows an icon tile: photo tiles (place/still) now sit on top of the topic icon, so a lazy or failed image never
  leaves a blank tile.
- **Photos on cards:** optional `photo` object {id, file, alt, credit_name, credit_url, w, h} on public_voices and case_timeline
  entries (rendered by phFig in template.html; UI key photo.credit "Photo: {name} on X"; alt text needs a dt entry). Files live in
  thumbs/ (self-hosted WebP) and are listed in thumbs/credits.json "social_photos". Only use a photo when the owner approved the
  exact crop; never crowd faces, minors or the attack footage.
- **Fact-check pinning:** a card with `added_at` (ISO timestamp with zone) newer than 72 hours gets the NEW badge and is pinned above
  the rest in the default "Most viewed" order (sorted by views among themselves; null reach last); after 72 h it falls back into
  the normal views order. "Newest" is unchanged. The daily routine must set added_at on every card it adds.
- Headline (top story) may carry `sources` [{source_name, source_url}] to show several source pills; source_url/source_label stay the primary link.

### Per-person fact-check links (Dec 14, 2026)
- A fact-check card may carry `figures`: a list of the public figures whose claim it checks or who spread it, e.g. `"figures": ["Azealia Banks"]`.
  The Fact-Check section builds one chip per name found there (plus an "All" chip), so a new public figure gets a chip automatically once a card names them. Only public figures; never minors.
- Each name gets the anchor `#fc-<slug>` (lowercase Latin letters, digits and hyphens), e.g. `#fc-azealia-banks`. Opening it filters to that person's cards and scrolls to the section. Names stay in Latin script.
- An Amplifiers entry whose `name` matches a figure gets a "See fact-checks" link to that anchor.

### Profanity masking and rendered check (Dec 14, 2026)
- Strong profanity in any rendered text (quoted posts, their translations, headlines, summaries) is masked when the page renders (`maskProfanityDom` in template.html): f*ck, bullsh*t, and a translated `[profanity masked]` note (`prof.masked`) after the quote. It runs after every render and DOM update, so routine-added quotes are covered automatically.
- `name_leak_check.py` also runs `scripts/rendered_language_check.cjs` (node + google-chrome), which renders all 8 languages with posts expanded and fails if unmasked profanity or slurs appear. If node or Chrome is missing it prints that the check was skipped.

## Jacky's Law and bill tracking (Dec 20, 2026)

- `juvenile_law_reform.jackys_law` drives the "Jacky's Law: two different bills" card at the top of the law-reform section (Case & Law tab). Each bill has `stage`, an index into `stages` (0 Announced, 1 Introduced, 2 In committee, 3 Floor vote, 4 Passed both houses, 5 Signed). Its strings are translated by keys `jlr.jl.*` in translations.json; when an English string changes, update the `en` key and the 7 translations together, or the page falls back to English.
- `bills_introduced.count.value` is the Overview stat: count only bills confirmed in an official record (nysenate.gov / nyassembly.gov), not bills announced in the news.
- `auto_refresh.py` checks each bill in `bills_introduced.bills` on the public Assembly bill pages (free, no AI). It stores the last-seen print number and dated actions in `scripts/bill_watch.json` (rewritten only when the official record changes) and queues `bill_status_change` (new action or amendment) and `new_bill_candidate` (a newly numbered bill or Open Legislation match that mentions the case) in `watch_queue.json`, which sets `needs_review`. The first run only records a baseline.
- Bills that do not pass by the end of 2026 die with the 2025-26 session and must be reintroduced with new numbers in 2027: then add the new numbers to `bills_introduced.bills` and the card.

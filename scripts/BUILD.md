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

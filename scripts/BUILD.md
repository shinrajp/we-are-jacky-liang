# Build notes (v3.4)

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

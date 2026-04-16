# MTV Chillout Archive — AGENTS

## Repo Purpose

This workspace is dedicated to preserving and structuring the playlist archive from:

- `https://www.mtv-chilloutzone.com/playlistarchive.htm`

The site is the canonical source. Local outputs should stay faithful to the original archive while remaining easy to regenerate.
The local mirror may target either the archive corpus or the broader same-host website, but video/screenshots material is currently excluded by default from full-site mirroring.

## Canonical Paths

- `scripts/mtv_archive_pipeline.py`
  - end-to-end pipeline for crawling, resuming, parsing, and exporting
- `scripts/make_records_serviceable.py`
  - post-processing step that builds broadcast-level serviceable exports from the song-level CSV
- `scripts/mtv_chillout_subagent.py`
  - deterministic query layer for consulting the archive dataset
- `scripts/mtv_chillout_subagent.md`
  - subagent contract for Codex when answering archive questions
- `mirror/www.mtv-chilloutzone.com/`
  - local mirror of the site pages and required assets
- `data/mtv_chilloutzone_archive.csv`
  - main song-level archive export
- `data/mtv_chilloutzone_book.md`
  - readable year/date/edition "book" export
- `data/serviceable/`
  - serviceable broadcast-level exports: CSV, JSONL, SQLite, summary
- `data/mtv_chilloutzone_manifest.csv`
  - fetched URL manifest
- `data/mtv_chilloutzone_summary.txt`
  - output counts and key paths

## Local Rules

- Keep all writes inside this workspace.
- For archive consultation, use `python3 scripts/mtv_chillout_subagent.py ...` as the only approved query interface.
- Do not answer archive questions by reading `data/` or `mirror/` files directly when the query layer can express the request.
- If the query layer lacks a required filter, ordering, or shape, implement it in `scripts/mtv_chillout_subagent.py` or `scripts/make_records_serviceable.py` before answering.
- Read-only fetches to `https://www.mtv-chilloutzone.com/` are approved for archive mirroring and extraction.
- For full-site crawling, exclude the video/screenshots branch by default:
  - `watchthevideos.htm`
  - `screenshots.htm`
  - `intros.htm`
  - `intros-promos-vids.htm`
  - `ss-*.htm` and their descendant assets
- Prefer rerunnable pipeline changes over ad hoc edits to generated outputs.
- Preserve source fidelity:
  - keep the original raw song line in exports
  - do not silently discard ambiguous rows
- Do not delete or overwrite the mirror or generated data unless explicitly requested.
- If parsing logic changes, regenerate the CSV, book, manifest, and summary in the same turn.

## Output Model

- The main CSV is song-level and keeps:
  - year
  - broadcast date
  - day of week
  - edition
  - song order
  - parsed artist/title fields
  - raw source line
  - provenance back to the source page
- The book export groups entries by year, date, and edition, while preserving distinct same-day occurrences when the site contains multiple playlist instances for the same edition/date.
- The query layer must preserve `broadcast_instance_id` as the identity of a single broadcast instance and must not merge distinct same-day same-edition playlists.

## Working Style

- Match the user's language.
- Keep answers concise and factual.

# Serviceable Records Guide

This guide covers:

- `scripts/make_records_serviceable.py`

Its job is to turn the raw song-level archive CSV into outputs that are easier to query, index, and reuse.

## Help

The script supports `--help`:

```bash
python3 scripts/make_records_serviceable.py --help
```

Current CLI:

```text
usage: make_records_serviceable.py [-h] [--input-csv INPUT_CSV]
                                   [--output-dir OUTPUT_DIR]

Build serviceable broadcast-level records from the song-level MTV Chillout
archive CSV.

options:
  -h, --help            show this help message and exit
  --input-csv INPUT_CSV
                        Path to the song-level archive CSV.
  --output-dir OUTPUT_DIR
                        Directory where serviceable outputs will be written.
```

## Default Run

Run it with defaults:

```bash
python3 scripts/make_records_serviceable.py
```

Default input:

- `data/mtv_chilloutzone_archive.csv`

Default output directory:

- `data/serviceable/`

## Custom Run

Use a different input CSV or output directory:

```bash
python3 scripts/make_records_serviceable.py \
  --input-csv data/mtv_chilloutzone_archive.csv \
  --output-dir data/serviceable_custom
```

## Outputs

The script writes:

- `data/serviceable/broadcasts_serviceable.csv`
  - one row per broadcast instance
- `data/serviceable/broadcasts_serviceable.jsonl`
  - one JSON object per broadcast instance, including a `songs` array
- `data/serviceable/tracks_serviceable.csv`
  - cleaner track-level rows for downstream processing
- `data/serviceable/serviceable.sqlite`
  - SQLite database with `broadcasts` and `tracks` tables
- `data/serviceable/serviceable_summary.txt`
  - quick coverage summary

## Broadcast Record Shape

Each broadcast-level record includes:

- `broadcast_instance_id`
  - stable per extracted broadcast instance
- `year`
- `broadcast_date`
- `broadcast_date_text`
- `day_of_week`
- `edition`
- `show_section`
- `network`
- `show_name`
- `broadcast_header_raw`
- `edition_day_occurrence`
  - used when the site contains multiple playlist instances for the same date and edition
- `edition_day_total_occurrences`
- `song_count`
- `parsed_song_count`
- `raw_only_song_count`
- `artists_joined`
- `songs_joined`
- `source_url`
- `local_path`
- `source_page`

## Track Record Shape

Each track-level row includes:

- `broadcast_instance_id`
- `year`
- `broadcast_date`
- `day_of_week`
- `edition`
- `song_number`
- `row_type`
- `parser_status`
- `artist`
- `song_title`
- `release_or_notes`
- `song_display`
- `source_url`
- `local_path`
- `source_page`

## SQLite Layout

The SQLite database contains:

- `broadcasts`
  - one row per broadcast instance
- `tracks`
  - one row per song row

Indexes are created for:

- year/date/edition lookups on `broadcasts`
- source-page lookups on `broadcasts`
- artist/title lookups on `tracks`

## Useful Queries

List broadcasts for a year:

```bash
sqlite3 data/serviceable/serviceable.sqlite \
  "SELECT broadcast_date, edition, song_count, source_page
   FROM broadcasts
   WHERE year = '1997'
   ORDER BY broadcast_date, edition, edition_day_occurrence;"
```

Find all broadcasts containing an artist:

```bash
sqlite3 data/serviceable/serviceable.sqlite \
  "SELECT DISTINCT b.broadcast_date, b.edition, t.artist, t.song_title
   FROM tracks t
   JOIN broadcasts b USING (broadcast_instance_id)
   WHERE t.artist LIKE '%APHEX TWIN%'
   ORDER BY b.broadcast_date;"
```

Inspect one broadcast as JSONL:

```bash
rg '1993-11-20__MTV_Europe__playlists1__1' data/serviceable/broadcasts_serviceable.jsonl
```

## When To Use Which Output

- Use `broadcasts_serviceable.csv` when you want one record per program instance.
- Use `tracks_serviceable.csv` when you want flat tabular rows for analysis.
- Use `broadcasts_serviceable.jsonl` when you want nested structured data.
- Use `serviceable.sqlite` when you want filtering and joins without loading huge CSVs into memory.

## Regeneration Rule

If `data/mtv_chilloutzone_archive.csv` changes, rerun:

```bash
python3 scripts/make_records_serviceable.py
```

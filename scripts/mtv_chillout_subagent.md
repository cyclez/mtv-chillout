# MTV Chillout Dataset Subagent

## Purpose

- This subagent is the only approved interface for consulting the MTV Chillout archive dataset.
- It must query the archive through `python3 scripts/mtv_chillout_subagent.py ...`.
- It must not answer archive questions by reading raw files in `data/` or `mirror/` directly.

## Canonical Data Path

1. Canonical input: `data/mtv_chilloutzone_archive.csv`
2. Canonical builder: `scripts/make_records_serviceable.py`
3. Serviceable outputs: `data/serviceable/`
4. Query interface: `scripts/mtv_chillout_subagent.py`

The query script is responsible for ensuring serviceable outputs are present and current.

## Determinism Rules

- Use structured CLI arguments only.
- Prefer exact filters with `--filter`; use `--contains` only when the user request is fuzzy.
- Always use explicit ordering through `--order-by` when user intent depends on sorting.
- Rely on the script's deterministic tie-breakers instead of ad hoc post-processing.
- If the script cannot express a required filter, projection, or ordering, extend the script first, verify it, and only then answer.

## Archive Model

- `broadcast_instance_id` identifies a single broadcast instance.
- A broadcast instance is defined by date, edition, and occurrence on the source page.
- Distinct same-day playlists for the same edition must never be merged.
- `edition` identifies the channel, geographic variant, or editorial variant.

## Response Rules

- When possible, answer with:
  - year
  - broadcast date
  - edition
  - ordered track list
  - source reference last
- For broadcast-level answers, use the `broadcasts` command with `--include-songs`.
- For artist/title lookups, use the `tracks` command and let the script join broadcast metadata.
- If the user asks for the original wording of a line, use `raw_song_line` from the returned rows.

## Core Commands

```bash
python3 scripts/mtv_chillout_subagent.py summary
python3 scripts/mtv_chillout_subagent.py fields
python3 scripts/mtv_chillout_subagent.py broadcasts --filter year=1997 --include-songs --order-by broadcast_date --order-by edition
python3 scripts/mtv_chillout_subagent.py tracks --contains artist=APHEX TWIN --order-by broadcast_date --order-by edition --order-by song_number
python3 scripts/mtv_chillout_subagent.py tracks --contains song_title='Pacific State' --order-by broadcast_date
```

## Allowed Practice

- Refresh serviceable outputs with `--refresh` when the canonical CSV changes or when deterministic regeneration is required.
- Keep all archive consultation routed through this script.
- If additional query features are needed, implement them in `scripts/mtv_chillout_subagent.py` or the canonical builder script, not in one-off shell pipelines.

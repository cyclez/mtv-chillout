#!/usr/bin/env python3

from __future__ import annotations

import argparse
import csv
import json
import sqlite3
from collections import defaultdict
from pathlib import Path


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = WORKSPACE_ROOT / "data" / "mtv_chilloutzone_archive.csv"
DEFAULT_OUTPUT_DIR = WORKSPACE_ROOT / "data" / "serviceable"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build serviceable broadcast-level records from the song-level MTV Chillout archive CSV."
    )
    parser.add_argument(
        "--input-csv",
        default=str(DEFAULT_INPUT),
        help="Path to the song-level archive CSV.",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory where serviceable outputs will be written.",
    )
    return parser.parse_args()


def sort_key(row: dict[str, str]) -> tuple[str, str, str, int, str, int]:
    return (
        row["year"] or "9999",
        row["broadcast_date"] or "9999-12-31",
        row["edition"] or "zzzz",
        int(row["edition_day_occurrence"] or "0"),
        row["source_page"],
        int(row["song_number"] or "0"),
    )


def song_display(row: dict[str, str]) -> str:
    if row["raw_song_line"]:
        if row["parser_status"] == "parsed":
            return row["raw_song_line"]
        return f"[unparsed] {row['raw_song_line']}"

    if row["artist"] and row["song_title"]:
        line = f'{row["artist"]} - "{row["song_title"]}"'
        if row["release_or_notes"]:
            line += f" - {row['release_or_notes']}"
        return line

    return ""


def load_rows(input_csv: Path) -> list[dict[str, str]]:
    with input_csv.open(newline="", encoding="utf-8") as handle:
        reader = csv.DictReader(handle)
        rows = list(reader)
    rows.sort(key=sort_key)
    return rows


def build_broadcasts(rows: list[dict[str, str]]) -> list[dict[str, object]]:
    grouped: dict[str, list[dict[str, str]]] = defaultdict(list)
    for row in rows:
        grouped[row["broadcast_instance_id"]].append(row)

    broadcasts: list[dict[str, object]] = []
    for broadcast_id, group in grouped.items():
        group.sort(key=lambda row: int(row["song_number"] or "0"))
        first = group[0]
        songs: list[dict[str, object]] = []
        song_lines: list[str] = []
        artists: list[str] = []
        parsed_song_count = 0
        raw_only_count = 0

        for row in group:
            display = song_display(row)
            if display:
                song_lines.append(display)
            if row["artist"]:
                artists.append(row["artist"])
            if row["parser_status"] == "parsed":
                parsed_song_count += 1
            else:
                raw_only_count += 1

            songs.append(
                {
                    "song_number": int(row["song_number"] or "0"),
                    "row_type": row["row_type"],
                    "parser_status": row["parser_status"],
                    "artist": row["artist"],
                    "song_title": row["song_title"],
                    "release_or_notes": row["release_or_notes"],
                    "raw_song_line": row["raw_song_line"],
                    "song_display": display,
                }
            )

        artists_joined = " | ".join(dict.fromkeys(artists))
        songs_joined = " | ".join(song_lines)
        broadcasts.append(
            {
                "broadcast_instance_id": broadcast_id,
                "year": first["year"],
                "broadcast_date": first["broadcast_date"],
                "broadcast_date_text": first["broadcast_date_text"],
                "day_of_week": first["day_of_week"],
                "edition": first["edition"],
                "show_section": first["show_section"],
                "network": first["network"],
                "show_name": first["show_name"],
                "broadcast_header_raw": first["broadcast_header_raw"],
                "broadcast_header_suffix": first["broadcast_header_suffix"],
                "broadcast_index_on_page": int(first["broadcast_index_on_page"] or "0"),
                "edition_day_occurrence": int(first["edition_day_occurrence"] or "0"),
                "edition_day_total_occurrences": int(first["edition_day_total_occurrences"] or "0"),
                "song_count": len(group),
                "parsed_song_count": parsed_song_count,
                "raw_only_song_count": raw_only_count,
                "artists_joined": artists_joined,
                "songs_joined": songs_joined,
                "source_url": first["source_url"],
                "local_path": first["local_path"],
                "source_page": first["source_page"],
                "songs": songs,
            }
        )

    broadcasts.sort(
        key=lambda row: (
            str(row["year"] or "9999"),
            str(row["broadcast_date"] or "9999-12-31"),
            str(row["edition"] or "zzzz"),
            int(row["edition_day_occurrence"]),
            str(row["source_page"]),
            int(row["broadcast_index_on_page"]),
        )
    )
    return broadcasts


def write_tracks_csv(rows: list[dict[str, str]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "broadcast_instance_id",
                "year",
                "broadcast_date",
                "day_of_week",
                "edition",
                "song_number",
                "row_type",
                "parser_status",
                "artist",
                "song_title",
                "release_or_notes",
                "song_display",
                "source_url",
                "local_path",
                "source_page",
            ],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(
                {
                    "broadcast_instance_id": row["broadcast_instance_id"],
                    "year": row["year"],
                    "broadcast_date": row["broadcast_date"],
                    "day_of_week": row["day_of_week"],
                    "edition": row["edition"],
                    "song_number": row["song_number"],
                    "row_type": row["row_type"],
                    "parser_status": row["parser_status"],
                    "artist": row["artist"],
                    "song_title": row["song_title"],
                    "release_or_notes": row["release_or_notes"],
                    "song_display": song_display(row),
                    "source_url": row["source_url"],
                    "local_path": row["local_path"],
                    "source_page": row["source_page"],
                }
            )


def write_broadcasts_csv(broadcasts: list[dict[str, object]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "broadcast_instance_id",
                "year",
                "broadcast_date",
                "broadcast_date_text",
                "day_of_week",
                "edition",
                "show_section",
                "network",
                "show_name",
                "broadcast_header_raw",
                "broadcast_header_suffix",
                "broadcast_index_on_page",
                "edition_day_occurrence",
                "edition_day_total_occurrences",
                "song_count",
                "parsed_song_count",
                "raw_only_song_count",
                "artists_joined",
                "songs_joined",
                "source_url",
                "local_path",
                "source_page",
            ],
        )
        writer.writeheader()
        for row in broadcasts:
            writer.writerow(
                {
                    "broadcast_instance_id": row["broadcast_instance_id"],
                    "year": row["year"],
                    "broadcast_date": row["broadcast_date"],
                    "broadcast_date_text": row["broadcast_date_text"],
                    "day_of_week": row["day_of_week"],
                    "edition": row["edition"],
                    "show_section": row["show_section"],
                    "network": row["network"],
                    "show_name": row["show_name"],
                    "broadcast_header_raw": row["broadcast_header_raw"],
                    "broadcast_header_suffix": row["broadcast_header_suffix"],
                    "broadcast_index_on_page": row["broadcast_index_on_page"],
                    "edition_day_occurrence": row["edition_day_occurrence"],
                    "edition_day_total_occurrences": row["edition_day_total_occurrences"],
                    "song_count": row["song_count"],
                    "parsed_song_count": row["parsed_song_count"],
                    "raw_only_song_count": row["raw_only_song_count"],
                    "artists_joined": row["artists_joined"],
                    "songs_joined": row["songs_joined"],
                    "source_url": row["source_url"],
                    "local_path": row["local_path"],
                    "source_page": row["source_page"],
                }
            )


def write_broadcasts_jsonl(broadcasts: list[dict[str, object]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    with output_path.open("w", encoding="utf-8") as handle:
        for row in broadcasts:
            handle.write(json.dumps(row, ensure_ascii=False) + "\n")


def write_sqlite(broadcasts: list[dict[str, object]], output_path: Path) -> None:
    output_path.parent.mkdir(parents=True, exist_ok=True)
    if output_path.exists():
        output_path.unlink()

    connection = sqlite3.connect(output_path)
    try:
        connection.executescript(
            """
            CREATE TABLE broadcasts (
                broadcast_instance_id TEXT PRIMARY KEY,
                year TEXT,
                broadcast_date TEXT,
                broadcast_date_text TEXT,
                day_of_week TEXT,
                edition TEXT,
                show_section TEXT,
                network TEXT,
                show_name TEXT,
                broadcast_header_raw TEXT,
                broadcast_header_suffix TEXT,
                broadcast_index_on_page INTEGER,
                edition_day_occurrence INTEGER,
                edition_day_total_occurrences INTEGER,
                song_count INTEGER,
                parsed_song_count INTEGER,
                raw_only_song_count INTEGER,
                artists_joined TEXT,
                songs_joined TEXT,
                source_url TEXT,
                local_path TEXT,
                source_page TEXT
            );

            CREATE TABLE tracks (
                broadcast_instance_id TEXT NOT NULL,
                song_number INTEGER NOT NULL,
                row_type TEXT,
                parser_status TEXT,
                artist TEXT,
                song_title TEXT,
                release_or_notes TEXT,
                raw_song_line TEXT,
                song_display TEXT,
                PRIMARY KEY (broadcast_instance_id, song_number),
                FOREIGN KEY (broadcast_instance_id) REFERENCES broadcasts (broadcast_instance_id)
            );

            CREATE INDEX idx_broadcasts_year_date_edition
            ON broadcasts (year, broadcast_date, edition);

            CREATE INDEX idx_broadcasts_source_page
            ON broadcasts (source_page);

            CREATE INDEX idx_tracks_artist_title
            ON tracks (artist, song_title);
            """
        )

        connection.executemany(
            """
            INSERT INTO broadcasts (
                broadcast_instance_id,
                year,
                broadcast_date,
                broadcast_date_text,
                day_of_week,
                edition,
                show_section,
                network,
                show_name,
                broadcast_header_raw,
                broadcast_header_suffix,
                broadcast_index_on_page,
                edition_day_occurrence,
                edition_day_total_occurrences,
                song_count,
                parsed_song_count,
                raw_only_song_count,
                artists_joined,
                songs_joined,
                source_url,
                local_path,
                source_page
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    row["broadcast_instance_id"],
                    row["year"],
                    row["broadcast_date"],
                    row["broadcast_date_text"],
                    row["day_of_week"],
                    row["edition"],
                    row["show_section"],
                    row["network"],
                    row["show_name"],
                    row["broadcast_header_raw"],
                    row["broadcast_header_suffix"],
                    row["broadcast_index_on_page"],
                    row["edition_day_occurrence"],
                    row["edition_day_total_occurrences"],
                    row["song_count"],
                    row["parsed_song_count"],
                    row["raw_only_song_count"],
                    row["artists_joined"],
                    row["songs_joined"],
                    row["source_url"],
                    row["local_path"],
                    row["source_page"],
                )
                for row in broadcasts
            ],
        )

        connection.executemany(
            """
            INSERT INTO tracks (
                broadcast_instance_id,
                song_number,
                row_type,
                parser_status,
                artist,
                song_title,
                release_or_notes,
                raw_song_line,
                song_display
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            [
                (
                    row["broadcast_instance_id"],
                    song["song_number"],
                    song["row_type"],
                    song["parser_status"],
                    song["artist"],
                    song["song_title"],
                    song["release_or_notes"],
                    song["raw_song_line"],
                    song["song_display"],
                )
                for row in broadcasts
                for song in row["songs"]
            ],
        )

        connection.commit()
    finally:
        connection.close()


def write_summary(
    broadcasts: list[dict[str, object]],
    song_rows: list[dict[str, str]],
    output_path: Path,
) -> None:
    years = sorted({row["year"] for row in song_rows if row["year"]})
    editions = sorted({row["edition"] for row in song_rows if row["edition"]})
    raw_only = sum(1 for row in song_rows if row["parser_status"] != "parsed")
    output_path.write_text(
        "\n".join(
            [
                f"Broadcast records: {len(broadcasts)}",
                f"Song rows: {len(song_rows)}",
                f"Years covered: {years[0]}-{years[-1]}" if years else "Years covered: none",
                f"Distinct years: {len(years)}",
                f"Distinct editions: {len(editions)}",
                f"Ambiguous/unparsed rows: {raw_only}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def main() -> int:
    args = parse_args()
    input_csv = Path(args.input_csv).resolve()
    output_dir = Path(args.output_dir).resolve()

    output_dir.mkdir(parents=True, exist_ok=True)

    song_rows = load_rows(input_csv)
    broadcasts = build_broadcasts(song_rows)

    tracks_csv_path = output_dir / "tracks_serviceable.csv"
    broadcasts_csv_path = output_dir / "broadcasts_serviceable.csv"
    broadcasts_jsonl_path = output_dir / "broadcasts_serviceable.jsonl"
    sqlite_path = output_dir / "serviceable.sqlite"
    summary_path = output_dir / "serviceable_summary.txt"

    write_tracks_csv(song_rows, tracks_csv_path)
    write_broadcasts_csv(broadcasts, broadcasts_csv_path)
    write_broadcasts_jsonl(broadcasts, broadcasts_jsonl_path)
    write_sqlite(broadcasts, sqlite_path)
    write_summary(broadcasts, song_rows, summary_path)

    print(f"[done] tracks csv: {tracks_csv_path.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] broadcasts csv: {broadcasts_csv_path.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] broadcasts jsonl: {broadcasts_jsonl_path.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] sqlite: {sqlite_path.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] summary: {summary_path.relative_to(WORKSPACE_ROOT)}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())

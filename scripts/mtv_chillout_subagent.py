#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import sqlite3
import sys
from pathlib import Path

from make_records_serviceable import (
    DEFAULT_INPUT,
    DEFAULT_OUTPUT_DIR,
    WORKSPACE_ROOT,
    build_broadcasts,
    load_rows,
    write_broadcasts_csv,
    write_broadcasts_jsonl,
    write_sqlite,
    write_summary,
    write_tracks_csv,
)


SERVICEABLE_SQLITE = "serviceable.sqlite"
SERVICEABLE_TRACKS_CSV = "tracks_serviceable.csv"
SERVICEABLE_BROADCASTS_CSV = "broadcasts_serviceable.csv"
SERVICEABLE_BROADCASTS_JSONL = "broadcasts_serviceable.jsonl"
SERVICEABLE_SUMMARY = "serviceable_summary.txt"

BROADCAST_COLUMNS = [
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
]

TRACK_COLUMNS = [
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
    "song_number",
    "row_type",
    "parser_status",
    "artist",
    "song_title",
    "release_or_notes",
    "raw_song_line",
    "song_display",
]

BROADCAST_FIELD_SQL = {column: f"b.{column}" for column in BROADCAST_COLUMNS}
TRACK_FIELD_SQL = {
    "song_number": "t.song_number",
    "row_type": "t.row_type",
    "parser_status": "t.parser_status",
    "artist": "t.artist",
    "song_title": "t.song_title",
    "release_or_notes": "t.release_or_notes",
    "raw_song_line": "t.raw_song_line",
    "song_display": "t.song_display",
    **{column: f"b.{column}" for column in BROADCAST_COLUMNS},
}

DEFAULT_BROADCAST_ORDER = [
    ("year", "asc"),
    ("broadcast_date", "asc"),
    ("edition", "asc"),
    ("edition_day_occurrence", "asc"),
    ("broadcast_index_on_page", "asc"),
    ("broadcast_instance_id", "asc"),
]

DEFAULT_TRACK_ORDER = [
    ("year", "asc"),
    ("broadcast_date", "asc"),
    ("edition", "asc"),
    ("edition_day_occurrence", "asc"),
    ("broadcast_index_on_page", "asc"),
    ("song_number", "asc"),
    ("broadcast_instance_id", "asc"),
]


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Deterministic MTV Chillout dataset query layer. "
            "Queries go through serviceable outputs generated from the canonical archive CSV."
        )
    )
    parser.add_argument(
        "--input-csv",
        default=str(DEFAULT_INPUT),
        help="Path to the canonical song-level archive CSV.",
    )
    parser.add_argument(
        "--output-dir",
        default=str(DEFAULT_OUTPUT_DIR),
        help="Directory containing serviceable outputs and SQLite.",
    )
    parser.add_argument(
        "--refresh",
        action="store_true",
        help="Force regeneration of serviceable outputs before querying.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help=argparse.SUPPRESS,
    )

    subparsers = parser.add_subparsers(dest="command", required=True)

    summary_parser = subparsers.add_parser("summary", help="Return dataset and serviceable output summary.")
    add_output_args(summary_parser)

    fields_parser = subparsers.add_parser("fields", help="List sortable and filterable fields.")
    add_output_args(fields_parser)
    fields_parser.add_argument(
        "--entity",
        choices=("broadcasts", "tracks", "all"),
        default="all",
        help="Field set to list. Default: %(default)s",
    )

    broadcasts_parser = subparsers.add_parser(
        "broadcasts",
        help="Query broadcast instances.",
    )
    add_common_query_args(broadcasts_parser)
    add_output_args(broadcasts_parser)
    broadcasts_parser.add_argument(
        "--include-songs",
        action="store_true",
        help="Attach ordered songs for each returned broadcast instance.",
    )

    tracks_parser = subparsers.add_parser(
        "tracks",
        help="Query track rows joined with broadcast metadata.",
    )
    add_common_query_args(tracks_parser)
    add_output_args(tracks_parser)

    return parser.parse_args()


def add_common_query_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--filter",
        action="append",
        default=[],
        metavar="FIELD=VALUE",
        help="Repeatable exact-match filter.",
    )
    parser.add_argument(
        "--contains",
        action="append",
        default=[],
        metavar="FIELD=TEXT",
        help="Repeatable case-insensitive substring filter.",
    )
    parser.add_argument(
        "--order-by",
        action="append",
        default=[],
        metavar="FIELD[:asc|desc]",
        help="Repeatable sort key. Deterministic tie-breakers are always appended.",
    )
    parser.add_argument(
        "--limit",
        type=int,
        default=20,
        help="Maximum rows to return. Default: %(default)s",
    )
    parser.add_argument(
        "--offset",
        type=int,
        default=0,
        help="Row offset. Default: %(default)s",
    )


def add_output_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Print compact JSON instead of pretty JSON.",
    )


def parse_key_value(raw_item: str) -> tuple[str, str]:
    if "=" not in raw_item:
        raise ValueError(f"Expected FIELD=VALUE, got {raw_item!r}")
    field, value = raw_item.split("=", 1)
    field = field.strip()
    if not field:
        raise ValueError(f"Empty field name in {raw_item!r}")
    return field, value


def parse_order_item(raw_item: str) -> tuple[str, str]:
    item = raw_item.strip()
    if not item:
        raise ValueError("Order item cannot be empty.")
    if ":" in item:
        field, direction = item.split(":", 1)
    else:
        field, direction = item, "asc"
    field = field.strip()
    direction = direction.strip().lower()
    if direction not in {"asc", "desc"}:
        raise ValueError(f"Unsupported sort direction in {raw_item!r}")
    if not field:
        raise ValueError(f"Empty sort field in {raw_item!r}")
    return field, direction


def relative_path(path: Path) -> str:
    try:
        return str(path.relative_to(WORKSPACE_ROOT))
    except ValueError:
        return str(path)


def output_paths(output_dir: Path) -> dict[str, Path]:
    return {
        "tracks_csv": output_dir / SERVICEABLE_TRACKS_CSV,
        "broadcasts_csv": output_dir / SERVICEABLE_BROADCASTS_CSV,
        "broadcasts_jsonl": output_dir / SERVICEABLE_BROADCASTS_JSONL,
        "sqlite": output_dir / SERVICEABLE_SQLITE,
        "summary": output_dir / SERVICEABLE_SUMMARY,
    }


def ensure_serviceable_outputs(input_csv: Path, output_dir: Path, force: bool) -> tuple[dict[str, Path], bool]:
    paths = output_paths(output_dir)
    required_paths = list(paths.values())
    should_refresh = force or not all(path.exists() for path in required_paths)

    if not should_refresh:
        source_mtime = input_csv.stat().st_mtime
        output_mtime = min(path.stat().st_mtime for path in required_paths)
        should_refresh = output_mtime < source_mtime

    if not should_refresh:
        return paths, False

    output_dir.mkdir(parents=True, exist_ok=True)
    song_rows = load_rows(input_csv)
    broadcasts = build_broadcasts(song_rows)

    write_tracks_csv(song_rows, paths["tracks_csv"])
    write_broadcasts_csv(broadcasts, paths["broadcasts_csv"])
    write_broadcasts_jsonl(broadcasts, paths["broadcasts_jsonl"])
    write_sqlite(broadcasts, paths["sqlite"])
    write_summary(broadcasts, song_rows, paths["summary"])
    return paths, True


def connect_sqlite(sqlite_path: Path) -> sqlite3.Connection:
    connection = sqlite3.connect(f"file:{sqlite_path}?mode=ro", uri=True)
    connection.row_factory = sqlite3.Row
    return connection


def validate_positive_limits(limit: int, offset: int) -> None:
    if limit < 0:
        raise ValueError("limit must be >= 0")
    if offset < 0:
        raise ValueError("offset must be >= 0")


def build_where_clause(
    exact_filters: list[str],
    contains_filters: list[str],
    field_sql: dict[str, str],
) -> tuple[str, list[str], list[dict[str, str]]]:
    clauses: list[str] = []
    parameters: list[str] = []
    normalized_filters: list[dict[str, str]] = []

    for raw_item in exact_filters:
        field, value = parse_key_value(raw_item)
        if field not in field_sql:
            raise ValueError(f"Unsupported filter field: {field}")
        clauses.append(f"{field_sql[field]} = ?")
        parameters.append(value)
        normalized_filters.append({"mode": "exact", "field": field, "value": value})

    for raw_item in contains_filters:
        field, value = parse_key_value(raw_item)
        if field not in field_sql:
            raise ValueError(f"Unsupported contains field: {field}")
        clauses.append(f"LOWER(COALESCE({field_sql[field]}, '')) LIKE '%' || LOWER(?) || '%'")
        parameters.append(value)
        normalized_filters.append({"mode": "contains", "field": field, "value": value})

    if not clauses:
        return "", parameters, normalized_filters
    return "WHERE " + " AND ".join(clauses), parameters, normalized_filters


def build_order_clause(
    order_items: list[str],
    field_sql: dict[str, str],
    default_order: list[tuple[str, str]],
) -> tuple[str, list[dict[str, str]]]:
    requested: list[tuple[str, str]] = []
    normalized: list[dict[str, str]] = []

    for raw_item in order_items:
        field, direction = parse_order_item(raw_item)
        if field not in field_sql:
            raise ValueError(f"Unsupported sort field: {field}")
        requested.append((field, direction))
        normalized.append({"field": field, "direction": direction})

    seen_fields = {field for field, _ in requested}
    for field, direction in default_order:
        if field not in seen_fields:
            requested.append((field, direction))
            normalized.append({"field": field, "direction": direction, "tie_breaker": "true"})
            seen_fields.add(field)

    fragments = [f"{field_sql[field]} {direction.upper()}" for field, direction in requested]
    return "ORDER BY " + ", ".join(fragments), normalized


def fetch_songs_for_broadcasts(
    connection: sqlite3.Connection,
    broadcast_ids: list[str],
) -> dict[str, list[dict[str, object]]]:
    if not broadcast_ids:
        return {}

    placeholders = ", ".join("?" for _ in broadcast_ids)
    query = f"""
        SELECT
            broadcast_instance_id,
            song_number,
            row_type,
            parser_status,
            artist,
            song_title,
            release_or_notes,
            raw_song_line,
            song_display
        FROM tracks
        WHERE broadcast_instance_id IN ({placeholders})
        ORDER BY broadcast_instance_id, song_number
    """
    songs_by_broadcast: dict[str, list[dict[str, object]]] = {broadcast_id: [] for broadcast_id in broadcast_ids}
    for row in connection.execute(query, broadcast_ids):
        record = dict(row)
        songs_by_broadcast[record["broadcast_instance_id"]].append(record)
    return songs_by_broadcast


def run_summary(
    connection: sqlite3.Connection,
    paths: dict[str, Path],
    refreshed: bool,
    input_csv: Path,
) -> dict[str, object]:
    counts = {
        "broadcast_count": connection.execute("SELECT COUNT(*) FROM broadcasts").fetchone()[0],
        "track_count": connection.execute("SELECT COUNT(*) FROM tracks").fetchone()[0],
        "year_count": connection.execute("SELECT COUNT(DISTINCT year) FROM broadcasts").fetchone()[0],
        "edition_count": connection.execute("SELECT COUNT(DISTINCT edition) FROM broadcasts").fetchone()[0],
        "unparsed_track_count": connection.execute(
            "SELECT COUNT(*) FROM tracks WHERE parser_status != 'parsed'"
        ).fetchone()[0],
    }
    year_bounds = connection.execute(
        "SELECT MIN(year) AS min_year, MAX(year) AS max_year FROM broadcasts"
    ).fetchone()
    return {
        "command": "summary",
        "refreshed_serviceable": refreshed,
        "dataset": {
            "input_csv": relative_path(input_csv),
            "serviceable_paths": {key: relative_path(path) for key, path in paths.items()},
            "year_min": year_bounds["min_year"],
            "year_max": year_bounds["max_year"],
            **counts,
        },
    }


def run_fields(entity: str) -> dict[str, object]:
    payload: dict[str, object] = {"command": "fields"}
    if entity in {"broadcasts", "all"}:
        payload["broadcasts"] = sorted(BROADCAST_FIELD_SQL.keys())
    if entity in {"tracks", "all"}:
        payload["tracks"] = sorted(TRACK_FIELD_SQL.keys())
    return payload


def run_broadcast_query(
    connection: sqlite3.Connection,
    args: argparse.Namespace,
) -> dict[str, object]:
    validate_positive_limits(args.limit, args.offset)
    where_clause, parameters, normalized_filters = build_where_clause(
        args.filter,
        args.contains,
        BROADCAST_FIELD_SQL,
    )
    order_clause, normalized_order = build_order_clause(
        args.order_by,
        BROADCAST_FIELD_SQL,
        DEFAULT_BROADCAST_ORDER,
    )

    select_list = ", ".join(f"b.{column} AS {column}" for column in BROADCAST_COLUMNS)
    query = f"""
        SELECT {select_list}
        FROM broadcasts AS b
        {where_clause}
        {order_clause}
        LIMIT ? OFFSET ?
    """
    cursor = connection.execute(query, [*parameters, args.limit, args.offset])
    records = [dict(row) for row in cursor.fetchall()]

    if args.include_songs:
        songs_by_broadcast = fetch_songs_for_broadcasts(
            connection,
            [record["broadcast_instance_id"] for record in records],
        )
        for record in records:
            record["songs"] = songs_by_broadcast.get(record["broadcast_instance_id"], [])

    return {
        "command": "broadcasts",
        "filters": normalized_filters,
        "order_by": normalized_order,
        "limit": args.limit,
        "offset": args.offset,
        "result_count": len(records),
        "records": records,
    }


def run_track_query(
    connection: sqlite3.Connection,
    args: argparse.Namespace,
) -> dict[str, object]:
    validate_positive_limits(args.limit, args.offset)
    where_clause, parameters, normalized_filters = build_where_clause(
        args.filter,
        args.contains,
        TRACK_FIELD_SQL,
    )
    order_clause, normalized_order = build_order_clause(
        args.order_by,
        TRACK_FIELD_SQL,
        DEFAULT_TRACK_ORDER,
    )

    select_fragments = []
    for column in TRACK_COLUMNS:
        select_fragments.append(f"{TRACK_FIELD_SQL[column]} AS {column}")

    query = f"""
        SELECT {", ".join(select_fragments)}
        FROM tracks AS t
        JOIN broadcasts AS b
          ON b.broadcast_instance_id = t.broadcast_instance_id
        {where_clause}
        {order_clause}
        LIMIT ? OFFSET ?
    """
    cursor = connection.execute(query, [*parameters, args.limit, args.offset])
    records = [dict(row) for row in cursor.fetchall()]
    return {
        "command": "tracks",
        "filters": normalized_filters,
        "order_by": normalized_order,
        "limit": args.limit,
        "offset": args.offset,
        "result_count": len(records),
        "records": records,
    }


def print_payload(payload: dict[str, object], compact: bool) -> None:
    if compact:
        print(json.dumps(payload, ensure_ascii=False, separators=(",", ":"), sort_keys=True))
        return
    print(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True))


def main() -> int:
    args = parse_args()
    input_csv = Path(args.input_csv).resolve()
    output_dir = Path(args.output_dir).resolve()

    try:
        if args.command == "fields":
            print_payload(run_fields(args.entity), args.compact)
            return 0

        paths, refreshed = ensure_serviceable_outputs(input_csv, output_dir, args.refresh)
        connection = connect_sqlite(paths["sqlite"])
        try:
            if args.command == "summary":
                payload = run_summary(connection, paths, refreshed, input_csv)
            elif args.command == "broadcasts":
                payload = run_broadcast_query(connection, args)
            elif args.command == "tracks":
                payload = run_track_query(connection, args)
            else:
                raise ValueError(f"Unsupported command: {args.command}")
        finally:
            connection.close()

        print_payload(payload, args.compact)
        return 0
    except (OSError, sqlite3.DatabaseError, ValueError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

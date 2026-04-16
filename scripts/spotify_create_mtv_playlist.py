#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import re
import subprocess
import sys
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from spotify_api import (
    SpotifyConfigError,
    SpotifyError,
    get_user_access_token,
    spotify_get,
    spotify_post,
    spotify_put,
)


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
SUBAGENT_SCRIPT = WORKSPACE_ROOT / "scripts" / "mtv_chillout_subagent.py"
REPORTS_DIR = WORKSPACE_ROOT / "tmp" / "spotify_playlist_reports"
SEARCH_LIMIT = 10
TRACK_QUERY_LIMIT = 5000
PLAYLIST_CHUNK_SIZE = 100


@dataclass(frozen=True)
class ArchiveTrack:
    artist: str
    song_title: str
    raw_song_line: str
    release_or_notes: str
    broadcast_date: str
    edition: str
    source_page: str

    @property
    def dedupe_key(self) -> tuple[str, str] | tuple[str, str, str]:
        if self.artist and self.song_title:
            return (normalize_text(self.artist), normalize_text(self.song_title))
        return ("raw", normalize_text(self.raw_song_line))


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Create a private Spotify playlist from a deterministic MTV Chillout archive slice."
        )
    )
    parser.add_argument("--year", required=True, help="Archive year, e.g. 2003.")
    parser.add_argument("--edition", required=True, help="Exact archive edition, e.g. MTV Italia.")
    parser.add_argument(
        "--name",
        required=True,
        help="Spotify playlist name to create.",
    )
    parser.add_argument(
        "--description",
        default="",
        help="Playlist description. Default: empty.",
    )
    parser.add_argument(
        "--visibility",
        choices=("private", "public"),
        default="private",
        help="Spotify playlist visibility. Default: %(default)s",
    )
    parser.add_argument(
        "--market",
        default="from_token",
        help="Spotify market for search, or from_token. Default: %(default)s",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve tracks and write a report, but do not create the playlist.",
    )
    return parser.parse_args()


def normalize_text(value: str) -> str:
    text = unicodedata.normalize("NFKD", value or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = text.lower()
    text = text.replace("&", " and ")
    text = text.replace("'", "")
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def fetch_archive_tracks(year: str, edition: str) -> list[ArchiveTrack]:
    cmd = [
        "python3",
        str(SUBAGENT_SCRIPT),
        "tracks",
        "--filter",
        f"year={year}",
        "--filter",
        f"edition={edition}",
        "--order-by",
        "broadcast_date",
        "--order-by",
        "song_number",
        "--limit",
        str(TRACK_QUERY_LIMIT),
        "--compact",
    ]
    try:
        completed = subprocess.run(
            cmd,
            cwd=WORKSPACE_ROOT,
            capture_output=True,
            text=True,
            check=True,
        )
    except subprocess.CalledProcessError as exc:
        stderr = exc.stderr.strip() or exc.stdout.strip() or str(exc)
        raise SpotifyError(f"Archive slice query failed: {stderr}") from exc

    payload = json.loads(completed.stdout)
    records = payload.get("records", [])
    if payload.get("result_count", 0) >= TRACK_QUERY_LIMIT:
        raise SpotifyError(
            f"Archive slice hit the hard limit of {TRACK_QUERY_LIMIT} rows. "
            "Increase the query limit in the script before continuing."
        )

    tracks: list[ArchiveTrack] = []
    for row in records:
        if row.get("row_type") != "track":
            continue
        tracks.append(
            ArchiveTrack(
                artist=(row.get("artist") or "").strip(),
                song_title=(row.get("song_title") or "").strip(),
                raw_song_line=(row.get("raw_song_line") or "").strip(),
                release_or_notes=(row.get("release_or_notes") or "").strip(),
                broadcast_date=(row.get("broadcast_date") or "").strip(),
                edition=(row.get("edition") or "").strip(),
                source_page=(row.get("source_page") or "").strip(),
            )
        )
    return tracks


def dedupe_tracks(tracks: list[ArchiveTrack]) -> list[ArchiveTrack]:
    seen: set[tuple[str, ...]] = set()
    unique_tracks: list[ArchiveTrack] = []
    for track in tracks:
        key = track.dedupe_key
        if key in seen:
            continue
        seen.add(key)
        unique_tracks.append(track)
    return unique_tracks


def playlist_exists(access_token: str, name: str) -> dict[str, Any] | None:
    offset = 0
    while True:
        payload = spotify_get(
            "/me/playlists",
            access_token,
            query={"limit": "50", "offset": str(offset)},
        )
        for item in payload.get("items", []):
            if item.get("name") == name:
                return item
        if not payload.get("next"):
            return None
        offset += payload.get("limit", 50)


def search_market_arg(market: str) -> str | None:
    if market == "from_token":
        return None
    return market


def build_search_queries(track: ArchiveTrack) -> list[dict[str, str]]:
    queries = []
    if track.artist and track.song_title:
        queries.append({"q": f'track:"{track.song_title}" artist:"{track.artist}"', "type": "track"})
        queries.append({"q": f"{track.artist} {track.song_title}", "type": "track"})
    elif track.raw_song_line:
        queries.append({"q": track.raw_song_line, "type": "track"})
    return queries


def artist_match_score(query_artist: str, candidate_artists: list[str]) -> int:
    normalized_query = normalize_text(query_artist)
    normalized_candidates = [normalize_text(name) for name in candidate_artists if name]
    if normalized_query in normalized_candidates:
        return 4
    if any(normalized_query in candidate or candidate in normalized_query for candidate in normalized_candidates):
        return 2
    return 0


def title_match_score(query_title: str, candidate_title: str) -> int:
    normalized_query = normalize_text(query_title)
    normalized_candidate = normalize_text(candidate_title)
    if normalized_query == normalized_candidate:
        return 6
    if normalized_query in normalized_candidate or normalized_candidate in normalized_query:
        return 3
    return 0


def pick_best_search_result(track: ArchiveTrack, candidates: list[dict[str, Any]]) -> dict[str, Any] | None:
    best_score = -1
    best_candidate: dict[str, Any] | None = None

    for candidate in candidates:
        score = 0
        score += title_match_score(track.song_title, candidate.get("name", ""))
        score += artist_match_score(
            track.artist,
            [artist.get("name", "") for artist in candidate.get("artists", [])],
        )
        if score > best_score:
            best_score = score
            best_candidate = candidate

    if best_score < 6:
        return None
    return best_candidate


def resolve_track_uri(
    access_token: str,
    track: ArchiveTrack,
    market: str | None,
) -> tuple[str | None, dict[str, Any] | None]:
    queries = build_search_queries(track)
    for base_query in queries:
        query = dict(base_query)
        query["limit"] = str(SEARCH_LIMIT)
        if market is not None:
            query["market"] = market
        payload = spotify_get("/search", access_token, query=query)
        candidates = payload.get("tracks", {}).get("items", [])
        best = pick_best_search_result(track, candidates)
        if best is not None:
            return best.get("uri"), best
    return None, None


def create_playlist(access_token: str, name: str, description: str, public: bool) -> dict[str, Any]:
    return spotify_post(
        "/me/playlists",
        access_token,
        json_body={
            "name": name,
            "public": public,
            "collaborative": False,
            "description": description,
        },
    )


def update_playlist_details(
    access_token: str,
    playlist_id: str,
    *,
    description: str,
    public: bool,
) -> None:
    spotify_put(
        f"/playlists/{playlist_id}",
        access_token,
        json_body={
            "public": public,
            "collaborative": False,
            "description": description,
        },
    )


def add_playlist_items(access_token: str, playlist_id: str, uris: list[str]) -> None:
    for start in range(0, len(uris), PLAYLIST_CHUNK_SIZE):
        chunk = uris[start : start + PLAYLIST_CHUNK_SIZE]
        spotify_post(
            f"/playlists/{playlist_id}/items",
            access_token,
            json_body={"uris": chunk},
        )


def report_path(name: str) -> Path:
    safe_name = re.sub(r"[^A-Za-z0-9._-]+", "-", name).strip("-") or "playlist"
    REPORTS_DIR.mkdir(parents=True, exist_ok=True)
    return REPORTS_DIR / f"{safe_name}.json"


def write_report(path: Path, payload: dict[str, Any]) -> None:
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2, sort_keys=True) + "\n", encoding="utf-8")


def main() -> int:
    args = parse_args()

    try:
        access_token = get_user_access_token()
        existing = playlist_exists(access_token, args.name)
        if existing is not None:
            raise SpotifyError(
                f"Spotify playlist already exists with the same name: {args.name} "
                f"(id={existing.get('id')})"
            )

        archive_tracks = fetch_archive_tracks(args.year, args.edition)
        if not archive_tracks:
            raise SpotifyError(f"No archive tracks found for year={args.year} edition={args.edition!r}")

        unique_tracks = dedupe_tracks(archive_tracks)
        market = search_market_arg(args.market)

        matched_uris: list[str] = []
        matched_tracks: list[dict[str, Any]] = []
        unmatched_tracks: list[dict[str, Any]] = []

        for track in unique_tracks:
            uri, candidate = resolve_track_uri(access_token, track, market)
            if uri and candidate:
                matched_uris.append(uri)
                matched_tracks.append(
                    {
                        "archive_artist": track.artist,
                        "archive_song_title": track.song_title,
                        "broadcast_date": track.broadcast_date,
                        "source_page": track.source_page,
                        "spotify_uri": uri,
                        "spotify_track_name": candidate.get("name", ""),
                        "spotify_artists": [artist.get("name", "") for artist in candidate.get("artists", [])],
                    }
                )
            else:
                unmatched_tracks.append(
                    {
                        "archive_artist": track.artist,
                        "archive_song_title": track.song_title,
                        "raw_song_line": track.raw_song_line,
                        "broadcast_date": track.broadcast_date,
                        "source_page": track.source_page,
                    }
                )

        playlist_payload: dict[str, Any] | None = None
        if not args.dry_run:
            playlist_payload = create_playlist(
                access_token,
                args.name,
                args.description,
                public=args.visibility == "public",
            )
            update_playlist_details(
                access_token,
                playlist_payload["id"],
                description=args.description,
                public=args.visibility == "public",
            )
            add_playlist_items(access_token, playlist_payload["id"], matched_uris)

        report = {
            "playlist_name": args.name,
            "year": args.year,
            "edition": args.edition,
            "visibility": args.visibility,
            "collaborative": False,
            "dry_run": args.dry_run,
            "archive_track_rows": len(archive_tracks),
            "unique_archive_tracks": len(unique_tracks),
            "matched_tracks": len(matched_tracks),
            "unmatched_tracks": len(unmatched_tracks),
            "playlist_id": playlist_payload.get("id") if playlist_payload else None,
            "playlist_url": playlist_payload.get("external_urls", {}).get("spotify") if playlist_payload else None,
            "matched": matched_tracks,
            "unmatched": unmatched_tracks,
        }
        output_path = report_path(args.name)
        write_report(output_path, report)

        print(json.dumps({"report_path": str(output_path.relative_to(WORKSPACE_ROOT)), **report}, ensure_ascii=False))
        return 0
    except (SpotifyConfigError, SpotifyError, OSError, json.JSONDecodeError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

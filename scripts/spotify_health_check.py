#!/usr/bin/env python3

from __future__ import annotations

import argparse
import sys

from spotify_api import SpotifyConfigError, SpotifyError, get_client_credentials_token, spotify_get


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Check Spotify app auth and run a few readonly GET requests."
    )
    parser.add_argument(
        "--query",
        default="Bonobo",
        help="Search query used for the initial track lookup. Default: %(default)s",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        token = get_client_credentials_token()

        search_payload = spotify_get(
            "/search",
            token.access_token,
            query={
                "q": args.query,
                "type": "track",
                "limit": "1",
            },
        )
        track_items = search_payload.get("tracks", {}).get("items", [])
        if not track_items:
            raise SpotifyError(f"No tracks returned for query {args.query!r}.")

        track = track_items[0]
        track_id = track.get("id")
        album = track.get("album", {})
        album_id = album.get("id")
        artists = track.get("artists", [])
        artist = artists[0] if artists else {}
        artist_id = artist.get("id")

        if not track_id or not album_id or not artist_id:
            raise SpotifyError("Search response did not include track, album, and artist IDs.")

        track_payload = spotify_get(f"/tracks/{track_id}", token.access_token)
        album_payload = spotify_get(f"/albums/{album_id}", token.access_token)
        artist_payload = spotify_get(f"/artists/{artist_id}", token.access_token)
        album_tracks_payload = spotify_get(
            f"/albums/{album_id}/tracks",
            token.access_token,
            query={"limit": "3"},
        )

        album_tracks = album_tracks_payload.get("items", [])
        first_album_track = album_tracks[0].get("name") if album_tracks else "n/a"

        print("Spotify API health: OK")
        print(f"Token type: {token.token_type}")
        print(f"Token expires in: {token.expires_in}s")
        print(f"Search query: {args.query}")
        print(f"Track: {track_payload.get('name')} ({track_id})")
        print(f"Artist: {artist_payload.get('name')} ({artist_id})")
        print(f"Album: {album_payload.get('name')} ({album_id})")
        print(f"Album tracks fetched: {len(album_tracks)}")
        print(f"First album track: {first_album_track}")
        return 0
    except (SpotifyConfigError, SpotifyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

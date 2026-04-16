#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from spotify_api import (
    SpotifyConfigError,
    SpotifyError,
    get_bearer_token_from_env,
    get_client_credentials_token,
    get_user_access_token,
    spotify_get,
)


def parse_query_items(items: list[str]) -> dict[str, str]:
    query: dict[str, str] = {}
    for item in items:
        if "=" not in item:
            raise SpotifyConfigError(
                f"Invalid --query value {item!r}. Expected KEY=VALUE."
            )
        key, value = item.split("=", 1)
        key = key.strip()
        if not key:
            raise SpotifyConfigError(
                f"Invalid --query value {item!r}. Query key cannot be empty."
            )
        query[key] = value
    return query


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Run a readonly GET request against the Spotify Web API."
    )
    parser.add_argument(
        "path",
        help="Spotify API path or URL, e.g. /search or /artists/{id}",
    )
    parser.add_argument(
        "--query",
        action="append",
        default=[],
        metavar="KEY=VALUE",
        help="Repeatable query parameter. Example: --query q=Bonobo --query type=artist",
    )
    parser.add_argument(
        "--token-env",
        metavar="ENV_VAR",
        help="Use a bearer token from this environment variable instead of client credentials.",
    )
    parser.add_argument(
        "--user-token",
        action="store_true",
        help="Use the cached Spotify user token from Authorization Code flow.",
    )
    parser.add_argument(
        "--token-file",
        metavar="PATH",
        help="Override the cached Spotify user token path used with --user-token.",
    )
    parser.add_argument(
        "--compact",
        action="store_true",
        help="Print compact JSON instead of pretty JSON.",
    )
    return parser.parse_args()


def main() -> int:
    args = parse_args()

    try:
        query = parse_query_items(args.query)
        if args.token_env and args.user_token:
            raise SpotifyConfigError("Use either --token-env or --user-token, not both.")

        if args.token_env:
            access_token = get_bearer_token_from_env(args.token_env)
        elif args.user_token:
            token_path = Path(args.token_file) if args.token_file else None
            access_token = get_user_access_token(token_path=token_path)
        else:
            access_token = get_client_credentials_token().access_token

        payload = spotify_get(args.path, access_token, query=query or None)
        if args.compact:
            print(json.dumps(payload, separators=(",", ":"), sort_keys=True))
        else:
            print(json.dumps(payload, indent=2, sort_keys=True))
        return 0
    except (SpotifyConfigError, SpotifyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

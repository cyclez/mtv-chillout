#!/usr/bin/env python3

from __future__ import annotations

import argparse
import json
import sys
import time
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from spotify_api import (
    SpotifyConfigError,
    SpotifyError,
    build_spotify_authorize_url,
    ensure_user_token,
    exchange_authorization_code,
    generate_spotify_oauth_state,
    get_spotify_redirect_uri,
    get_spotify_user_scopes,
    load_user_token,
    refresh_user_token,
    resolve_user_token_path,
    save_user_token,
)


def mask_secret(value: str | None) -> str:
    if not value:
        return "n/a"
    if len(value) <= 10:
        return value
    return f"{value[:6]}...{value[-4:]}"


def flatten_scopes(items: list[str]) -> list[str]:
    scopes: list[str] = []
    for item in items:
        scopes.extend(part for part in item.split() if part)
    return scopes


def resolve_scopes(items: list[str]) -> list[str]:
    flattened = flatten_scopes(items)
    return flattened if flattened else get_spotify_user_scopes()


def resolve_token_file(raw_path: str | None) -> Path:
    return resolve_user_token_path(Path(raw_path) if raw_path else None)


def add_scope_args(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--scope",
        action="append",
        default=[],
        metavar="SCOPE",
        help="Repeatable OAuth scope. Defaults to SPOTIFY_USER_SCOPES.",
    )
    parser.add_argument(
        "--redirect-uri",
        default=None,
        help="Override SPOTIFY_REDIRECT_URI for this command.",
    )


def add_token_file_arg(parser: argparse.ArgumentParser) -> None:
    parser.add_argument(
        "--token-file",
        metavar="PATH",
        help="Override SPOTIFY_USER_TOKEN_PATH for this command.",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Manage Spotify user OAuth tokens.")
    subparsers = parser.add_subparsers(dest="command", required=True)

    auth_url_parser = subparsers.add_parser(
        "auth-url",
        help="Print the Spotify authorization URL for the configured scopes.",
    )
    add_scope_args(auth_url_parser)
    auth_url_parser.add_argument(
        "--state",
        default=None,
        help="Use an explicit OAuth state value instead of generating one.",
    )
    auth_url_parser.add_argument(
        "--show-dialog",
        action="store_true",
        help="Force Spotify to show the approval dialog.",
    )
    auth_url_parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON instead of plain text.",
    )

    login_parser = subparsers.add_parser(
        "login",
        help="Start a local callback listener, exchange the code, and cache the user token.",
    )
    add_scope_args(login_parser)
    add_token_file_arg(login_parser)
    login_parser.add_argument(
        "--state",
        default=None,
        help="Use an explicit OAuth state value instead of generating one.",
    )
    login_parser.add_argument(
        "--show-dialog",
        action="store_true",
        help="Force Spotify to show the approval dialog.",
    )
    login_parser.add_argument(
        "--timeout-seconds",
        type=int,
        default=300,
        help="How long to wait for the callback before timing out. Default: %(default)s",
    )
    login_parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON instead of plain text.",
    )

    exchange_parser = subparsers.add_parser(
        "exchange-code",
        help="Exchange an authorization code manually and cache the user token.",
    )
    add_token_file_arg(exchange_parser)
    exchange_parser.add_argument(
        "--code",
        required=True,
        help="Authorization code returned by Spotify.",
    )
    exchange_parser.add_argument(
        "--redirect-uri",
        default=None,
        help="Override SPOTIFY_REDIRECT_URI for this command.",
    )
    exchange_parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON instead of plain text.",
    )

    refresh_parser = subparsers.add_parser(
        "refresh",
        help="Refresh the cached Spotify user token.",
    )
    add_token_file_arg(refresh_parser)
    refresh_parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON instead of plain text.",
    )

    show_parser = subparsers.add_parser(
        "show",
        help="Show cached Spotify user token metadata.",
    )
    add_token_file_arg(show_parser)
    show_parser.add_argument(
        "--json",
        action="store_true",
        help="Print JSON instead of plain text.",
    )

    return parser


def print_payload(payload: dict[str, object], as_json: bool) -> None:
    if as_json:
        print(json.dumps(payload, indent=2, sort_keys=True))
        return

    for key, value in payload.items():
        print(f"{key}: {value}")


def summarize_token(token_path: Path) -> dict[str, object]:
    token = load_user_token(token_path=token_path)
    seconds_remaining = token.expires_at - int(time.time())
    return {
        "token_path": str(token_path),
        "token_type": token.token_type,
        "scope": token.scope or "",
        "expires_in_seconds": seconds_remaining,
        "access_token": mask_secret(token.access_token),
        "refresh_token": mask_secret(token.refresh_token),
    }


def wait_for_callback(
    redirect_uri: str,
    *,
    expected_state: str,
    timeout_seconds: int,
) -> str:
    parsed_redirect = urlparse(redirect_uri)
    if parsed_redirect.scheme != "http":
        raise SpotifyConfigError(
            "The local login helper only supports http redirect URIs. "
            "Use a loopback URI such as http://127.0.0.1:8888/callback."
        )

    host = parsed_redirect.hostname
    port = parsed_redirect.port
    expected_path = parsed_redirect.path or "/"

    if not host or port is None:
        raise SpotifyConfigError(
            f"Redirect URI must include an explicit host and port: {redirect_uri}"
        )

    callback_result: dict[str, str] = {}

    class CallbackHandler(BaseHTTPRequestHandler):
        def log_message(self, format: str, *args: object) -> None:
            return

        def respond(self, status_code: int, message: str) -> None:
            body = message.encode("utf-8")
            self.send_response(status_code)
            self.send_header("Content-Type", "text/plain; charset=utf-8")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_GET(self) -> None:
            parsed_request = urlparse(self.path)
            if parsed_request.path != expected_path:
                self.respond(404, "Wrong callback path.")
                return

            query = parse_qs(parsed_request.query)
            error = query.get("error", [None])[0]
            state = query.get("state", [None])[0]
            code = query.get("code", [None])[0]

            if error:
                callback_result["error"] = error
                self.respond(400, f"Spotify authorization failed: {error}")
                return

            if state != expected_state:
                callback_result["error"] = "state_mismatch"
                self.respond(400, "State mismatch.")
                return

            if not code:
                callback_result["error"] = "missing_code"
                self.respond(400, "Missing authorization code.")
                return

            callback_result["code"] = code
            self.respond(200, "Spotify authorization completed. You can close this tab.")

    try:
        server = HTTPServer((host, port), CallbackHandler)
    except OSError as exc:
        raise SpotifyConfigError(f"Could not bind callback listener on {host}:{port}: {exc}") from exc

    deadline = time.monotonic() + timeout_seconds
    server.timeout = 0.5

    with server:
        while time.monotonic() < deadline:
            server.handle_request()
            if "code" in callback_result or "error" in callback_result:
                break

    if "error" in callback_result:
        raise SpotifyError(f"Spotify authorization callback failed: {callback_result['error']}")
    if "code" not in callback_result:
        raise SpotifyError("Timed out waiting for the Spotify authorization callback.")

    return callback_result["code"]


def command_auth_url(args: argparse.Namespace) -> int:
    scopes = resolve_scopes(args.scope)
    redirect_uri = args.redirect_uri or get_spotify_redirect_uri()
    state = args.state or generate_spotify_oauth_state()
    url = build_spotify_authorize_url(
        scopes=scopes,
        redirect_uri=redirect_uri,
        state=state,
        show_dialog=args.show_dialog,
    )

    print_payload(
        {
            "redirect_uri": redirect_uri,
            "state": state,
            "scope": " ".join(scopes),
            "authorize_url": url,
        },
        args.json,
    )
    return 0


def command_login(args: argparse.Namespace) -> int:
    scopes = resolve_scopes(args.scope)
    redirect_uri = args.redirect_uri or get_spotify_redirect_uri()
    state = args.state or generate_spotify_oauth_state()
    token_file = resolve_token_file(args.token_file)
    url = build_spotify_authorize_url(
        scopes=scopes,
        redirect_uri=redirect_uri,
        state=state,
        show_dialog=args.show_dialog,
    )

    print(f"Open this URL in your browser:\n{url}\n")
    print(f"Waiting for callback on {redirect_uri} ...", file=sys.stderr)

    code = wait_for_callback(
        redirect_uri,
        expected_state=state,
        timeout_seconds=args.timeout_seconds,
    )
    token = exchange_authorization_code(code, redirect_uri=redirect_uri)
    saved_path = save_user_token(token, token_path=token_file)

    payload = summarize_token(saved_path)
    payload["redirect_uri"] = redirect_uri
    print_payload(payload, args.json)
    return 0


def command_exchange_code(args: argparse.Namespace) -> int:
    redirect_uri = args.redirect_uri or get_spotify_redirect_uri()
    token_file = resolve_token_file(args.token_file)
    token = exchange_authorization_code(args.code, redirect_uri=redirect_uri)
    saved_path = save_user_token(token, token_path=token_file)
    print_payload(summarize_token(saved_path), args.json)
    return 0


def command_refresh(args: argparse.Namespace) -> int:
    token_file = resolve_token_file(args.token_file)
    current = load_user_token(token_path=token_file)
    if not current.refresh_token:
        raise SpotifyConfigError(f"Cached token has no refresh_token: {token_file}")
    refreshed = refresh_user_token(current.refresh_token, previous_scope=current.scope)
    saved_path = save_user_token(refreshed, token_path=token_file)
    print_payload(summarize_token(saved_path), args.json)
    return 0


def command_show(args: argparse.Namespace) -> int:
    token_file = resolve_token_file(args.token_file)
    token = ensure_user_token(token_path=token_file)
    save_user_token(token, token_path=token_file)
    print_payload(summarize_token(token_file), args.json)
    return 0


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()

    try:
        if args.command == "auth-url":
            return command_auth_url(args)
        if args.command == "login":
            return command_login(args)
        if args.command == "exchange-code":
            return command_exchange_code(args)
        if args.command == "refresh":
            return command_refresh(args)
        if args.command == "show":
            return command_show(args)
        parser.error(f"Unsupported command: {args.command}")
        return 2
    except (SpotifyConfigError, SpotifyError) as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())

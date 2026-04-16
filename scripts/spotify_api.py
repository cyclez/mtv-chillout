#!/usr/bin/env python3

from __future__ import annotations

import base64
import json
import os
import secrets
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen


WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
ENV_PATH = WORKSPACE_ROOT / ".env"
SPOTIFY_ACCOUNTS_BASE_URL = "https://accounts.spotify.com"
SPOTIFY_API_BASE_URL = "https://api.spotify.com/v1"
DEFAULT_TIMEOUT_SECONDS = 20
DEFAULT_SPOTIFY_REDIRECT_URI = "http://127.0.0.1:8888/callback"
DEFAULT_SPOTIFY_USER_TOKEN_PATH = WORKSPACE_ROOT / "tmp" / "spotify_user_token.json"
DEFAULT_SPOTIFY_USER_SCOPES = (
    "playlist-modify-private",
    "playlist-modify-public",
    "playlist-read-private",
    "playlist-read-collaborative",
)
TOKEN_REFRESH_SKEW_SECONDS = 60


class SpotifyError(RuntimeError):
    """Base error for Spotify auth and API operations."""


class SpotifyConfigError(SpotifyError):
    """Raised when required local configuration is missing."""


@dataclass(frozen=True)
class SpotifyToken:
    access_token: str
    token_type: str
    expires_in: int
    scope: str | None = None


@dataclass(frozen=True)
class SpotifyUserToken:
    access_token: str
    token_type: str
    expires_in: int
    expires_at: int
    refresh_token: str | None = None
    scope: str | None = None

    def is_expired(
        self,
        *,
        now: int | None = None,
        skew_seconds: int = TOKEN_REFRESH_SKEW_SECONDS,
    ) -> bool:
        current_time = int(time.time()) if now is None else now
        return current_time >= self.expires_at - skew_seconds

    def to_json(self) -> dict[str, Any]:
        return {
            "access_token": self.access_token,
            "token_type": self.token_type,
            "expires_in": self.expires_in,
            "expires_at": self.expires_at,
            "refresh_token": self.refresh_token,
            "scope": self.scope,
        }


def load_env_file(path: Path = ENV_PATH) -> None:
    if not path.exists():
        return

    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue

        key, value = line.split("=", 1)
        key = key.strip()
        if not key or key in os.environ:
            continue

        cleaned = value.strip()
        if len(cleaned) >= 2 and cleaned[0] == cleaned[-1] and cleaned[0] in {"'", '"'}:
            cleaned = cleaned[1:-1]
        os.environ[key] = cleaned


def require_env(name: str) -> str:
    value = os.environ.get(name, "").strip()
    if not value:
        raise SpotifyConfigError(
            f"Missing required environment variable: {name}. "
            f"Set it in {ENV_PATH.name} or export it in your shell."
        )
    return value


def get_env(name: str, default: str = "") -> str:
    load_env_file()
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip() or default


def build_api_url(path: str) -> str:
    trimmed = path.strip()
    if not trimmed:
        raise SpotifyConfigError("Spotify API path cannot be empty.")

    if trimmed.startswith("http://") or trimmed.startswith("https://"):
        return trimmed

    normalized = trimmed if trimmed.startswith("/") else f"/{trimmed}"
    if normalized.startswith("/v1/"):
        normalized = normalized[3:]
    return f"{SPOTIFY_API_BASE_URL}{normalized}"


def parse_error_body(raw_body: str) -> str:
    try:
        payload = json.loads(raw_body)
    except json.JSONDecodeError:
        return raw_body.strip() or "No response body"

    if isinstance(payload, dict):
        error = payload.get("error")
        if isinstance(error, dict):
            status = error.get("status")
            message = error.get("message")
            details = []
            if status is not None:
                details.append(f"status={status}")
            if message:
                details.append(str(message))
            if details:
                return ", ".join(details)
        if isinstance(error, str):
            description = payload.get("error_description")
            return f"{error}: {description}" if description else error

    return raw_body.strip() or "No response body"


def request_json(
    method: str,
    url: str,
    *,
    headers: dict[str, str] | None = None,
    form_data: dict[str, str] | None = None,
    json_data: Any | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    payload: bytes | None = None
    request_headers = dict(headers or {})

    if form_data is not None and json_data is not None:
        raise SpotifyConfigError("request_json accepts either form_data or json_data, not both.")

    if form_data is not None:
        payload = urlencode(form_data).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/x-www-form-urlencoded")
    elif json_data is not None:
        payload = json.dumps(json_data).encode("utf-8")
        request_headers.setdefault("Content-Type", "application/json")

    request = Request(url, data=payload, headers=request_headers, method=method)

    try:
        with urlopen(request, timeout=timeout) as response:
            body = response.read().decode("utf-8")
            if not body:
                return {}
            return json.loads(body)
    except HTTPError as exc:
        body = exc.read().decode("utf-8", errors="replace")
        details = parse_error_body(body)
        raise SpotifyError(f"{method} {url} failed with HTTP {exc.code}: {details}") from exc
    except URLError as exc:
        raise SpotifyError(f"{method} {url} failed: {exc.reason}") from exc
    except json.JSONDecodeError as exc:
        raise SpotifyError(f"{method} {url} returned invalid JSON.") from exc


def get_basic_auth_header() -> str:
    load_env_file()

    client_id = require_env("SPOTIFY_CLIENT_ID")
    client_secret = require_env("SPOTIFY_CLIENT_SECRET")
    basic_auth = base64.b64encode(f"{client_id}:{client_secret}".encode("utf-8")).decode("ascii")
    return f"Basic {basic_auth}"


def request_spotify_token(form_data: dict[str, str]) -> dict[str, Any]:
    payload = request_json(
        "POST",
        f"{SPOTIFY_ACCOUNTS_BASE_URL}/api/token",
        headers={
            "Authorization": get_basic_auth_header(),
            "Accept": "application/json",
        },
        form_data=form_data,
    )
    return payload


def get_client_credentials_token() -> SpotifyToken:
    payload = request_spotify_token({"grant_type": "client_credentials"})

    access_token = payload.get("access_token")
    token_type = payload.get("token_type")
    expires_in = payload.get("expires_in")

    if not isinstance(access_token, str) or not access_token:
        raise SpotifyError("Spotify token response did not include a valid access_token.")
    if not isinstance(token_type, str) or not token_type:
        raise SpotifyError("Spotify token response did not include a valid token_type.")
    if not isinstance(expires_in, int):
        raise SpotifyError("Spotify token response did not include a valid expires_in.")

    scope = payload.get("scope")
    return SpotifyToken(
        access_token=access_token,
        token_type=token_type,
        expires_in=expires_in,
        scope=scope if isinstance(scope, str) else None,
    )


def get_bearer_token_from_env(name: str) -> str:
    load_env_file()
    return require_env(name)


def get_spotify_redirect_uri() -> str:
    return get_env("SPOTIFY_REDIRECT_URI", DEFAULT_SPOTIFY_REDIRECT_URI)


def get_spotify_user_scopes() -> list[str]:
    configured = get_env("SPOTIFY_USER_SCOPES")
    if configured:
        return [part for part in configured.split() if part]
    return list(DEFAULT_SPOTIFY_USER_SCOPES)


def generate_spotify_oauth_state() -> str:
    return secrets.token_urlsafe(24)


def build_spotify_authorize_url(
    *,
    scopes: list[str] | None = None,
    redirect_uri: str | None = None,
    state: str | None = None,
    show_dialog: bool = False,
) -> str:
    load_env_file()
    client_id = require_env("SPOTIFY_CLIENT_ID")
    resolved_scopes = scopes or get_spotify_user_scopes()

    params = {
        "client_id": client_id,
        "response_type": "code",
        "redirect_uri": redirect_uri or get_spotify_redirect_uri(),
    }
    if resolved_scopes:
        params["scope"] = " ".join(resolved_scopes)
    if state:
        params["state"] = state
    if show_dialog:
        params["show_dialog"] = "true"

    return f"{SPOTIFY_ACCOUNTS_BASE_URL}/authorize?{urlencode(params)}"


def resolve_user_token_path(path: str | Path | None = None) -> Path:
    if path is None:
        configured = get_env("SPOTIFY_USER_TOKEN_PATH")
        if configured:
            path = configured
        else:
            return DEFAULT_SPOTIFY_USER_TOKEN_PATH

    resolved = path if isinstance(path, Path) else Path(path)
    if resolved.is_absolute():
        return resolved
    return WORKSPACE_ROOT / resolved


def parse_user_token_payload(
    payload: dict[str, Any],
    *,
    previous_refresh_token: str | None = None,
    previous_scope: str | None = None,
) -> SpotifyUserToken:
    access_token = payload.get("access_token")
    token_type = payload.get("token_type")
    expires_in = payload.get("expires_in")
    refresh_token = payload.get("refresh_token")

    if not isinstance(access_token, str) or not access_token:
        raise SpotifyError("Spotify user token response did not include a valid access_token.")
    if not isinstance(token_type, str) or not token_type:
        raise SpotifyError("Spotify user token response did not include a valid token_type.")
    if not isinstance(expires_in, int):
        raise SpotifyError("Spotify user token response did not include a valid expires_in.")

    scope = payload.get("scope")
    effective_refresh_token = refresh_token if isinstance(refresh_token, str) else previous_refresh_token
    effective_scope = scope if isinstance(scope, str) else previous_scope

    return SpotifyUserToken(
        access_token=access_token,
        token_type=token_type,
        expires_in=expires_in,
        expires_at=int(time.time()) + expires_in,
        refresh_token=effective_refresh_token,
        scope=effective_scope,
    )


def exchange_authorization_code(
    code: str,
    *,
    redirect_uri: str | None = None,
) -> SpotifyUserToken:
    resolved_code = code.strip()
    if not resolved_code:
        raise SpotifyConfigError("Authorization code cannot be empty.")

    payload = request_spotify_token(
        {
            "grant_type": "authorization_code",
            "code": resolved_code,
            "redirect_uri": redirect_uri or get_spotify_redirect_uri(),
        }
    )
    return parse_user_token_payload(payload)


def refresh_user_token(
    refresh_token: str,
    *,
    previous_scope: str | None = None,
) -> SpotifyUserToken:
    resolved_refresh_token = refresh_token.strip()
    if not resolved_refresh_token:
        raise SpotifyConfigError("Refresh token cannot be empty.")

    payload = request_spotify_token(
        {
            "grant_type": "refresh_token",
            "refresh_token": resolved_refresh_token,
        }
    )
    return parse_user_token_payload(
        payload,
        previous_refresh_token=resolved_refresh_token,
        previous_scope=previous_scope,
    )


def save_user_token(
    token: SpotifyUserToken,
    *,
    token_path: str | Path | None = None,
) -> Path:
    resolved_path = resolve_user_token_path(token_path)
    resolved_path.parent.mkdir(parents=True, exist_ok=True)
    resolved_path.write_text(
        json.dumps(token.to_json(), indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return resolved_path


def load_user_token(
    *,
    token_path: str | Path | None = None,
) -> SpotifyUserToken:
    resolved_path = resolve_user_token_path(token_path)
    if not resolved_path.exists():
        raise SpotifyConfigError(
            f"Spotify user token file not found: {resolved_path}. "
            "Run spotify_user_token.py login first."
        )

    try:
        payload = json.loads(resolved_path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as exc:
        raise SpotifyConfigError(f"Spotify user token file is not valid JSON: {resolved_path}") from exc

    if not isinstance(payload, dict):
        raise SpotifyConfigError(f"Spotify user token file does not contain a JSON object: {resolved_path}")

    access_token = payload.get("access_token")
    token_type = payload.get("token_type")
    expires_in = payload.get("expires_in")
    expires_at = payload.get("expires_at")
    refresh_token = payload.get("refresh_token")
    scope = payload.get("scope")

    if not isinstance(access_token, str) or not access_token:
        raise SpotifyConfigError(f"Spotify user token file is missing access_token: {resolved_path}")
    if not isinstance(token_type, str) or not token_type:
        raise SpotifyConfigError(f"Spotify user token file is missing token_type: {resolved_path}")
    if not isinstance(expires_in, int):
        raise SpotifyConfigError(f"Spotify user token file is missing expires_in: {resolved_path}")
    if not isinstance(expires_at, int):
        raise SpotifyConfigError(f"Spotify user token file is missing expires_at: {resolved_path}")

    return SpotifyUserToken(
        access_token=access_token,
        token_type=token_type,
        expires_in=expires_in,
        expires_at=expires_at,
        refresh_token=refresh_token if isinstance(refresh_token, str) else None,
        scope=scope if isinstance(scope, str) else None,
    )


def ensure_user_token(
    *,
    token_path: str | Path | None = None,
) -> SpotifyUserToken:
    resolved_path = resolve_user_token_path(token_path)
    token = load_user_token(token_path=resolved_path)
    if not token.is_expired():
        return token

    if not token.refresh_token:
        raise SpotifyConfigError(
            f"Spotify user token is expired and has no refresh_token: {resolved_path}"
        )

    refreshed = refresh_user_token(token.refresh_token, previous_scope=token.scope)
    save_user_token(refreshed, token_path=resolved_path)
    return refreshed


def get_user_access_token(
    *,
    token_path: str | Path | None = None,
) -> str:
    return ensure_user_token(token_path=token_path).access_token


def spotify_get(
    path: str,
    access_token: str,
    *,
    query: dict[str, str] | None = None,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    url = build_api_url(path)
    if query:
        url = f"{url}?{urlencode(query, doseq=True)}"

    return request_json(
        "GET",
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
        timeout=timeout,
    )


def spotify_post(
    path: str,
    access_token: str,
    *,
    json_body: Any,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    url = build_api_url(path)
    return request_json(
        "POST",
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
        json_data=json_body,
        timeout=timeout,
    )


def spotify_put(
    path: str,
    access_token: str,
    *,
    json_body: Any,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> dict[str, Any]:
    url = build_api_url(path)
    return request_json(
        "PUT",
        url,
        headers={
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        },
        json_data=json_body,
        timeout=timeout,
    )

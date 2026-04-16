#!/usr/bin/env python3

from __future__ import annotations

import csv
import hashlib
import mimetypes
import posixpath
import re
import sys
import time
from collections import Counter, defaultdict, deque
from dataclasses import dataclass
from datetime import datetime, timezone
from html.parser import HTMLParser
from pathlib import Path
from typing import Iterable
from urllib.error import HTTPError, URLError
from urllib.parse import unquote, urljoin, urlparse, urlunparse
from urllib.request import Request, urlopen


ROOT_URL = "https://www.mtv-chilloutzone.com/index.htm"
BASE_URL = "https://www.mtv-chilloutzone.com/playlistarchive.htm"
CANONICAL_HOST = "www.mtv-chilloutzone.com"
ALLOWED_HOSTS = {"www.mtv-chilloutzone.com", "mtv-chilloutzone.com"}
USER_AGENT = "mtv-chillout-archive-mirror/1.0 (+personal archival use)"

WORKSPACE_ROOT = Path(__file__).resolve().parents[1]
MIRROR_ROOT = WORKSPACE_ROOT / "mirror" / CANONICAL_HOST
DATA_ROOT = WORKSPACE_ROOT / "data"
MANIFEST_PATH = DATA_ROOT / "mtv_chilloutzone_manifest.csv"
TRACKS_CSV_PATH = DATA_ROOT / "mtv_chilloutzone_archive.csv"
BOOK_PATH = DATA_ROOT / "mtv_chilloutzone_book.md"
SUMMARY_PATH = DATA_ROOT / "mtv_chilloutzone_summary.txt"

ASSET_EXTENSIONS = {
    ".css",
    ".gif",
    ".ico",
    ".jpeg",
    ".jpg",
    ".js",
    ".png",
    ".svg",
    ".webp",
    ".woff",
    ".woff2",
}
HTML_EXTENSIONS = {".htm", ".html", ".asp", ".php"}
ANCILLARY_PAGES = {
    "index.htm",
    "newacrosseurope.htm",
    "screenshots.htm",
    "tips-recommended.htm",
}
VIDEO_EXCLUDED_NAMES = {
    "watchthevideos.htm",
    "screenshots.htm",
    "intros.htm",
    "intros-promos-vids.htm",
}
BLOCK_TAGS = {
    "address",
    "article",
    "aside",
    "blockquote",
    "body",
    "br",
    "caption",
    "div",
    "dd",
    "dl",
    "dt",
    "fieldset",
    "figcaption",
    "figure",
    "footer",
    "form",
    "h1",
    "h2",
    "h3",
    "h4",
    "h5",
    "h6",
    "header",
    "hr",
    "li",
    "main",
    "nav",
    "ol",
    "p",
    "section",
    "table",
    "td",
    "th",
    "tr",
    "ul",
}
SKIP_LINE_PREFIXES = (
    "home",
    "playlist archive",
    "pick another year",
    "screenshots",
    "tips & recommendations",
    "tips and recommendations",
    "contact the webmaster",
    "new across europe",
    "more from ",
)
DATE_RE = re.compile(r"\b(\d{1,2}/\d{1,2}/\d{2,4})\b")
HEADER_RE = re.compile(
    r"^(?P<network>.+?)\s*-\s*(?P<day>[^,]+),\s*(?P<date>\d{1,2}/\d{1,2}/\d{2,4})(?P<suffix>.*)$",
    re.IGNORECASE,
)
TRACK_QUOTED_RE = re.compile(
    r'^(?P<artist>.+?)\s+-\s+["\'](?P<title>.+?)["\'](?:\s*-\s*(?P<notes>.+))?$'
)
TRACK_UNQUOTED_RE = re.compile(
    r"^(?P<artist>.+?)\s+-\s+(?P<title>.+?)(?:\s*-\s*(?P<notes>.+))?$"
)
CSS_URL_RE = re.compile(r"url\((?P<quote>['\"]?)(?P<url>[^)\"']+)(?P=quote)\)", re.IGNORECASE)


@dataclass(frozen=True)
class LinkRef:
    url: str
    kind: str


@dataclass
class FetchRecord:
    url: str
    status: int
    content_type: str
    charset: str
    bytes_saved: int
    sha256: str
    local_path: str
    fetched_at_utc: str


class HtmlLinkCollector(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.refs: list[LinkRef] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attrs_map = {name.lower(): value for name, value in attrs if value}
        if tag == "a" and attrs_map.get("href"):
            self.refs.append(LinkRef(attrs_map["href"], "page"))
        if tag in {"img", "script"} and attrs_map.get("src"):
            self.refs.append(LinkRef(attrs_map["src"], "asset"))
        if tag == "link" and attrs_map.get("href"):
            self.refs.append(LinkRef(attrs_map["href"], "asset"))
        if attrs_map.get("background"):
            self.refs.append(LinkRef(attrs_map["background"], "asset"))
        if attrs_map.get("style"):
            for ref in extract_css_urls(attrs_map["style"]):
                self.refs.append(LinkRef(ref, "asset"))


class HtmlTextExtractor(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.skip_depth = 0

    def push_break(self) -> None:
        if not self.parts or self.parts[-1] != "\n":
            self.parts.append("\n")

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag in {"script", "style"}:
            self.skip_depth += 1
            return
        if self.skip_depth:
            return
        if tag in BLOCK_TAGS:
            self.push_break()

    def handle_endtag(self, tag: str) -> None:
        if tag in {"script", "style"} and self.skip_depth:
            self.skip_depth -= 1
            return
        if self.skip_depth:
            return
        if tag in BLOCK_TAGS:
            self.push_break()

    def handle_data(self, data: str) -> None:
        if not self.skip_depth:
            collapsed = re.sub(r"\s+", " ", data)
            if collapsed:
                self.parts.append(collapsed)

    def text(self) -> str:
        return "".join(self.parts)


def extract_css_urls(text: str) -> list[str]:
    return [match.group("url").strip() for match in CSS_URL_RE.finditer(text)]


def canonicalize_url(raw_url: str, base_url: str) -> str | None:
    if not raw_url:
        return None
    candidate = raw_url.strip()
    if not candidate or candidate.startswith("#"):
        return None
    if any(char.isspace() for char in candidate):
        return None
    if candidate.lower().startswith(("mailto:", "javascript:", "tel:", "data:")):
        return None

    joined = urljoin(base_url, candidate)
    parsed = urlparse(joined)
    if parsed.scheme.lower() not in {"http", "https"}:
        return None

    host = parsed.netloc.lower()
    if ":" in host:
        host = host.split(":", 1)[0]
    if host not in ALLOWED_HOSTS:
        return None

    path = parsed.path or "/"
    trailing_slash = path.endswith("/")
    normalized = posixpath.normpath(unquote(path))
    if trailing_slash and not normalized.endswith("/"):
        normalized += "/"
    if not normalized.startswith("/"):
        normalized = "/" + normalized
    if normalized == "/.":
        normalized = "/"

    return urlunparse(("https", CANONICAL_HOST, normalized, "", parsed.query, ""))


def url_to_local_path(url: str) -> Path:
    parsed = urlparse(url)
    path = parsed.path or "/"
    if path.endswith("/"):
        path = path + "index.html"
    if path == "/":
        path = "/index.html"

    safe_path = Path(path.lstrip("/"))
    if parsed.query:
        suffix = hashlib.sha1(parsed.query.encode("utf-8")).hexdigest()[:12]
        safe_path = safe_path.with_name(f"{safe_path.stem}__{suffix}{safe_path.suffix}")
    return MIRROR_ROOT / safe_path


def detect_charset(content_type: str, body: bytes) -> str:
    match = re.search(r"charset=([A-Za-z0-9._-]+)", content_type, re.IGNORECASE)
    if match:
        return match.group(1)

    meta_match = re.search(
        rb"charset\s*=\s*['\"]?\s*([A-Za-z0-9._-]+)",
        body[:4096],
        re.IGNORECASE,
    )
    if meta_match:
        return meta_match.group(1).decode("ascii", errors="ignore")

    return "windows-1252"


def decode_bytes(body: bytes, charset: str) -> str:
    for encoding in (charset, "windows-1252", "latin-1", "utf-8"):
        try:
            return body.decode(encoding)
        except (LookupError, UnicodeDecodeError):
            continue
    return body.decode("utf-8", errors="replace")


def localize_same_host_urls(text: str) -> str:
    patterns = [
        r"https?://(?:www\.)?mtv-chilloutzone\.com",
        r"//(?:www\.)?mtv-chilloutzone\.com",
    ]
    localized = text
    for pattern in patterns:
        localized = re.sub(pattern, "", localized, flags=re.IGNORECASE)
    return localized


def is_html_page(url: str) -> bool:
    path = urlparse(url).path
    name = Path(path).name.lower()
    if name in ANCILLARY_PAGES or name == "playlistarchive.htm":
        return True
    return Path(name).suffix.lower() in HTML_EXTENSIONS


def is_expandable_archive_page(url: str) -> bool:
    name = Path(urlparse(url).path).name.lower()
    if name == "playlistarchive.htm":
        return True
    return name.startswith("playlist") or name.startswith("playlists") or name.startswith("vh1")


def should_fetch_page(url: str) -> bool:
    name = Path(urlparse(url).path).name.lower()
    if name in ANCILLARY_PAGES:
        return True
    if name == "playlistarchive.htm":
        return True
    return name.startswith("playlist") or name.startswith("playlists") or name.startswith("vh1")


def should_exclude_url(url: str, exclude_video: bool = False) -> bool:
    if not exclude_video:
        return False

    name = Path(urlparse(url).path).name.lower()
    if name in VIDEO_EXCLUDED_NAMES:
        return True
    return name.startswith("ss-")


def crawl_seeds(full_site: bool) -> list[str]:
    return [ROOT_URL, BASE_URL] if full_site else [BASE_URL]


def should_queue_candidate(parent_url: str, candidate: str, ref_kind: str, full_site: bool, exclude_video: bool = False) -> bool:
    if should_exclude_url(candidate, exclude_video=exclude_video):
        return False

    if ref_kind == "asset":
        return True

    if full_site:
        return True

    if ref_kind == "page" and is_html_page(candidate) and should_fetch_page(candidate):
        return is_expandable_archive_page(parent_url) or Path(urlparse(candidate).path).name.lower() in ANCILLARY_PAGES

    return False


def fetch_url(url: str) -> tuple[int, str, str, bytes]:
    request = Request(
        url,
        headers={
            "User-Agent": USER_AGENT,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "en-US,en;q=0.7",
        },
    )
    try:
        with urlopen(request, timeout=30) as response:
            body = response.read()
            content_type = response.headers.get("Content-Type", "")
            charset = detect_charset(content_type, body)
            return response.status, content_type, charset, body
    except HTTPError as exc:
        body = exc.read()
        content_type = exc.headers.get("Content-Type", "")
        charset = detect_charset(content_type, body)
        return exc.code, content_type, charset, body
    except URLError as exc:
        raise RuntimeError(f"network error for {url}: {exc}") from exc


def save_content(url: str, content_type: str, charset: str, body: bytes) -> tuple[Path, bytes]:
    local_path = url_to_local_path(url)
    local_path.parent.mkdir(parents=True, exist_ok=True)

    output = body
    lower_type = content_type.lower()
    if "text/html" in lower_type or local_path.suffix.lower() in HTML_EXTENSIONS:
        text = decode_bytes(body, charset)
        localized = localize_same_host_urls(text)
        output = localized.encode(charset or "utf-8", errors="replace")
    elif "text/css" in lower_type or local_path.suffix.lower() == ".css":
        text = decode_bytes(body, charset)
        localized = localize_same_host_urls(text)
        output = localized.encode(charset or "utf-8", errors="replace")

    local_path.write_bytes(output)
    return local_path, output


def parse_links(url: str, content_type: str, charset: str, body: bytes) -> list[LinkRef]:
    lower_type = content_type.lower()
    suffix = Path(urlparse(url).path).suffix.lower()
    if "text/html" in lower_type or suffix in HTML_EXTENSIONS:
        parser = HtmlLinkCollector()
        parser.feed(decode_bytes(body, charset))
        return parser.refs
    if "text/css" in lower_type or suffix == ".css":
        text = decode_bytes(body, charset)
        return [LinkRef(ref, "asset") for ref in extract_css_urls(text)]
    return []


def fetch_and_store_url(url: str) -> tuple[FetchRecord, list[LinkRef]]:
    status, content_type, charset, body = fetch_url(url)
    fetched_at = datetime.now(timezone.utc).isoformat()
    if status >= 400:
        return (
            FetchRecord(
                url=url,
                status=status,
                content_type=content_type,
                charset=charset,
                bytes_saved=0,
                sha256="",
                local_path="",
                fetched_at_utc=fetched_at,
            ),
            [],
        )

    local_path, saved_body = save_content(url, content_type, charset, body)
    record = FetchRecord(
        url=url,
        status=status,
        content_type=content_type,
        charset=charset,
        bytes_saved=len(saved_body),
        sha256=hashlib.sha256(saved_body).hexdigest(),
        local_path=str(local_path.relative_to(WORKSPACE_ROOT)),
        fetched_at_utc=fetched_at,
    )
    refs = parse_links(url, content_type, charset, body)
    return record, refs


def crawl_site(full_site: bool = False, exclude_video: bool = False) -> list[FetchRecord]:
    seeds = crawl_seeds(full_site)
    filtered_seeds = [seed for seed in seeds if not should_exclude_url(seed, exclude_video=exclude_video)]
    queue: deque[str] = deque(filtered_seeds)
    queued = set(filtered_seeds)
    seen: set[str] = set()
    records: list[FetchRecord] = []

    while queue:
        url = queue.popleft()
        queued.discard(url)
        if url in seen:
            continue
        seen.add(url)

        record, refs = fetch_and_store_url(url)
        records.append(record)
        if record.status >= 400:
            print(f"[fetch] {record.status} {url}", flush=True)
            time.sleep(0.08)
            continue

        for ref in refs:
            candidate = canonicalize_url(ref.url, url)
            if not candidate or candidate in seen or candidate in queued:
                continue

            if should_queue_candidate(url, candidate, ref.kind, full_site, exclude_video=exclude_video):
                queue.append(candidate)
                queued.add(candidate)

        if len(records) % 50 == 0:
            print(f"[progress] fetched {len(records)} urls", flush=True)
        time.sleep(0.08)

    return records


def discover_missing_urls(records: Iterable[FetchRecord], attempted: set[str], full_site: bool = False, exclude_video: bool = False) -> list[str]:
    known_urls = {record.url for record in records}
    missing: set[str] = set()

    for seed in crawl_seeds(full_site):
        if should_exclude_url(seed, exclude_video=exclude_video):
            continue
        if seed not in known_urls and seed not in attempted:
            missing.add(seed)

    for record in records:
        if record.status >= 400 or not record.local_path or not is_html_page(record.url):
            continue

        local_path = WORKSPACE_ROOT / record.local_path
        refs = parse_links(record.url, record.content_type, record.charset, local_path.read_bytes())
        for ref in refs:
            candidate = canonicalize_url(ref.url, record.url)
            if not candidate or candidate in known_urls or candidate in attempted or candidate in missing:
                continue

            if should_queue_candidate(record.url, candidate, ref.kind, full_site, exclude_video=exclude_video):
                missing.add(candidate)

    return sorted(missing)


def resume_crawl_from_mirror(full_site: bool = False, exclude_video: bool = False) -> list[FetchRecord]:
    attempted: set[str] = set()
    while True:
        records = load_records_from_mirror()
        if not records:
            return crawl_site(full_site=full_site, exclude_video=exclude_video)

        missing = discover_missing_urls(records, attempted, full_site=full_site, exclude_video=exclude_video)
        if not missing:
            return records

        print(f"[resume] fetching {len(missing)} missing urls", flush=True)
        for index, url in enumerate(missing, start=1):
            record, _ = fetch_and_store_url(url)
            attempted.add(url)
            if record.status >= 400:
                print(f"[resume] {record.status} {url}", flush=True)
            if index % 50 == 0:
                print(f"[resume] fetched {index}/{len(missing)}", flush=True)
            time.sleep(0.08)


def local_record_map(records: Iterable[FetchRecord]) -> dict[str, FetchRecord]:
    return {record.url: record for record in records if record.local_path}


def discover_local_reachable_urls(records: Iterable[FetchRecord], full_site: bool = False, exclude_video: bool = False) -> set[str]:
    record_by_url = local_record_map(records)
    queue: deque[str] = deque(
        seed
        for seed in crawl_seeds(full_site)
        if seed in record_by_url and not should_exclude_url(seed, exclude_video=exclude_video)
    )
    seen: set[str] = set()

    while queue:
        url = queue.popleft()
        if url in seen:
            continue
        seen.add(url)

        record = record_by_url.get(url)
        if not record:
            continue

        local_path = WORKSPACE_ROOT / record.local_path
        refs = parse_links(record.url, record.content_type, record.charset, local_path.read_bytes())
        for ref in refs:
            candidate = canonicalize_url(ref.url, record.url)
            if not candidate or candidate in seen or candidate not in record_by_url:
                continue
            if should_queue_candidate(record.url, candidate, ref.kind, full_site, exclude_video=exclude_video):
                queue.append(candidate)

    return seen


def prune_local_mirror(full_site: bool = False, exclude_video: bool = False) -> list[str]:
    records = load_records_from_mirror()
    keep_urls = discover_local_reachable_urls(records, full_site=full_site, exclude_video=exclude_video)
    deleted: list[str] = []

    for record in records:
        if not record.local_path:
            continue
        if record.url in keep_urls:
            continue

        path = WORKSPACE_ROOT / record.local_path
        if path.exists():
            path.unlink()
            deleted.append(record.local_path)

    for directory in sorted((p for p in MIRROR_ROOT.rglob("*") if p.is_dir()), key=lambda p: len(p.parts), reverse=True):
        try:
            directory.rmdir()
        except OSError:
            continue

    return deleted


def normalize_line(text: str) -> str:
    normalized = text.replace("\xa0", " ").replace("\ufeff", " ")
    normalized = re.sub(r"\s+", " ", normalized)
    return normalized.strip()


def extract_text_lines(html_text: str) -> list[str]:
    parser = HtmlTextExtractor()
    parser.feed(html_text)
    raw_lines = parser.text().splitlines()
    lines: list[str] = []
    for raw in raw_lines:
        line = normalize_line(raw)
        if not line:
            continue
        if line.lower() == "o:p":
            continue
        if not lines or lines[-1] != line:
            lines.append(line)
    return lines


def parse_broadcast_header(line: str) -> dict[str, str] | None:
    upper = line.upper()
    if "CHILL OUT" not in upper and "CHLL OUT" not in upper:
        return None
    date_match = DATE_RE.search(line)
    if not date_match:
        return None

    network = line
    day_of_week = ""
    date_text = date_match.group(1)
    suffix = ""

    match = HEADER_RE.match(line)
    if match:
        network = normalize_line(match.group("network"))
        day_of_week = normalize_line(match.group("day"))
        date_text = match.group("date")
        suffix = normalize_line(match.group("suffix"))

    date_iso = ""
    for pattern in ("%d/%m/%Y", "%d/%m/%y"):
        try:
            date_iso = datetime.strptime(date_text, pattern).date().isoformat()
            break
        except ValueError:
            continue

    network_upper = network.upper()
    show_name = "CHILL OUT ZONE" if "CHILL OUT ZONE" in network_upper or "CHLL OUT ZONE" in network_upper else "CHILL OUT"
    show_section = "VH1" if "VH1" in network.upper() else "MTV" if "MTV" in network.upper() else ""
    return {
        "network": network,
        "show_name": show_name,
        "show_section": show_section,
        "broadcast_date": date_iso,
        "broadcast_date_text": date_text,
        "day_of_week": day_of_week,
        "broadcast_header_suffix": suffix,
        "broadcast_header_raw": line,
    }


def normalize_edition(network: str) -> str:
    prefix = re.split(r"CH(?:I)?LL OUT(?: ZONE)?", network, maxsplit=1, flags=re.IGNORECASE)[0]
    edition = normalize_line(prefix)
    edition = re.sub(r"(?:'s|’s)\s*$", "", edition, flags=re.IGNORECASE)
    return edition or network


def should_skip_line(line: str) -> bool:
    lowered = line.lower()
    if lowered.startswith(SKIP_LINE_PREFIXES):
        return True
    if lowered in {"playlist archive main", "forum"}:
        return True
    return False


def parse_track_line(raw_line: str) -> tuple[str, str, str, str, str]:
    track_kind = "subentry" if raw_line.startswith("- ") else "track"
    working = raw_line[2:].strip() if raw_line.startswith("- ") else raw_line

    for pattern in (TRACK_QUOTED_RE, TRACK_UNQUOTED_RE):
        match = pattern.match(working)
        if not match:
            continue
        artist = normalize_line(match.group("artist"))
        title = normalize_line(match.group("title"))
        notes = normalize_line(match.group("notes") or "")
        if artist and title:
            return track_kind, "parsed", artist, title, notes

    return "note", "raw_only", "", "", normalize_line(working)


def is_playlist_content_page(record: FetchRecord) -> bool:
    name = Path(record.local_path).name.lower()
    if not name:
        return False
    return name.startswith("playlist") or name.startswith("playlists") or name.startswith("vh1")


def extract_tracks(records: Iterable[FetchRecord]) -> list[dict[str, str]]:
    rows: list[dict[str, str]] = []

    for record in records:
        if record.status >= 400 or not record.local_path or not is_playlist_content_page(record):
            continue

        local_path = WORKSPACE_ROOT / record.local_path
        html_text = decode_bytes(local_path.read_bytes(), "windows-1252")
        lines = extract_text_lines(html_text)

        current_header: dict[str, str] | None = None
        broadcast_index = 0
        track_index = 0

        for line in lines:
            header = parse_broadcast_header(line)
            if header:
                broadcast_index += 1
                track_index = 0
                current_header = header
                continue

            if current_header is None:
                continue
            if should_skip_line(line):
                continue

            track_kind, parser_status, artist, title, notes = parse_track_line(line)
            track_index += 1
            edition = normalize_edition(current_header["network"])
            year = current_header["broadcast_date"][:4] if current_header["broadcast_date"] else ""
            rows.append(
                {
                    "year": year,
                    "broadcast_date": current_header["broadcast_date"],
                    "broadcast_date_text": current_header["broadcast_date_text"],
                    "day_of_week": current_header["day_of_week"],
                    "edition": edition,
                    "show_section": current_header["show_section"],
                    "network": current_header["network"],
                    "show_name": current_header["show_name"],
                    "broadcast_header_raw": current_header["broadcast_header_raw"],
                    "broadcast_header_suffix": current_header["broadcast_header_suffix"],
                    "broadcast_index_on_page": str(broadcast_index),
                    "song_number": str(track_index),
                    "row_type": track_kind,
                    "parser_status": parser_status,
                    "artist": artist,
                    "song_title": title,
                    "release_or_notes": notes,
                    "raw_song_line": line,
                    "source_page": Path(record.local_path).name,
                    "source_url": record.url,
                    "local_path": record.local_path,
                }
            )

    return rows


def annotate_broadcast_instances(rows: list[dict[str, str]]) -> None:
    groups: dict[tuple[str, str], dict[str, str]] = {}
    for row in rows:
        key = (row["source_url"], row["broadcast_index_on_page"])
        groups.setdefault(key, row)

    ordered_groups = sorted(
        groups.items(),
        key=lambda item: (
            item[1]["year"] or "9999",
            item[1]["broadcast_date"] or "9999-12-31",
            item[1]["edition"] or "zzzz",
            item[1]["source_page"],
            int(item[1]["broadcast_index_on_page"]),
        ),
    )
    totals = Counter(
        (row["broadcast_date"] or row["broadcast_date_text"], row["edition"] or row["network"])
        for _, row in ordered_groups
    )
    occurrences: Counter[tuple[str, str]] = Counter()
    annotations: dict[tuple[str, str], tuple[str, str, str]] = {}

    for key, row in ordered_groups:
        day_key = (row["broadcast_date"] or row["broadcast_date_text"], row["edition"] or row["network"])
        occurrences[day_key] += 1
        occurrence = str(occurrences[day_key])
        total = str(totals[day_key])
        slug = re.sub(r"[^A-Za-z0-9]+", "_", row["edition"] or row["network"]).strip("_") or "unknown"
        source_stem = Path(row["source_page"]).stem
        broadcast_instance_id = "__".join(
            [
                row["broadcast_date"] or row["broadcast_date_text"] or "unknown-date",
                slug,
                source_stem,
                row["broadcast_index_on_page"],
            ]
        )
        annotations[key] = (occurrence, total, broadcast_instance_id)

    for row in rows:
        key = (row["source_url"], row["broadcast_index_on_page"])
        occurrence, total, broadcast_instance_id = annotations[key]
        row["edition_day_occurrence"] = occurrence
        row["edition_day_total_occurrences"] = total
        row["broadcast_instance_id"] = broadcast_instance_id


def write_manifest(records: Iterable[FetchRecord]) -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    with MANIFEST_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
                "url",
                "status",
                "content_type",
                "charset",
                "bytes_saved",
                "sha256",
                "local_path",
                "fetched_at_utc",
            ],
        )
        writer.writeheader()
        for record in records:
            writer.writerow(
                {
                    "url": record.url,
                    "status": record.status,
                    "content_type": record.content_type,
                    "charset": record.charset,
                    "bytes_saved": record.bytes_saved,
                    "sha256": record.sha256,
                    "local_path": record.local_path,
                    "fetched_at_utc": record.fetched_at_utc,
                }
            )


def write_tracks_csv(rows: Iterable[dict[str, str]]) -> None:
    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    with TRACKS_CSV_PATH.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(
            handle,
            fieldnames=[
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
                "broadcast_instance_id",
                "song_number",
                "row_type",
                "parser_status",
                "artist",
                "song_title",
                "release_or_notes",
                "raw_song_line",
                "source_url",
                "local_path",
                "source_page",
            ],
        )
        writer.writeheader()
        for row in rows:
            writer.writerow(row)


def write_book(rows: list[dict[str, str]]) -> None:
    grouped: dict[str, list[dict[str, str]]] = {}
    for row in rows:
        grouped.setdefault(row["broadcast_instance_id"], []).append(row)

    lines = [
        "# MTV Chill Out Zone Archive Book",
        "",
        "Source: https://www.mtv-chilloutzone.com/playlistarchive.htm",
        "",
    ]

    current_year = None
    ordered_groups = sorted(
        grouped.items(),
        key=lambda item: (
            item[1][0]["year"] or "9999",
            item[1][0]["broadcast_date"] or "9999-12-31",
            item[1][0]["edition"] or "zzzz",
            int(item[1][0]["edition_day_occurrence"]),
            item[1][0]["source_page"],
            int(item[1][0]["broadcast_index_on_page"]),
        ),
    )

    for _, entries in ordered_groups:
        first = entries[0]
        year = first["year"] or "Unknown Year"
        broadcast_date = first["broadcast_date"] or first["broadcast_date_text"] or "Unknown Date"
        day_of_week = first["day_of_week"] or "Unknown Day"
        edition = first["edition"] or first["network"] or "Unknown Edition"
        if year != current_year:
            if current_year is not None:
                lines.append("")
            lines.append(f"## {year}")
            lines.append("")
            current_year = year

        heading = f"### {broadcast_date} | {day_of_week} | {edition}"
        if int(first["edition_day_total_occurrences"]) > 1:
            heading += f" | Occurrence {first['edition_day_occurrence']}"
        lines.append(heading)
        lines.append("")
        lines.append(f"Source page: {first['source_page']}")
        lines.append("")

        for row in sorted(entries, key=lambda row: int(row["song_number"])):
            if row["parser_status"] == "parsed":
                line = f"{row['song_number']}. {row['raw_song_line']}"
            else:
                line = f"{row['song_number']}. [unparsed] {row['raw_song_line']}"
            lines.append(line)

        lines.append("")

    BOOK_PATH.write_text("\n".join(lines).rstrip() + "\n", encoding="utf-8")


def write_summary(records: list[FetchRecord], rows: list[dict[str, str]]) -> None:
    html_pages = sum(1 for record in records if "html" in record.content_type.lower() or Path(record.local_path).suffix.lower() in HTML_EXTENSIONS)
    assets = sum(1 for record in records if record.local_path and Path(record.local_path).suffix.lower() in ASSET_EXTENSIONS)
    failures = sum(1 for record in records if record.status >= 400)
    broadcast_instances = len({row["broadcast_instance_id"] for row in rows})

    SUMMARY_PATH.write_text(
        "\n".join(
            [
                f"Fetched URLs: {len(records)}",
                f"HTML pages: {html_pages}",
                f"Assets: {assets}",
                f"Failed fetches: {failures}",
                f"Broadcast instances extracted: {broadcast_instances}",
                f"Track rows extracted: {len(rows)}",
                f"Mirror root: {MIRROR_ROOT.relative_to(WORKSPACE_ROOT)}",
                f"Manifest CSV: {MANIFEST_PATH.relative_to(WORKSPACE_ROOT)}",
                f"Tracks CSV: {TRACKS_CSV_PATH.relative_to(WORKSPACE_ROOT)}",
                f"Book export: {BOOK_PATH.relative_to(WORKSPACE_ROOT)}",
            ]
        )
        + "\n",
        encoding="utf-8",
    )


def content_type_for_path(path: Path) -> str:
    guessed, _ = mimetypes.guess_type(path.name)
    return guessed or "application/octet-stream"


def load_records_from_mirror() -> list[FetchRecord]:
    records: list[FetchRecord] = []
    if not MIRROR_ROOT.exists():
        return records

    for path in sorted(p for p in MIRROR_ROOT.rglob("*") if p.is_file()):
        rel = path.relative_to(MIRROR_ROOT).as_posix()
        url = f"https://{CANONICAL_HOST}/{rel}"
        body = path.read_bytes()
        records.append(
            FetchRecord(
                url=url,
                status=200,
                content_type=content_type_for_path(path),
                charset="windows-1252",
                bytes_saved=path.stat().st_size,
                sha256=hashlib.sha256(body).hexdigest(),
                local_path=str(path.relative_to(WORKSPACE_ROOT)),
                fetched_at_utc=datetime.fromtimestamp(path.stat().st_mtime, tz=timezone.utc).isoformat(),
            )
        )
    return records


def main() -> int:
    args = sys.argv[1:]
    extract_only = "--extract-only" in args
    resume_only = "--resume" in args
    prune_only = "--prune-mirror" in args
    full_site = "--full-site" in args
    exclude_video = ("--exclude-video" in args) or (full_site and "--include-video" not in args)
    MIRROR_ROOT.mkdir(parents=True, exist_ok=True)
    DATA_ROOT.mkdir(parents=True, exist_ok=True)

    if prune_only:
        print("[start] pruning local mirror", flush=True)
        deleted = prune_local_mirror(full_site=full_site, exclude_video=exclude_video)
        print(f"[prune] deleted {len(deleted)} files", flush=True)
        records = load_records_from_mirror()
    elif resume_only:
        if full_site:
            print("[start] resuming full-site crawl from existing local mirror", flush=True)
        else:
            print("[start] resuming crawl from existing local mirror", flush=True)
        records = resume_crawl_from_mirror(full_site=full_site, exclude_video=exclude_video)
    elif extract_only:
        print("[start] loading existing local mirror", flush=True)
        records = load_records_from_mirror()
    else:
        if full_site:
            print("[start] crawling full mtv-chilloutzone site", flush=True)
        else:
            print("[start] crawling mtv-chilloutzone archive", flush=True)
        records = crawl_site(full_site=full_site, exclude_video=exclude_video)

    write_manifest(records)

    print("[parse] extracting track rows", flush=True)
    rows = extract_tracks(records)
    rows.sort(
        key=lambda row: (
            row["year"] or "9999",
            row["broadcast_date"] or "9999-12-31",
            row["edition"] or "zzzz",
            int(row["broadcast_index_on_page"]),
            int(row["song_number"]),
        )
    )
    annotate_broadcast_instances(rows)
    write_tracks_csv(rows)
    write_book(rows)
    write_summary(records, rows)

    print(f"[done] manifest: {MANIFEST_PATH.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] tracks: {TRACKS_CSV_PATH.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] book: {BOOK_PATH.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] mirror: {MIRROR_ROOT.relative_to(WORKSPACE_ROOT)}", flush=True)
    print(f"[done] track rows: {len(rows)}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())

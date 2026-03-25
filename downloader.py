#!/usr/bin/env python3
"""
Bulk-download tracks from an Exportify (Spotify) CSV via TIDAL.

Uses the tidalapi library for authentication (OAuth device flow) and
stream URL resolution, supporting HIGH (AAC 320 kbps) and LOSSLESS (FLAC).
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
import sys
import time
from pathlib import Path
from typing import Any, Iterable, Optional

import requests
import tidalapi
from mutagen.flac import FLAC, Picture
from mutagen.mp4 import MP4, MP4Cover
from tqdm import tqdm

SESSION_FILE = Path.home() / ".tidal_session.json"
DOWNLOAD_LOG = Path.home() / ".tidal_downloaded.json"

# Exportify column names (case-sensitive)
COL_TRACK = "Track Name"
COL_ARTIST = "Artist Name(s)"
COL_ALBUM = "Album Name"
COL_TRACK_NUM = "Track Number"
COL_DISC = "Disc Number"
COL_ISRC = "ISRC"

QUALITY_MAP = {
    "LOW": tidalapi.Quality.low_96k,
    "HIGH": tidalapi.Quality.low_320k,
    "LOSSLESS": tidalapi.Quality.high_lossless,
    "HI_RES": tidalapi.Quality.hi_res_lossless,
}
EXT_MAP = {
    tidalapi.Quality.low_96k: "m4a",
    tidalapi.Quality.low_320k: "m4a",
    tidalapi.Quality.high_lossless: "flac",
    tidalapi.Quality.hi_res_lossless: "flac",
}


def sanitize_path_component(name: str, max_len: int = 200) -> str:
    if not name:
        return "Unknown"
    s = str(name).strip()
    s = re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", s)
    s = re.sub(r"\s+", " ", s).strip()
    if len(s) > max_len:
        s = s[: max_len - 3] + "..."
    return s or "Unknown"


def get_session(quality: tidalapi.Quality) -> tidalapi.Session:
    """Return an authenticated tidalapi Session, logging in if needed."""
    session = tidalapi.Session(tidalapi.Config(quality=quality))

    if SESSION_FILE.exists():
        try:
            session.load_session_from_file(SESSION_FILE)
            if session.check_login():
                return session
        except Exception:
            pass

    print("\nTIDAL login required.")
    session.login_oauth_simple()
    session.save_session_to_file(SESSION_FILE)
    return session


def find_track(
    session: tidalapi.Session,
    title: str,
    artist: str,
    isrc: Optional[str] = None,
) -> Optional[tidalapi.Track]:
    """Look up a track by ISRC first, then by text search."""
    if isrc:
        try:
            results = session.search(isrc, models=[tidalapi.Track], limit=5)
            for t in (results.get("tracks") or []):
                if (t.isrc or "").upper() == isrc.upper():
                    return t
        except Exception:
            pass

    query = f"{artist} {title}".strip()
    if not query:
        return None
    try:
        results = session.search(query, models=[tidalapi.Track], limit=10)
        tracks = results.get("tracks") or []
        return tracks[0] if tracks else None
    except Exception:
        return None


def build_output_path(
    output_dir: Path,
    row: dict[str, str],
    track: tidalapi.Track,
    extension: str = "m4a",
) -> Path:
    artist = row.get(COL_ARTIST) or ""
    album = row.get(COL_ALBUM) or ""
    title = row.get(COL_TRACK) or ""

    if not artist.strip() and track.artist:
        artist = track.artist.name or ""
    if not album.strip() and track.album:
        album = track.album.name or ""
    if not title.strip():
        title = track.name or "track"

    disc_s = row.get(COL_DISC, "").strip() or str(track.volume_num or 1)
    num_s = row.get(COL_TRACK_NUM, "").strip() or str(track.track_num or 0)
    try:
        disc = int(float(disc_s))
    except ValueError:
        disc = 1
    try:
        num = int(float(num_s))
    except ValueError:
        num = 0

    prefix = f"{disc}-{num:02d}" if disc > 1 else f"{num:02d}"
    if num == 0:
        prefix = "00"

    safe_artist = sanitize_path_component(artist)
    safe_album = sanitize_path_component(album)
    safe_title = sanitize_path_component(title)
    filename = f"{prefix} - {safe_title}.{extension}"
    return output_dir / safe_artist / safe_album / filename


def download_url_to_file(url: str, dest: Path, session: requests.Session) -> None:
    dest.parent.mkdir(parents=True, exist_ok=True)
    tmp = dest.with_suffix(dest.suffix + ".part")
    with session.get(url, stream=True, timeout=120) as r:
        r.raise_for_status()
        with open(tmp, "wb") as f:
            for chunk in r.iter_content(chunk_size=256 * 1024):
                if chunk:
                    f.write(chunk)
    tmp.replace(dest)


def fetch_cover(track: tidalapi.Track, http: requests.Session) -> Optional[bytes]:
    """Download the album cover image bytes (JPEG), or None on failure."""
    try:
        url = track.album.image(1280)
        r = http.get(url, timeout=30)
        r.raise_for_status()
        return r.content
    except Exception:
        return None


def embed_metadata(path: Path, track: tidalapi.Track, cover: Optional[bytes]) -> None:
    """Write title/artist/album/track-number/cover-art tags into the file."""
    suffix = path.suffix.lower()

    artists = ", ".join(a.name for a in (track.artists or []) if a.name) or (
        track.artist.name if track.artist else ""
    )
    album_artist = track.album.artist.name if (track.album and track.album.artist) else artists
    album_name = track.album.name if track.album else ""
    year = ""
    if track.album and track.album.release_date:
        try:
            year = str(track.album.release_date.year)
        except Exception:
            pass

    if suffix == ".flac":
        audio = FLAC(path)
        audio["title"] = [track.name or ""]
        audio["artist"] = [artists]
        audio["albumartist"] = [album_artist]
        audio["album"] = [album_name]
        audio["tracknumber"] = [str(track.track_num or 0)]
        audio["discnumber"] = [str(track.volume_num or 1)]
        if year:
            audio["date"] = [year]
        if cover:
            pic = Picture()
            pic.data = cover
            pic.type = 3  # front cover
            pic.mime = "image/jpeg"
            audio.clear_pictures()
            audio.add_picture(pic)
        audio.save()

    elif suffix == ".m4a":
        audio = MP4(path)
        audio["\xa9nam"] = [track.name or ""]
        audio["\xa9ART"] = [artists]
        audio["aART"] = [album_artist]
        audio["\xa9alb"] = [album_name]
        audio["trkn"] = [(track.track_num or 0, 0)]
        audio["disk"] = [(track.volume_num or 1, 0)]
        if year:
            audio["\xa9day"] = [year]
        if cover:
            audio["covr"] = [MP4Cover(cover, imageformat=MP4Cover.FORMAT_JPEG)]
        audio.save()


def append_failed(failed_path: Path, row: dict[str, str], reason: str) -> None:
    fieldnames = list(row.keys()) + ["failure_reason"]
    new_row = dict(row)
    new_row["failure_reason"] = reason
    failed_path.parent.mkdir(parents=True, exist_ok=True)
    write_header = not failed_path.exists()
    with failed_path.open("a", encoding="utf-8", newline="") as f:
        w = csv.DictWriter(f, fieldnames=fieldnames, extrasaction="ignore")
        if write_header:
            w.writeheader()
        w.writerow(new_row)


# ---------------------------------------------------------------------------
# Deduplication log (keyed by TIDAL track ID, persisted to ~/.tidal_downloaded.json)
# ---------------------------------------------------------------------------

def load_download_log() -> dict[str, Any]:
    if DOWNLOAD_LOG.exists():
        try:
            return json.loads(DOWNLOAD_LOG.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_download_log(log: dict[str, Any]) -> None:
    DOWNLOAD_LOG.write_text(json.dumps(log, indent=2, ensure_ascii=False), encoding="utf-8")


def is_downloaded(track_id: int | str) -> bool:
    return str(track_id) in load_download_log()


def mark_downloaded(track: tidalapi.Track, path: Path) -> None:
    log = load_download_log()
    log[str(track.id)] = {
        "title": track.name,
        "artist": track.artist.name if track.artist else "",
        "path": str(path),
        "ts": time.time(),
    }
    save_download_log(log)


# ---------------------------------------------------------------------------
# Album lookup
# ---------------------------------------------------------------------------

def find_album(
    session: tidalapi.Session,
    artist: str,
    album_name: str,
) -> Optional[tidalapi.Album]:
    """Search TIDAL for an album by artist + album name."""
    query = f"{artist} {album_name}".strip()
    if not query:
        return None
    try:
        results = session.search(query, models=[tidalapi.Album], limit=5)
        albums = results.get("albums") or []
        return albums[0] if albums else None
    except Exception:
        return None


# ---------------------------------------------------------------------------
# spotDL fallback
# ---------------------------------------------------------------------------

def spotdl_fallback(artist: str, title: str, output_dir: Path) -> bool:
    """
    Attempt to download a track via spotdl when TIDAL lookup fails.
    Returns True if spotdl exited successfully, False otherwise.
    """
    query = f"{artist} - {title}"
    template = str(output_dir / "{artists}" / "{album}" / "{title}.{output-ext}")
    try:
        result = subprocess.run(
            ["spotdl", "download", query, "--output", template],
            capture_output=True,
            text=True,
            timeout=180,
        )
        return result.returncode == 0
    except (FileNotFoundError, subprocess.TimeoutExpired, Exception):
        return False


# ---------------------------------------------------------------------------
# Programmatic download API (used by the Telegram bot)
# ---------------------------------------------------------------------------

def download_request(
    artist: str,
    title: Optional[str] = None,
    album: Optional[str] = None,
    quality: str = "HIGH",
    output_dir: Path = Path("downloads"),
    delay: float = 0.3,
    failed_path: Path = Path("failed.csv"),
) -> tuple[list[Path], list[str]]:
    """
    Download a single track or a full album programmatically (no CSV needed).

    Returns:
        (downloaded_paths, failure_messages)

    If ``album`` is provided the full album is downloaded; otherwise the single
    track identified by ``artist`` + ``title`` is downloaded.  Falls back to
    spotdl when TIDAL cannot find a track.
    """
    tidal_quality = QUALITY_MAP.get(quality.upper(), tidalapi.Quality.low_320k)
    extension = EXT_MAP.get(tidal_quality, "m4a")
    session = get_session(tidal_quality)
    dl_session = requests.Session()

    downloaded: list[Path] = []
    failures: list[str] = []

    def _download_track(track: tidalapi.Track, row: dict[str, str]) -> None:
        if is_downloaded(track.id):
            return
        out_path = build_output_path(output_dir, row, track, extension)
        if out_path.exists():
            mark_downloaded(track, out_path)
            downloaded.append(out_path)
            return
        if delay > 0:
            time.sleep(delay)
        try:
            stream_url = track.get_url()
            download_url_to_file(stream_url, out_path, dl_session)
            cover = fetch_cover(track, dl_session)
            embed_metadata(out_path, track, cover)
            mark_downloaded(track, out_path)
            downloaded.append(out_path)
        except Exception as exc:
            failures.append(f"{track.name}: download error: {exc}")
            for leftover in (out_path, out_path.with_suffix(out_path.suffix + ".part")):
                if leftover.exists():
                    try:
                        leftover.unlink()
                    except OSError:
                        pass

    if album:
        tidal_album = find_album(session, artist, album)
        if tidal_album is None:
            failures.append(f"Album not found on TIDAL: {artist} – {album}")
            return downloaded, failures
        try:
            tracks = tidal_album.tracks()
        except Exception as exc:
            failures.append(f"Failed to fetch album tracks: {exc}")
            return downloaded, failures
        for track in tracks:
            row = {
                COL_TRACK: track.name or "",
                COL_ARTIST: track.artist.name if track.artist else artist,
                COL_ALBUM: tidal_album.name or album,
                COL_TRACK_NUM: str(track.track_num or 0),
                COL_DISC: str(track.volume_num or 1),
                COL_ISRC: track.isrc or "",
            }
            _download_track(track, row)
    else:
        track_title = title or ""
        artist_q = primary_artist(artist)
        track = find_track(session, track_title, artist_q)
        if track is None and artist != artist_q:
            track = find_track(session, track_title, artist)

        if track is None:
            ok = spotdl_fallback(artist, track_title, output_dir)
            if not ok:
                failures.append(f"Not found on TIDAL or spotDL: {artist} – {track_title}")
                append_failed(
                    failed_path,
                    {COL_TRACK: track_title, COL_ARTIST: artist, COL_ALBUM: ""},
                    "not found on TIDAL or spotDL",
                )
            return downloaded, failures

        row = {
            COL_TRACK: track_title or track.name or "",
            COL_ARTIST: artist,
            COL_ALBUM: track.album.name if track.album else "",
            COL_TRACK_NUM: str(track.track_num or 0),
            COL_DISC: str(track.volume_num or 1),
            COL_ISRC: track.isrc or "",
        }
        _download_track(track, row)

    return downloaded, failures


def read_exportify_rows(path: Path) -> tuple[list[dict[str, str]], list[str]]:
    text = path.read_text(encoding="utf-8-sig", errors="replace")
    reader = csv.DictReader(text.splitlines())
    fieldnames = reader.fieldnames or []
    errors: list[str] = []
    for col in (COL_TRACK, COL_ARTIST, COL_ALBUM):
        if col not in fieldnames:
            errors.append(f"Missing column: {col!r} (Exportify headers must match)")
    rows: list[dict[str, str]] = []
    for row in reader:
        rows.append({k or "": (v or "").strip() for k, v in row.items()})
    return rows, errors


def primary_artist(artist_field: str) -> str:
    if not artist_field:
        return ""
    parts = re.split(r",|;", artist_field, maxsplit=1)
    return parts[0].strip()


def run(
    csv_path: Path,
    output_dir: Path,
    quality: tidalapi.Quality,
    delay: float,
    dry_run: bool,
    failed_path: Path,
) -> int:
    rows, col_errors = read_exportify_rows(csv_path)
    if col_errors:
        for e in col_errors:
            print(e, file=sys.stderr)
        return 2
    if not rows:
        print("No data rows in CSV.", file=sys.stderr)
        return 1

    session = get_session(quality)
    extension = EXT_MAP.get(quality, "m4a")
    dl_session = requests.Session()

    exit_code = 0
    for row in tqdm(rows, desc="Tracks", unit="track"):
        title = row.get(COL_TRACK, "").strip()
        artist_field = row.get(COL_ARTIST, "").strip()
        isrc = row.get(COL_ISRC, "").strip() or None

        if not title:
            if not dry_run:
                append_failed(failed_path, row, "missing Track Name")
            exit_code = 1
            continue

        artist_q = primary_artist(artist_field)
        track = find_track(session, title, artist_q, isrc)
        if track is None and artist_field != artist_q:
            track = find_track(session, title, artist_field, None)

        if track is None:
            if dry_run:
                tqdm.write(f"[dry-run] FAIL not found on TIDAL: {title!r}", file=sys.stderr)
            else:
                tqdm.write(f"[fallback] TIDAL miss, trying spotDL: {title!r}")
                ok = spotdl_fallback(artist_q or artist_field, title, output_dir)
                if not ok:
                    append_failed(failed_path, row, "not found on TIDAL or spotDL")
                    exit_code = 1
            continue

        out_path = build_output_path(output_dir, row, track, extension)

        if dry_run:
            tqdm.write(f"[dry-run] would download id={track.id} -> {out_path}")
            continue

        if is_downloaded(track.id):
            tqdm.write(f"[skip] already downloaded (id={track.id}): {title!r}")
            continue

        if out_path.exists():
            tqdm.write(f"[skip] exists: {out_path}")
            mark_downloaded(track, out_path)
            continue

        if delay > 0:
            time.sleep(delay)

        try:
            stream_url = track.get_url()
            download_url_to_file(stream_url, out_path, dl_session)
            cover = fetch_cover(track, dl_session)
            embed_metadata(out_path, track, cover)
            mark_downloaded(track, out_path)
        except Exception as e:
            append_failed(failed_path, row, f"download error: {e}")
            exit_code = 1
            for leftover in (out_path, out_path.with_suffix(out_path.suffix + ".part")):
                if leftover.exists():
                    try:
                        leftover.unlink()
                    except OSError:
                        pass

    return exit_code


def parse_args(argv: Optional[Iterable[str]] = None) -> argparse.Namespace:
    p = argparse.ArgumentParser(
        description="Download Exportify CSV tracks from TIDAL."
    )
    p.add_argument("csv_file", type=Path, help="Path to Exportify-exported .csv")
    p.add_argument(
        "--output",
        type=Path,
        default=Path("downloads"),
        help="Output root directory (default: ./downloads)",
    )
    p.add_argument(
        "--quality",
        choices=list(QUALITY_MAP.keys()),
        default="HIGH",
        help="Audio quality: LOW (96k AAC), HIGH (320k AAC), LOSSLESS (FLAC), HI_RES (default: HIGH)",
    )
    p.add_argument(
        "--delay",
        type=float,
        default=0.3,
        help="Seconds to sleep between downloads (default: 0.3)",
    )
    p.add_argument(
        "--dry-run",
        action="store_true",
        help="Resolve tracks and print actions without downloading",
    )
    p.add_argument(
        "--failed",
        type=Path,
        default=Path("failed.csv"),
        help="Append failures to this CSV (default: ./failed.csv)",
    )
    return p.parse_args(list(argv) if argv is not None else None)


def main() -> None:
    args = parse_args()
    if not args.csv_file.is_file():
        print(f"Not a file: {args.csv_file}", file=sys.stderr)
        sys.exit(2)
    quality = QUALITY_MAP[args.quality]
    code = run(
        csv_path=args.csv_file.resolve(),
        output_dir=args.output.resolve(),
        quality=quality,
        delay=args.delay,
        dry_run=args.dry_run,
        failed_path=args.failed.resolve(),
    )
    sys.exit(code)


if __name__ == "__main__":
    main()

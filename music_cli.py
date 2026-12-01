#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
music_cli -- type a song title, it plays.

Searches your local music folder first (fuzzy matching), then falls back to
YouTube when nothing is found locally. Lyrics come from a local .lrc/.txt file
when present, otherwise from LRCLIB -- and stay in sync while the song plays.

Usage:
    python music_cli.py                        # interactive mode
    python music_cli.py "bohemian rhapsody"    # one-shot play
    python music_cli.py -f "D:\\Music"         # use another folder

Interactive commands:
    /folder PATH   change the music folder
    /scan          rescan the folder
    /yt QUERY      search YouTube directly
    /lyrics TITLE  show lyrics (defaults to the last track)
    /vol 70        set volume (or /vol +10, /vol -10)
    /history       recently played tracks
    /help, /quit
"""

from __future__ import annotations

import argparse
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from difflib import SequenceMatcher
from pathlib import Path
from typing import Optional, Union

try:
    import msvcrt  # Windows only -- keyboard controls while a track plays
except ImportError:  # pragma: no cover
    msvcrt = None

try:
    import select  # POSIX (Linux, macOS, Android/Termux) key polling
except ImportError:  # pragma: no cover
    select = None


# --------------------------------------------------------------------------- #
#  Constants / config
# --------------------------------------------------------------------------- #

BASE_DIR = Path(__file__).resolve().parent
LEGACY_CONFIG_PATH = BASE_DIR / "config.json"  # old installs: read, then migrate


def _user_config_dir() -> Path:
    if os.name == "nt":
        root = os.environ.get("APPDATA") or (Path.home() / "AppData" / "Roaming")
    else:
        root = os.environ.get("XDG_CONFIG_HOME") or (Path.home() / ".config")
    return Path(root) / "music-cli"


CONFIG_PATH = _user_config_dir() / "config.json"
YT_CACHE = Path(tempfile.gettempdir()) / "music_cli_yt"

AUDIO_EXTS = {
    ".mp3", ".m4a", ".aac", ".flac", ".wav", ".ogg", ".oga",
    ".opus", ".wma", ".webm", ".mp4", ".aiff", ".aif",
}

DEFAULT_CONFIG = {
    "music_folder": str(Path.home() / "Music"),
    "volume": 80,
    "yt_results": 5,
}

HTTP_URL = re.compile(r"^https?://", re.I)
STREAM_HOST = re.compile(r"(youtu\.be|youtube\.com|soundcloud\.com|bandcamp\.com|vimeo\.com)", re.I)


class C:
    """ANSI colors."""
    R = "\033[0m"
    B = "\033[1m"
    D = "\033[2m"
    RED = "\033[31m"
    GRN = "\033[32m"
    YEL = "\033[33m"
    CYA = "\033[36m"
    MAG = "\033[35m"
    GRY = "\033[90m"


def setup_console() -> None:
    if os.name == "nt":
        os.system("")  # enables VT100/ANSI escapes in cmd.exe
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def load_config() -> dict:
    """Read settings from the user config folder, falling back to old installs."""
    cfg = dict(DEFAULT_CONFIG)
    for path in (CONFIG_PATH, LEGACY_CONFIG_PATH):
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if isinstance(data, dict):
            cfg.update({k: v for k, v in data.items() if k in DEFAULT_CONFIG})
            break
    return cfg


def save_config(cfg: dict) -> None:
    try:
        CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
        CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    except OSError:
        pass


# --------------------------------------------------------------------------- #
#  Helpers
# --------------------------------------------------------------------------- #

def truncate(text: object, limit: int) -> str:
    s = " ".join(str(text).split())
    if len(s) <= limit:
        return s
    return s[: max(1, limit - 1)].rstrip() + "…"


def fmt_time(seconds: Optional[float]) -> str:
    if seconds is None or seconds < 0:
        return "--:--"
    s = int(seconds)
    if s < 3600:
        return f"{s // 60}:{s % 60:02d}"
    return f"{s // 3600}:{(s % 3600) // 60:02d}:{s % 60:02d}"


_BRACKETS = re.compile(r"[\(\[\{].*?[\)\]\}]")
_JUNK = re.compile(
    r"\s*[\(\[](official|lyrics?|audio|video|music\s*video|mv|hq|hd|4k|8k|"
    r"remaster(ed)?|explicit|visuali[sz]er)[^\)\]]*[\)\]]",
    re.I,
)


def normalize(text: str) -> str:
    s = _BRACKETS.sub(" ", text.lower())
    s = re.sub(r"[_\-.]+", " ", s)
    s = re.sub(r"[^a-z0-9\s']", " ", s)
    return re.sub(r"\s+", " ", s).strip()


def pretty_name(path: Path) -> str:
    name = _JUNK.sub("", path.stem)
    name = re.sub(r"\s+", " ", name).strip(" -_")
    return name or path.stem


def with_spinner(message: str, func, *args, **kwargs):
    """Run func() while showing a spinner."""
    frames = "⠋⠙⠹⠸⠼⠴⠦⠧⠇⠏"
    done = threading.Event()

    if not sys.stdout.isatty():
        print(f"  {message}…")
        try:
            return func(*args, **kwargs)
        finally:
            pass

    def spin() -> None:
        i = 0
        while not done.is_set():
            sys.stdout.write(f"\r\033[2K{C.CYA}{frames[i % len(frames)]}{C.R} {C.GRY}{message}{C.R}")
            sys.stdout.flush()
            i += 1
            time.sleep(0.09)
        sys.stdout.write("\r\033[2K")
        sys.stdout.flush()

    t = threading.Thread(target=spin, daemon=True)
    t.start()
    try:
        return func(*args, **kwargs)
    finally:
        done.set()
        t.join(timeout=2)


# --------------------------------------------------------------------------- #
#  Local library
# --------------------------------------------------------------------------- #

class Library:
    def __init__(self, folder: Path):
        self.folder = folder
        self.files: list[Path] = []
        self.reload()

    def reload(self) -> int:
        files: list[Path] = []
        if self.folder.is_dir():
            try:
                for path in self.folder.rglob("*"):
                    if path.is_file() and path.suffix.lower() in AUDIO_EXTS:
                        files.append(path)
            except OSError:
                pass
        files.sort(key=lambda p: p.name.lower())
        self.files = files
        return len(files)

    def search(self, query: str, limit: int = 5) -> list[Path]:
        q = normalize(query)
        if not q or not self.files:
            return []
        tokens = q.split()
        scored: list[tuple[float, Path]] = []

        for path in self.files:
            name = normalize(path.stem)
            words = name.split()

            if q in name:
                score = 1.0 + (0.2 if name.startswith(q) else 0.0)
            else:
                hits = 0
                for token in tokens:
                    if any(w.startswith(token) or (len(token) >= 4 and token in w) for w in words):
                        hits += 1
                coverage = hits / len(tokens)
                ratio = SequenceMatcher(None, q, name).ratio()
                score = 0.7 * coverage + 0.3 * ratio

            if score >= 0.42:
                scored.append((score, path))

        scored.sort(key=lambda pair: (-pair[0], len(pair[1].stem)))
        return [path for _, path in scored[:limit]]


# --------------------------------------------------------------------------- #
#  Lyrics (local .lrc/.txt first, then LRCLIB -- free, no API key)
# --------------------------------------------------------------------------- #

LYRICS_API = "https://lrclib.net/api/search"
USER_AGENT = "music-cli/1.1 (terminal music player)"
LRC_TIME = re.compile(r"\[(\d{1,3}):(\d{1,2})(?:[.:](\d{1,3}))?\]")


@dataclass
class LyricsLine:
    time: Optional[float]
    text: str


@dataclass
class Lyrics:
    lines: list[LyricsLine]
    synced: bool = False
    source: str = ""

    def __bool__(self) -> bool:
        return bool(self.lines)


def parse_lrc(text: str) -> Lyrics:
    """Parse an LRC file into timestamped lines. Returns empty when untimed."""
    entries: list[LyricsLine] = []
    for raw in text.splitlines():
        stamps = LRC_TIME.findall(raw)
        if not stamps:
            continue
        body = LRC_TIME.sub("", raw).strip()
        for minutes, seconds, frac in stamps:
            millis = 0
            if frac:
                millis = int(frac) * (10 ** (3 - len(frac)))
            entries.append(
                LyricsLine(int(minutes) * 60 + int(seconds) + millis / 1000.0, body)
            )
    if not entries:
        return Lyrics([])

    entries.sort(key=lambda line: line.time or 0.0)
    unique: list[LyricsLine] = []
    for line in entries:
        if unique and unique[-1].time == line.time and unique[-1].text == line.text:
            continue
        unique.append(line)
    return Lyrics(unique, synced=True)


def plain_lyrics(text: str, source: str = "") -> Lyrics:
    rows = [re.sub(r"\s+", " ", line).strip() for line in text.splitlines()]
    while rows and not rows[0]:
        rows.pop(0)
    while rows and not rows[-1]:
        rows.pop()

    cleaned: list[str] = []
    for row in rows:
        if not row and cleaned and not cleaned[-1]:
            continue
        cleaned.append(row)
    return Lyrics([LyricsLine(None, row) for row in cleaned], synced=False, source=source)


def find_lyric_file(audio_path: Path) -> Optional[Path]:
    candidates = [
        audio_path.with_suffix(".lrc"),
        audio_path.with_suffix(".txt"),
        audio_path.parent / "lyrics" / f"{audio_path.stem}.lrc",
        audio_path.parent / "lyrics" / f"{audio_path.stem}.txt",
    ]
    for path in candidates:
        if path.is_file():
            return path
    return None


def load_local_lyrics(audio_path: Path) -> Optional[Lyrics]:
    path = find_lyric_file(audio_path)
    if path is None:
        return None
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None

    if path.suffix.lower() == ".lrc":
        lyrics = parse_lrc(text)
        if lyrics.lines:
            lyrics.source = path.name
            return lyrics
        return plain_lyrics(text, path.name) or None
    return plain_lyrics(text, path.name) or None


def _get_json(url: str, timeout: float = 8.0):
    request = urllib.request.Request(
        url, headers={"User-Agent": USER_AGENT, "Accept": "application/json"}
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        return json.loads(response.read().decode("utf-8", "replace"))


def _lyrics_score(record: dict, artist: str, title: str) -> float:
    track = normalize(str(record.get("trackName") or ""))
    singer = normalize(str(record.get("artistName") or ""))
    want_title = normalize(title)
    want_artist = normalize(artist)

    score = SequenceMatcher(None, want_title, track).ratio() * 2.0
    if want_title and want_title == track:
        score += 1.0
    if want_artist:
        score += SequenceMatcher(None, want_artist, singer).ratio()
        if want_artist == singer:
            score += 0.8
    elif singer and singer in want_title:
        score += 0.5
    if str(record.get("syncedLyrics") or "").strip():
        score += 0.6
    elif str(record.get("plainLyrics") or "").strip():
        score += 0.2
    return score


def _pick_record(records: list[dict], artist: str, title: str) -> Optional[dict]:
    """Choose the most likely match: title/artist similarity, then popularity."""
    tally: dict[str, int] = {}
    for item in records:
        has_lyrics = (
            str(item.get("syncedLyrics") or "").strip()
            or str(item.get("plainLyrics") or "").strip()
        )
        singer = normalize(str(item.get("artistName") or ""))
        if singer and has_lyrics:
            tally[singer] = tally.get(singer, 0) + 1

    best: Optional[dict] = None
    best_score = float("-inf")
    for pos, item in enumerate(records):
        singer = normalize(str(item.get("artistName") or ""))
        score = _lyrics_score(item, artist, title)
        score += max(0.0, 0.4 - 0.04 * pos)  # keep the API's relevance order
        score += min(0.9, 0.3 * (tally.get(singer, 1) - 1))  # repeated artist wins
        if score > best_score:
            best, best_score = item, score
    return best


def fetch_lyrics_online(artist: str, title: str) -> Optional[Lyrics]:
    """Look lyrics up on LRCLIB and return the best matching result."""
    title = title.strip()
    if not title:
        return None

    queries = [f"{artist} {title}".strip()] if artist else []
    queries.append(title)

    for query in dict.fromkeys(queries):
        url = f"{LYRICS_API}?{urllib.parse.urlencode({'q': query})}"
        try:
            data = _get_json(url)
        except Exception:
            continue
        if not isinstance(data, list):
            continue
        records = [item for item in data if isinstance(item, dict)]
        if not records:
            continue

        best = _pick_record(records, artist, title)
        if best is None:
            continue

        want_title = normalize(title)
        track = normalize(str(best.get("trackName") or ""))
        if want_title and track:
            ratio = SequenceMatcher(None, want_title, track).ratio()
            if (
                ratio < 0.5
                and want_title not in track
                and not (len(track) >= 3 and track in want_title)
            ):
                continue
        if best.get("instrumental"):
            continue

        synced_text = str(best.get("syncedLyrics") or "").strip()
        if synced_text:
            lyrics = parse_lrc(synced_text)
            if lyrics.lines:
                lyrics.source = "lrclib"
                return lyrics
        plain_text = str(best.get("plainLyrics") or "")
        if plain_text.strip():
            lyrics = plain_lyrics(plain_text, "lrclib")
            if lyrics.lines:
                return lyrics
    return None


def split_title(label: str) -> tuple[str, str]:
    """Guess (artist, title) from a filename or a YouTube title."""
    text = re.sub(
        r"\.(mp3|m4a|aac|flac|wav|ogg|oga|opus|wma|webm|mp4|aiff|aif)$", "", label, flags=re.I
    )
    text = _JUNK.sub(" ", text).replace("_", " ")
    text = re.sub(r"\s+", " ", text).strip(" -–—|:")
    for sep in (" — ", " – ", " - ", " | ", ": "):
        if sep in text:
            artist, title = text.split(sep, 1)
            artist, title = artist.strip(" -–—|:"), title.strip(" -–—|:")
            if artist and title:
                return artist, title
    return "", text


def fetch_lyrics_for(label: str) -> Optional[Lyrics]:
    """Fetch lyrics from a free-form title (filename or video title)."""
    artist, title = split_title(label)
    lyrics = fetch_lyrics_online(artist, title)
    if lyrics is None and artist:
        # The label may be "Title - Artist"; retry with every word.
        lyrics = fetch_lyrics_online("", f"{title} {artist}".strip())
    return lyrics


class LyricsJob:
    """Fetch lyrics in the background so playback can start immediately."""

    def __init__(self, label: str, audio_path: Optional[Path] = None):
        self.label = label
        self.audio_path = audio_path
        self._lock = threading.Lock()
        self._lyrics: Optional[Lyrics] = None
        self._done = threading.Event()
        threading.Thread(target=self._run, name="lyrics", daemon=True).start()

    def _run(self) -> None:
        result: Optional[Lyrics] = None
        try:
            if self.audio_path is not None:
                result = load_local_lyrics(self.audio_path)
            if result is None:
                result = fetch_lyrics_for(self.label)
        except Exception:
            result = None
        with self._lock:
            self._lyrics = result
        self._done.set()

    @property
    def done(self) -> bool:
        return self._done.is_set()

    @property
    def lyrics(self) -> Optional[Lyrics]:
        with self._lock:
            return self._lyrics

    def wait(self, timeout: float = 6.0) -> Optional[Lyrics]:
        self._done.wait(timeout)
        return self.lyrics


# --------------------------------------------------------------------------- #
#  YouTube (yt-dlp)
# --------------------------------------------------------------------------- #

def yt_dlp_available() -> bool:
    try:
        import yt_dlp  # noqa: F401
        return True
    except Exception:
        return False


def _ydl_opts(**overrides) -> dict:
    opts = {
        "quiet": True,
        "no_warnings": True,
        "noprogress": True,
        "noplaylist": True,
        "socket_timeout": 20,
        "retries": 2,
        "extractor_retries": 1,
    }
    opts.update(overrides)
    return opts


def yt_search(query: str, limit: int = 5) -> list[dict]:
    import yt_dlp

    with yt_dlp.YoutubeDL(_ydl_opts(extract_flat="in_playlist", skip_download=True)) as ydl:
        data = ydl.extract_info(f"ytsearch{max(1, limit)}:{query}", download=False)

    entries = [e for e in ((data or {}).get("entries") or []) if e]
    out = []
    for entry in entries:
        vid = entry.get("id") or ""
        out.append(
            {
                "title": entry.get("title") or "(untitled)",
                "duration": entry.get("duration"),
                "uploader": entry.get("uploader") or entry.get("channel"),
                "url": entry.get("webpage_url") or (f"https://www.youtube.com/watch?v={vid}" if vid else ""),
            }
        )
    return [e for e in out if e["url"]]


def resolve_stream(url: str) -> dict:
    """Get the direct audio stream URL for a video."""
    import yt_dlp

    with yt_dlp.YoutubeDL(_ydl_opts(format="bestaudio/best", skip_download=True)) as ydl:
        info = ydl.extract_info(url, download=False)

    if not info:
        raise RuntimeError("No info returned by YouTube.")
    if not info.get("url"):
        raise RuntimeError("No playable audio stream found.")
    return info


def download_audio(url: str) -> Path:
    """Fallback: download the audio when streaming fails."""
    import yt_dlp

    YT_CACHE.mkdir(parents=True, exist_ok=True)
    opts = _ydl_opts(
        format="bestaudio/best",
        outtmpl=str(YT_CACHE / "%(id)s.%(ext)s"),
        quiet=True,
    )
    with yt_dlp.YoutubeDL(opts) as ydl:
        data = ydl.extract_info(url, download=True)
        requested = (data or {}).get("requested_downloads") or []
        if requested and requested[0].get("filepath"):
            return Path(requested[0]["filepath"])
        return Path(ydl.prepare_filename(data))


# --------------------------------------------------------------------------- #
#  Player backends (VLC -> ffplay -> mpv)
# --------------------------------------------------------------------------- #

class BackendError(RuntimeError):
    pass


CREATE_NO_WINDOW = 0x08000000 if os.name == "nt" else 0


def find_exe(name: str) -> Optional[str]:
    """Find an .exe on PATH, or inside the winget package folders (fresh install)."""
    found = shutil.which(name)
    if found:
        return found
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return None
    for root in (Path(local) / "Microsoft" / "WinGet" / "Links",
                 Path(local) / "Microsoft" / "WinGet" / "Packages"):
        if not root.is_dir():
            continue
        direct = root / f"{name}.exe"
        if direct.is_file():
            return str(direct)
        try:
            for candidate in root.rglob(f"{name}.exe"):
                return str(candidate)
        except OSError:
            pass
    return None


_DURATION_CACHE: dict[str, Optional[float]] = {}


def probe_duration(path: Path) -> Optional[float]:
    """Get an audio file's duration (seconds) using ffprobe."""
    key = str(path)
    if key in _DURATION_CACHE:
        return _DURATION_CACHE[key]
    duration: Optional[float] = None
    ffprobe = find_exe("ffprobe")
    if ffprobe:
        try:
            out = subprocess.run(
                [ffprobe, "-v", "error", "-show_entries", "format=duration",
                 "-of", "default=nw=1:nk=1", str(path)],
                capture_output=True, text=True, timeout=15,
                creationflags=CREATE_NO_WINDOW,
            )
            duration = float(out.stdout.strip())
        except (ValueError, OSError, subprocess.SubprocessError):
            duration = None
    _DURATION_CACHE[key] = duration
    return duration


class Player:
    def __init__(self, volume: int = 80):
        self.volume = max(0, min(100, int(volume)))
        self.backend: Optional[str] = None
        self._vlc = None
        self._vlc_mod = None
        self._mp = None
        self._proc: Optional[subprocess.Popen] = None
        self._ffplay: Optional[str] = None
        self._mpv: Optional[str] = None
        self._t0 = 0.0
        self._duration: Optional[float] = None
        self._init_backend()

    # -- setup ------------------------------------------------------------ #

    def _init_backend(self) -> None:
        # Use a portable VLC dropped into music-cli\vlc, if present.
        portable = BASE_DIR / "vlc"
        if (portable / "libvlc.dll").exists():
            os.environ.setdefault("PYTHON_VLC_LIB_PATH", str(portable / "libvlc.dll"))
            os.environ.setdefault("PYTHON_VLC_MODULE_PATH", str(portable / "plugins"))

        try:
            import vlc

            instance = vlc.Instance("--no-video", "--quiet")
            if instance is not None:
                self._vlc_mod = vlc
                self._vlc = instance
                self._mp = instance.media_player_new()
                self._mp.audio_set_volume(self.volume)
                self.backend = "vlc"
                return
        except Exception:
            pass

        self._ffplay = find_exe("ffplay")
        if self._ffplay:
            self.backend = "ffplay"
            return
        self._mpv = find_exe("mpv")
        if self._mpv:
            self.backend = "mpv"
            return

        raise BackendError(
            "No audio player found.\n"
            "  Install one of these, then run again:\n"
            "    winget install Gyan.FFmpeg      (includes ffplay)\n"
            "    winget install VideoLAN.VLC     (adds pause/seek)\n"
            "    winget install mpv.net"
        )

    # -- playback --------------------------------------------------------- #

    def play(self, target: str, headers: Optional[dict] = None, duration: Optional[float] = None) -> None:
        self.stop()
        headers = headers or {}
        self._t0 = time.time()
        self._duration = duration

        if self.backend == "vlc":
            media = self._vlc.media_new(str(target))
            ua = headers.get("User-Agent")
            ref = headers.get("Referer")
            if ua:
                media.add_option(f":http-user-agent={ua}")
            if ref:
                media.add_option(f":http-referrer={ref}")
            media.add_option(":network-caching=1500")
            self._mp.set_media(media)
            self._mp.audio_set_volume(self.volume)
            self._mp.play()
            return

        if self.backend == "ffplay":
            cmd = [
                self._ffplay or "ffplay", "-hide_banner", "-loglevel", "error",
                "-nodisp", "-autoexit", "-volume", str(self.volume),
            ]
            if headers.get("User-Agent"):
                cmd += ["-user_agent", headers["User-Agent"]]
            cmd.append(str(target))
            self._proc = subprocess.Popen(
                cmd, stdin=subprocess.DEVNULL,
                stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                creationflags=CREATE_NO_WINDOW,
            )
            return

        cmd = [self._mpv or "mpv", "--no-video", "--really-quiet", f"--volume={self.volume}"]
        if headers.get("User-Agent"):
            cmd.append(f"--user-agent={headers['User-Agent']}")
        cmd.append(str(target))
        self._proc = subprocess.Popen(
            cmd, stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
            creationflags=CREATE_NO_WINDOW,
        )

    def wait_started(self, timeout: float = 10.0) -> bool:
        end = time.time() + timeout
        while time.time() < end:
            if self.backend == "vlc":
                state = self._mp.get_state()
                if state == self._vlc_mod.State.Playing:
                    return True
                if state in (
                    self._vlc_mod.State.Error,
                    self._vlc_mod.State.Stopped,
                    self._vlc_mod.State.Ended,
                ):
                    return False
            else:
                time.sleep(0.4)
                return self._proc is not None and self._proc.poll() is None
            time.sleep(0.1)
        return False

    @property
    def active(self) -> bool:
        if self.backend == "vlc":
            return self._mp.get_state() in (
                self._vlc_mod.State.Playing,
                self._vlc_mod.State.Paused,
                self._vlc_mod.State.Buffering,
                self._vlc_mod.State.Opening,
            )
        return self._proc is not None and self._proc.poll() is None

    @property
    def paused(self) -> bool:
        if self.backend == "vlc":
            return self._mp.get_state() == self._vlc_mod.State.Paused
        return False

    def toggle_pause(self) -> bool:
        if self.backend != "vlc":
            return False
        self._mp.pause()
        return True

    def seek(self, delta_seconds: float) -> bool:
        if self.backend != "vlc":
            return False
        current = self._mp.get_time()
        if current is None or current < 0:
            return False
        self._mp.set_time(max(0, current + int(delta_seconds * 1000)))
        return True

    def set_volume(self, value: int) -> None:
        self.volume = max(0, min(100, int(value)))
        if self.backend == "vlc":
            self._mp.audio_set_volume(self.volume)

    def position(self) -> tuple[Optional[float], Optional[float]]:
        """(current, total) in seconds, or (None, None) when unknown."""
        if self.backend == "vlc":
            cur = self._mp.get_time()
            total = self._mp.get_length()
            return (
                cur / 1000 if cur and cur > 0 else None,
                total / 1000 if total and total > 0 else None,
            )
        if self._proc is not None and self._proc.poll() is None:
            elapsed = time.time() - self._t0
            if self._duration:
                elapsed = min(elapsed, self._duration)
            return elapsed, self._duration
        return None, self._duration

    def elapsed(self) -> Optional[float]:
        return self.position()[0]

    def stop(self) -> None:
        if self.backend == "vlc":
            try:
                self._mp.stop()
            except Exception:
                pass
            return
        if self._proc is not None and self._proc.poll() is None:
            self._proc.terminate()
            try:
                self._proc.wait(timeout=2)
            except subprocess.TimeoutExpired:
                self._proc.kill()
        self._proc = None

    def close(self) -> None:
        self.stop()
        try:
            if self._mp is not None:
                self._mp.release()
            if self._vlc is not None:
                self._vlc.release()
        except Exception:
            pass


# --------------------------------------------------------------------------- #
#  UI
# --------------------------------------------------------------------------- #

@dataclass
class Result:
    text: str
    meta: str = ""
    kind: str = "local"       # "local" | "online" | "yt-search"
    path: Optional[Path] = None
    url: str = ""


@dataclass
class Ctx:
    cfg: dict
    library: Library
    player: Player
    allow_yt: bool = True
    history: list[str] = field(default_factory=list)
    auto_first: bool = False
    last_label: str = ""


def progress_line(player: Player, label: str) -> str:
    cols = shutil.get_terminal_size((100, 25)).columns
    pos, total = player.position()
    icon = "⏸" if player.paused else "▶"
    now = fmt_time(pos)
    vol = f"vol {player.volume}%"
    suffix = f"{C.GRY}{vol}{C.R} ♪ "
    suffix_width = len(vol) + 3  # "vol 80% ♪ "

    if total:
        timing = f"{now} / {fmt_time(total)}"
        # icon, bar, timing, volume and a label of at least 10 chars
        base = len(icon) + len(timing) + len(vol) + 17
        bar_width = max(6, min(40, cols - base))
        frac = max(0.0, min(1.0, (pos or 0) / total))
        filled = int(round(frac * bar_width))
        bar = "█" * filled + "░" * (bar_width - filled)
        head = f"{icon} {bar} {timing}"
    else:
        head = f"{icon} {now}"

    room = cols - len(head) - suffix_width - 1
    if room >= 6:
        return f"{head} {suffix}{truncate(label, room)}"
    return f"{head} {suffix.rstrip()}"


class Screen:
    """A block of lines redrawn in place (no flicker, no terminal scroll)."""

    def __init__(self, enabled: Optional[bool] = None):
        if enabled is None:
            enabled = sys.stdout.isatty()
        self.enabled = bool(enabled)
        self._lines = 0

    def _fit(self, lines: list[str]) -> list[str]:
        limit = max(1, shutil.get_terminal_size((100, 25)).lines - 2)
        return lines[:limit]

    def draw(self, lines: list[str]) -> None:
        if not self.enabled:
            return
        lines = self._fit(lines)
        if not lines:
            self.clear()
            return

        if self._lines == 0:
            # Reserve the block first so the terminal scrolls now, not mid-draw.
            reserve = len(lines) - 1
            if reserve > 0:
                sys.stdout.write("\n" * reserve + f"\033[{reserve}A")
        else:
            up = self._lines - 1
            if up:
                sys.stdout.write(f"\033[{up}A")

        for index, line in enumerate(lines):
            sys.stdout.write("\r\033[2K" + line)
            if index + 1 < len(lines):
                sys.stdout.write("\n")

        leftover = self._lines - len(lines)
        for _ in range(max(0, leftover)):
            sys.stdout.write("\n\033[2K")
        if leftover > 0:
            sys.stdout.write(f"\033[{leftover}A")

        sys.stdout.flush()
        self._lines = len(lines)

    def clear(self) -> None:
        if not self.enabled or not self._lines:
            self._lines = 0
            return
        up = self._lines - 1
        if up:
            sys.stdout.write(f"\033[{up}A")
        sys.stdout.write("\r\033[2K")
        for _ in range(up):
            sys.stdout.write("\n\033[2K")
        if up:
            sys.stdout.write(f"\033[{up}A")
        sys.stdout.write("\r")
        sys.stdout.flush()
        self._lines = 0


def lyrics_window(
    lyrics: Lyrics, pos: Optional[float], total: Optional[float], rows: int, cols: int
) -> list[str]:
    """Return the visible lyric lines, highlighting the current one."""
    lines = lyrics.lines
    if not lines:
        return []

    rows = max(1, min(rows, len(lines)))
    current = -1

    if lyrics.synced:
        now = pos or 0.0
        for index, line in enumerate(lines):
            if line.time is not None and line.time <= now + 0.12:
                current = index
    elif total and pos is not None:
        index = min(len(lines) - 1, int(len(lines) * min(1.0, max(0.0, pos / total))))
        # Blank lines are stanza separators -- don't highlight them.
        while index < len(lines) - 1 and not lines[index].text:
            index += 1
        while index > 0 and not lines[index].text:
            index -= 1
        current = index

    start = 0 if current < 0 else max(0, min(current - rows // 2, len(lines) - rows))
    width = max(8, cols - 6)

    out: list[str] = []
    for index in range(start, min(len(lines), start + rows)):
        text = truncate(lines[index].text, width) or " "
        if index == current:
            out.append(f"  {C.CYA}{C.B}{text}{C.R}")
        else:
            out.append(f"  {C.GRY}{text}{C.R}")
    return out


def build_view(
    player: Player, label: str, job: Optional[LyricsJob], show_lyrics: bool
) -> list[str]:
    size = shutil.get_terminal_size((100, 25))
    rows = [progress_line(player, label)]

    if show_lyrics and job is not None:
        lyrics = job.lyrics
        if lyrics is None:
            rows.append(f"{C.GRY}  {'no lyrics found for this track' if job.done else 'loading lyrics…'}{C.R}")
        else:
            kind = "synced" if lyrics.synced else "plain"
            meta = f"{C.GRY}  lyrics · {kind}"
            if lyrics.source:
                meta += f" · {lyrics.source}"
            rows.append(meta + C.R)
            pos, total = player.position()
            height = max(3, min(9, size.lines - 5))
            rows.extend(lyrics_window(lyrics, pos, total, height, size.columns))

    if job is not None:
        hint = f"l {'hide' if show_lyrics else 'show'} lyrics · "
    else:
        hint = ""
    if player.backend == "vlc":
        hint += "SPACE pause/resume · ←/→ seek ±10s · +/− vol · q stop"
    else:
        hint += "q stop"
    rows.append(f"{C.GRY}  {truncate(hint, size.columns - 4)}{C.R}")
    return rows


class KeyReader:
    """Single-key input: msvcrt on Windows, cbreak terminal elsewhere."""

    def __init__(self) -> None:
        self.mode = "none"
        self._fd: Optional[int] = None
        self._saved = None
        if msvcrt is not None:
            self.mode = "windows"
        elif sys.stdin.isatty():
            try:
                import termios
                import tty

                self._fd = sys.stdin.fileno()
                self._saved = termios.tcgetattr(self._fd)
                tty.setcbreak(self._fd)  # ISIG stays on, so Ctrl+C still works
                self.mode = "posix"
            except Exception:
                pass

    def pending(self) -> bool:
        if self.mode == "windows":
            return bool(msvcrt.kbhit())
        if self.mode == "posix" and select is not None:
            try:
                return bool(select.select([sys.stdin], [], [], 0)[0])
            except Exception:
                pass
        return False

    def read(self) -> str:
        """Return a key name: a character, 'left', 'right', 'esc' or ''."""
        if self.mode == "windows":
            key = msvcrt.getwch()
            if key in ("\x00", "\xe0"):
                arrow = msvcrt.getwch()
                return {"K": "left", "M": "right"}.get(arrow, "")
            return "esc" if key == "\x1b" else key
        if self.mode == "posix":
            try:
                key = sys.stdin.read(1)
                if key == "\x1b":
                    if self.pending():
                        return {"[D": "left", "[C": "right"}.get(
                            sys.stdin.read(2), "esc"
                        )
                    return "esc"
                return key
            except Exception:
                return ""
        return ""

    def close(self) -> None:
        if self.mode == "posix" and self._saved is not None:
            try:
                import termios

                termios.tcsetattr(self._fd, termios.TCSADRAIN, self._saved)
            except Exception:
                pass
        self.mode = "none"


def playback_session(player: Player, label: str, job: Optional[LyricsJob] = None) -> None:
    screen = Screen()
    show_lyrics = job is not None
    keys = KeyReader()

    if not screen.enabled:
        print(f"{C.GRY}  ♪ {label}{C.R}")

    last = 0.0
    try:
        while player.active:
            if keys.pending():
                key = keys.read()
                if key in ("q", "Q", "esc"):
                    break
                if key == "left":
                    player.seek(-10)
                elif key == "right":
                    player.seek(10)
                elif key == " ":
                    player.toggle_pause()
                elif key in ("+", "="):
                    player.set_volume(player.volume + 5)
                elif key in ("-", "_"):
                    player.set_volume(player.volume - 5)
                elif key in ("l", "L") and job is not None:
                    show_lyrics = not show_lyrics
                screen.draw(build_view(player, label, job, show_lyrics))
                last = time.time()
            if time.time() - last > 0.25:
                screen.draw(build_view(player, label, job, show_lyrics))
                last = time.time()
            time.sleep(0.03)
    except KeyboardInterrupt:
        pass
    finally:
        keys.close()
        player.stop()
        if screen.enabled:
            screen.clear()
        elif job is not None:
            # No live screen (piped output): print the lyrics once at the end.
            lyrics = job.wait(6.0)
            if lyrics is not None:
                kind = "synced" if lyrics.synced else "plain"
                print(f"{C.GRY}  Lyrics · {kind}{C.R}")
                for line in lyrics.lines[:80]:
                    if line.text:
                        print(f"  {line.text}")
        print(f"{C.GRY}⏹  stopped{C.R}\n")


def print_results(rows: list[Result]) -> None:
    width = min(shutil.get_terminal_size((100, 25)).columns, 100)
    for i, row in enumerate(rows, 1):
        tag = f"{C.GRY}[yt]{C.R}" if row.kind != "local" else f"{C.GRY}[local]{C.R}"
        text = truncate(row.text, max(20, width - 34))
        meta = f"  {C.GRY}{row.meta}{C.R}" if row.meta else ""
        print(f"  {C.YEL}{i:>2}{C.R}  {text}{meta}  {tag}")


def ask_choice(count: int, new_query_allowed: bool = True, auto: bool = False) -> Union[int, str, None]:
    """Return index (0-based), a new query string, or None (cancel)."""
    if auto:
        return 0
    try:
        answer = input(f"{C.GRY}  # [1-{count}] · Enter cancel" +
                       (" · or type another title: " if new_query_allowed else ": ") + f"{C.R}").strip()
    except (EOFError, KeyboardInterrupt):
        print()
        return None
    if not answer:
        return None
    if answer.isdigit():
        idx = int(answer)
        if 1 <= idx <= count:
            return idx - 1
    return answer if new_query_allowed else None


def yt_error(exc: Exception) -> None:
    msg = " ".join(str(exc).split())
    print(f"{C.RED}✗ YouTube error:{C.R} {truncate(msg, 220)}")
    low = msg.lower()
    if "sign in" in low or "bot" in low or "cookies" in low:
        print(f"{C.GRY}  Hint: YouTube is blocking this network right now. Try: pip install -U yt-dlp{C.R}")
    elif "ffmpeg" in low:
        print(f"{C.GRY}  Hint: install ffmpeg: winget install Gyan.FFmpeg{C.R}")
    elif any(w in low for w in ("timed out", "getaddrinfo", "connection", "network", "resolve")):
        print(f"{C.GRY}  Hint: check your internet connection.{C.R}")
    elif "unsupported url" in low or "is not a valid url" in low:
        print(f"{C.GRY}  Hint: only YouTube/SoundCloud links are supported.{C.R}")


# --------------------------------------------------------------------------- #
#  Play actions
# --------------------------------------------------------------------------- #

def play_local(path: Path, ctx: Ctx) -> None:
    label = pretty_name(path)
    try:
        duration = None if ctx.player.backend == "vlc" else probe_duration(path)
        ctx.player.play(str(path), duration=duration)
        if not ctx.player.wait_started(10):
            raise RuntimeError("playback did not start")
    except Exception as exc:
        ctx.player.stop()
        print(f"{C.RED}✗ Cannot play this file:{C.R} {path}")
        print(f"{C.GRY}  {truncate(exc, 160)}{C.R}")
        return
    ctx.history.insert(0, f"{label} {C.GRY}(local){C.R}")
    ctx.last_label = label
    playback_session(ctx.player, label, LyricsJob(label, audio_path=path))


def play_stream(url: str, ctx: Ctx, title: str = "", duration: Optional[float] = None) -> None:
    if not ctx.allow_yt:
        print(f"{C.YEL}! YouTube fallback is off (--no-yt).{C.R}")
        return
    if not yt_dlp_available():
        print(f"{C.RED}✗ yt-dlp is required:{C.R} pip install yt-dlp")
        return

    try:
        info = with_spinner("Fetching audio stream…", resolve_stream, url)
    except Exception as exc:
        yt_error(exc)
        return

    label = title or info.get("title") or "audio"
    headers = info.get("http_headers") or {}
    duration = info.get("duration")
    job = LyricsJob(label) if label not in ("", "audio") else None
    started = False

    try:
        ctx.player.play(info["url"], headers, duration=duration)
        started = ctx.player.wait_started(12)
    except Exception:
        started = False

    if not started:
        # Fallback: download to temp, then play it locally.
        try:
            path = with_spinner("Direct stream failed — downloading…", download_audio, url)
            ctx.player.play(str(path), duration=duration or probe_duration(path))
            started = ctx.player.wait_started(15)
        except Exception as exc:
            yt_error(exc)
            return

    if not started:
        print(f"{C.RED}✗ The audio did not start playing.{C.R}")
        return

    ctx.history.insert(0, f"{label} {C.GRY}(online){C.R}")
    ctx.last_label = label
    playback_session(ctx.player, label, job)


def youtube_search(query: str, ctx: Ctx) -> None:
    if not ctx.allow_yt:
        print(f"{C.YEL}! YouTube fallback is off (--no-yt).{C.R}")
        return
    if not yt_dlp_available():
        print(f"{C.RED}✗ yt-dlp is required:{C.R} pip install yt-dlp")
        return

    try:
        entries = with_spinner(
            f"Searching YouTube: {query}", yt_search, query, int(ctx.cfg.get("yt_results", 5))
        )
    except Exception as exc:
        yt_error(exc)
        return

    if not entries:
        print(f"{C.YEL}No YouTube results for “{query}”.{C.R}")
        return

    rows = [
        Result(
            text=e["title"],
            meta=" · ".join(
                part for part in (fmt_time(e.get("duration")), (e.get("uploader") or "")[:28]) if part
            ),
            kind="online",
            url=e["url"],
        )
        for e in entries
    ]

    print(f"\n{C.CYA}YouTube results{C.R} {C.GRY}for “{truncate(query, 50)}”{C.R}")
    print_results(rows)
    pick = ask_choice(len(rows), auto=ctx.auto_first)
    if pick is None:
        return
    if isinstance(pick, str):
        return handle_query(pick, ctx)

    row = rows[pick]
    play_stream(row.url, ctx, title=row.text)


def handle_query(query: str, ctx: Ctx) -> None:
    query = query.strip()
    if not query:
        return

    # 1) Direct link
    if HTTP_URL.match(query) and STREAM_HOST.search(query):
        return play_stream(query, ctx)

    # 2) Direct file path
    candidate = Path(query.strip("\"'"))
    if candidate.is_file():
        return play_local(candidate, ctx)

    # 3) Local library first
    hits = ctx.library.search(query, limit=5)
    rows = [
        Result(text=pretty_name(p), meta=f"{p.suffix.lstrip('.').upper()}", kind="local", path=p)
        for p in hits
    ]
    online_row = Result(text=f'Search YouTube for "{truncate(query, 50)}"', kind="yt-search")
    show_online = ctx.allow_yt and yt_dlp_available()
    if show_online:
        rows.append(online_row)

    if hits:
        print(f"\n{C.CYA}Local matches{C.R} {C.GRY}for “{truncate(query, 50)}”{C.R}")
        print_results(rows)
        pick = ask_choice(len(rows), auto=ctx.auto_first)
        if pick is None:
            return
        if isinstance(pick, str):
            return handle_query(pick, ctx)
        row = rows[pick]
        if row.kind == "local" and row.path:
            return play_local(row.path, ctx)
        return youtube_search(query, ctx)

    # 4) Nothing local -> go straight to YouTube
    if not show_online:
        print(
            f"{C.YEL}Nothing found in your local folder.{C.R} "
            f"{C.GRY}(YouTube fallback is off){C.R}"
        )
        return
    print(f"{C.GRY}  Not in your local folder — searching YouTube…{C.R}")
    youtube_search(query, ctx)


def lyrics_command(title: str, ctx: Ctx) -> None:
    cols = min(shutil.get_terminal_size((100, 25)).columns, 100)
    track = split_title(title)[1] or title

    lyrics: Optional[Lyrics] = None
    hits = ctx.library.search(track, limit=1)
    if hits:
        lyrics = load_local_lyrics(hits[0])

    if lyrics is None:
        try:
            lyrics = with_spinner(
                f"Fetching lyrics: {truncate(track, 40)}",
                fetch_lyrics_for, title,
            )
        except Exception as exc:
            print(f"{C.RED}✗ Could not fetch lyrics:{C.R} {truncate(exc, 160)}")
            return

    if not lyrics:
        print(f"{C.YEL}No lyrics found for “{truncate(title, 60)}”.{C.R}")
        return

    kind = "synced" if lyrics.synced else "plain"
    source = f" · {lyrics.source}" if lyrics.source else ""
    print(f"\n{C.CYA}{C.B}{truncate(title, max(20, cols - 22))}{C.R}"
          f" {C.GRY}· {kind} lyrics{source}{C.R}")
    print(f"{C.GRY}{'─' * min(60, cols)}{C.R}")

    shown = lyrics.lines[:220]
    for line in shown:
        if not line.text:
            print()
        elif lyrics.synced and line.time is not None:
            print(f"  {C.GRY}{fmt_time(line.time):>6}{C.R}  "
                  f"{truncate(line.text, cols - 12)}")
        else:
            print(f"  {truncate(line.text, cols - 4)}")

    if len(lyrics.lines) > len(shown):
        print(f"{C.GRY}  … {len(lyrics.lines) - len(shown)} more lines{C.R}")
    print()


def handle_command(line: str, ctx: Ctx) -> bool:
    """Return False to quit."""
    parts = line.split(maxsplit=1)
    cmd = parts[0].lower()
    arg = parts[1].strip() if len(parts) > 1 else ""

    if cmd in ("/q", "/quit", "/exit"):
        return False

    if cmd in ("/help", "/h", "/?"):
        print(f"""
{C.B}Commands{C.R}
  {C.YEL}/folder PATH{C.R}  change the music folder (saved to config.json)
  {C.YEL}/scan{C.R}         rescan the folder
  {C.YEL}/yt QUERY{C.R}     search YouTube directly
  {C.YEL}/lyrics [TITLE]{C.R} show lyrics (defaults to the last track played)
  {C.YEL}/vol 70{C.R}       volume 0-100 (or /vol +10, /vol -10)
  {C.YEL}/history{C.R}      recently played tracks
  {C.YEL}/quit{C.R}         exit

{C.B}While playing{C.R}
  SPACE = pause/resume · Left/Right = seek ±10s · +/− = volume
  l = show/hide lyrics · q = stop
""")
        return True

    if cmd == "/folder":
        if not arg:
            print(f"  Folder: {ctx.library.folder}  {C.GRY}({len(ctx.library.files)} tracks){C.R}")
            return True
        new_folder = Path(arg.strip("\"'")).expanduser()
        if not new_folder.is_dir():
            print(f"{C.RED}✗ Folder not found:{C.R} {new_folder}")
            return True
        ctx.library.folder = new_folder
        count = ctx.library.reload()
        ctx.cfg["music_folder"] = str(new_folder)
        save_config(ctx.cfg)
        print(f"{C.GRN}✓{C.R} Folder: {new_folder}  {C.GRY}({count} tracks){C.R}")
        return True

    if cmd == "/scan":
        count = ctx.library.reload()
        print(f"{C.GRN}✓{C.R} Scanned: {count} tracks in {ctx.library.folder}")
        return True

    if cmd == "/yt":
        if not arg:
            print(f"{C.YEL}Usage:{C.R} /yt <song title>")
            return True
        youtube_search(arg, ctx)
        return True

    if cmd == "/vol":
        if not arg:
            print(f"  Volume: {ctx.player.volume}%")
            return True
        try:
            if arg[0] in "+-":
                value = ctx.player.volume + int(arg)
            else:
                value = int(arg)
        except ValueError:
            print(f"{C.YEL}Usage:{C.R} /vol 70  |  /vol +10  |  /vol -10")
            return True
        ctx.player.set_volume(value)
        ctx.cfg["volume"] = ctx.player.volume
        save_config(ctx.cfg)
        print(f"  Volume: {ctx.player.volume}%")
        return True

    if cmd == "/history":
        if not ctx.history:
            print(f"{C.GRY}  Nothing played yet.{C.R}")
        else:
            print(f"{C.B}Recently played{C.R}")
            for item in ctx.history[:10]:
                print(f"  · {item}")
        return True

    if cmd == "/lyrics":
        title = arg or ctx.last_label
        if not title:
            print(f"{C.YEL}Usage:{C.R} /lyrics <song title>   "
                  f"{C.GRY}(or play something first){C.R}")
            return True
        lyrics_command(title, ctx)
        return True

    print(f"{C.YEL}Unknown command “{cmd}”.{C.R} Type {C.B}/help{C.R}")
    return True


# --------------------------------------------------------------------------- #
#  Main
# --------------------------------------------------------------------------- #

def banner(ctx: Ctx) -> None:
    cols = min(shutil.get_terminal_size((100, 25)).columns, 72)
    line = f"{C.GRY}{'─' * max(30, cols - 8)}{C.R}"
    count = len(ctx.library.files)
    print()
    print(f"{C.CYA}{C.B}♪  MUSIC CLI{C.R}  {C.GRY}— type a title, press Enter{C.R}")
    print(line)
    print(f"  Folder  : {ctx.library.folder}  {C.GRY}({count} track{'s' if count != 1 else ''}){C.R}")
    print(f"  Player  : {ctx.player.backend}   Volume: {ctx.player.volume}%")
    if ctx.player.backend != "vlc":
        print(f"{C.GRY}            (pause/seek requires VLC){C.R}")
    print(f"  YouTube : {'ready' if yt_dlp_available() else C.RED + 'not installed (pip install yt-dlp)' + C.R}")
    print(line)
    if count == 0:
        print(f"{C.YEL}!{C.R} No local tracks yet. Set your folder: {C.B}/folder C:\\Path\\To\\Music{C.R}")
    print(f"{C.GRY}  /help for commands{C.R}\n")


def interactive(ctx: Ctx) -> None:
    banner(ctx)
    while True:
        try:
            line = input(f"{C.CYA}{C.B}♪{C.R} ").strip()
        except (EOFError, KeyboardInterrupt):
            print()
            break
        if not line:
            continue
        if line.startswith("/"):
            if not handle_command(line, ctx):
                break
        else:
            handle_query(line, ctx)


def main(argv: Optional[list[str]] = None) -> int:
    setup_console()

    parser = argparse.ArgumentParser(
        prog="music_cli",
        description="Type a song title, it plays (local folder first, YouTube fallback).",
    )
    parser.add_argument("query", nargs="*", help="song title to play right away")
    parser.add_argument("-f", "--folder", help="music folder to use for this run")
    parser.add_argument("-v", "--volume", type=int, help="volume 0-100")
    parser.add_argument("--no-yt", action="store_true", help="disable the YouTube fallback")
    parser.add_argument("-y", "--first", action="store_true", help="auto-pick the first result")
    args = parser.parse_args(argv)

    cfg = load_config()
    if args.folder:
        cfg["music_folder"] = str(Path(args.folder).expanduser())
    if args.volume is not None:
        cfg["volume"] = max(0, min(100, args.volume))

    library = Library(Path(cfg["music_folder"]).expanduser())
    try:
        player = Player(int(cfg.get("volume", 80)))
    except BackendError as exc:
        print(f"{C.RED}{exc}{C.R}")
        return 1

    ctx = Ctx(cfg=cfg, library=library, player=player, allow_yt=not args.no_yt,
              auto_first=args.first)

    try:
        if args.query:
            handle_query(" ".join(args.query), ctx)
        else:
            # -f / -v are per-run overrides; only save when they were not used.
            if not args.folder and args.volume is None:
                save_config(cfg)
            interactive(ctx)
    finally:
        player.close()

    return 0


if __name__ == "__main__":
    try:
        raise SystemExit(main())
    except KeyboardInterrupt:
        print()
        raise SystemExit(0)

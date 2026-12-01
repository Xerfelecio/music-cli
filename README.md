# ♪ music_cli — type a title, it plays

A simple terminal music player. Type the **title of a song**, and it looks
for it in your **local music folder** first; if it's not there, it searches
**YouTube** and plays it. Lyrics show up automatically — synced line by line
when the song has timings.

No GUI. Terminal only. Powered by Python.

```
♪  MUSIC CLI  — type a title, press Enter
────────────────────────────────────────────
  Folder  : C:\Users\REX\Music  (12 tracks)
  Player  : ffplay   Volume: 80%
  YouTube : ready
────────────────────────────────────────────
  /help for commands

♪ believer
```

While a song plays, the screen looks like this:

```
▶ ███████████░░░░░░░░░░░░░░  1:42 / 3:24  vol 80%  ♪ The Weeknd - Blinding Lights
  lyrics · synced · lrclib
  I've been on my own for long enough
  Maybe you can show me how to love, maybe
  I'm going through withdrawals
  You don't even have to do too much
  You can turn me on with just a touch, baby
  I look around and
  Sin City's cold and empty (oh)
  No one's around to judge me (oh)
  I can't see clearly when you're gone
  l hide lyrics · SPACE pause/resume · ←/→ seek ±10s · +/− vol · q stop
```

The current line is highlighted in cyan and the view scrolls with the song.

## Setup (one time only)

```powershell
cd music-cli
pip install -r requirements.txt
winget install Gyan.FFmpeg
```

- `yt-dlp` — searches and streams from YouTube
- `ffmpeg` — the audio engine (`ffplay` does the actual playback)
- *Optional:* `winget install VideoLAN.VLC` — adds **pause/seek** while a
  track is playing (VLC has fuller playback controls).

Alternatively, install it as a command:

```powershell
pip install .                 # adds a "music-cli" command to PATH
pip install ".[vlc]"          # same, plus optional pause/seek support
music-cli "blinding lights"   # works from any folder
```

Settings are stored in `%APPDATA%\music-cli\config.json` on Windows
(`~/.config/music-cli/config.json` on Linux/macOS). An old `config.json` next
to the script is read automatically and migrated on the next save. You can
copy `config.example.json` there to set the folder without using the app.

## Platform notes

- **Windows** — fully supported (launcher, winget lookup, keyboard controls).
- **Linux / macOS** — playback, lyrics and keyboard controls work if
  `ffplay` or `mpv` is installed (no VLC needed).
- **Android** — works through Termux (see below).
- **iPhone / iPad** — not practical: iOS has no terminal with Python and
  audio playback support. Use a computer or an Android phone.

### Android (Termux)

Install Termux from **F-Droid** (the Play Store version is outdated), then:

```sh
pkg update
pkg install python ffmpeg
termux-setup-storage
pip install yt-dlp
```

Copy `music_cli.py` into Termux, e.g. `~/music-cli/music_cli.py`, then:

```sh
cd ~/music-cli
python music_cli.py
/folder /sdcard/Music       # or ~/storage/shared/Music
```

Notes:

- `pkg install ffmpeg` provides `ffplay`/`ffprobe`; VLC is not required.
- Turn on Termux's **extra keys row** for `q`, `l`, `SPACE` and the arrow keys.
- `Ctrl+C` — volume-up + `C` on the phone — always stops playback.
- Android storage permissions are needed for local music: `termux-setup-storage`.
- YouTube streaming and LRCLIB lyrics work like on a PC, subject to network.

## Usage

| What you want | Command |
|---|---|
| Interactive (best) | `run.bat` or `python music_cli.py` |
| Play a song right away | `python music_cli.py "perfect ed sheeran"` |
| Play, first result automatically | `python music_cli.py -y "perfect ed sheeran"` |
| Use another music folder | `python music_cli.py -f "D:\Music"` |
| Local only, no online | `python music_cli.py --no-yt` |
| Force YouTube | `/yt <title>` inside the app, or paste a link |

## What happens when you type something

1. A **file path** → plays it immediately.
2. A **YouTube/SoundCloud link** → streams it immediately.
3. A **title** → searches your local folder (fuzzy — typos still match).
   - Found locally → pick the number → play.
   - Not found → searches YouTube automatically → pick the number → play.

## Controls while playing

| Key | Action |
|---|---|
| `SPACE` | pause / resume *(VLC only)* |
| `←` `→` | seek ±10 seconds *(VLC only)* |
| `+` `-` | volume |
| `l` | show / hide the lyrics |
| `q` | stop, back to search |

## Lyrics

Lyrics are loaded in the background, so the music starts right away.

Where they come from (in order):

1. `<song>.lrc` next to the audio file → **synced**, highlighted line by line
2. `<song>.txt` next to the audio file → plain text
3. `lyrics\<song>.lrc` or `lyrics\<song>.txt` in the same folder
4. [LRCLIB](https://lrclib.net) — free, no account or API key needed
   (synced when available, otherwise plain)

Synced lyrics follow the playback position; plain lyrics scroll in proportion
to the song length. If nothing is found, the player says so and keeps playing.

To use your own lyrics, just drop a file with the same name as the song:

```
Music\
  Queen - Bohemian Rhapsody.mp3
  Queen - Bohemian Rhapsody.lrc     <- shown automatically
```

A minimal `.lrc` file looks like this (one line per timestamp):

```
[00:12.40]Is this the real life?
[00:15.80]Is this just fantasy?
[00:19.60]Caught in a landslide
```

## Commands

| Command | Action |
|---|---|
| `/folder C:\Path\To\Music` | change the music folder (saved to `config.json`) |
| `/scan` | rescan the folder (after adding new mp3s) |
| `/yt <query>` | search YouTube directly |
| `/lyrics <title>` | print the lyrics (no title = last track played) |
| `/vol 70` | set volume (also `/vol +10`, `/vol -10`) |
| `/history` | recently played tracks |
| `/help` | list all commands |
| `/quit` | exit |

## Supported formats (local)

`mp3` `m4a` `aac` `flac` `wav` `ogg` `opus` `wma` `webm` `mp4` `aiff`

Sub-folders are included in the scan.

## Files in this folder

| File | What it is |
|---|---|
| `music_cli.py` | the app itself |
| `run.bat` | double-click launcher (Windows) |
| `requirements.txt` | python packages |
| `pyproject.toml` | installable package metadata (`pip install .`) |
| `config.example.json` | sample settings (copy to your user config folder) |
| `LICENSE` | MIT license |
| `.gitignore` | keeps personal settings and caches out of git |
| `build_release.ps1` | creates a clean shareable ZIP |
| `config.json` | legacy settings file; new installs use the user config folder |

## Sharing / deploying

This is a **local terminal app** — it plays audio on the machine it runs on,
so it cannot be hosted as a web service that plays sound in someone else's
browser. To share it:

1. Put the files on GitHub (the `.gitignore` already excludes your personal
   `config.json`, caches and any bundled VLC).
2. Run `.\build_release.ps1` to create `music-cli-1.1.0.zip` with only the
   files other people need, then attach it to a GitHub Release.
3. Or publish to PyPI: `pip install build && python -m build && twine upload dist/*`.

People who download it still need Python 3.9+, `yt-dlp` and a player
(`ffplay` or VLC) installed locally; the README tells them how.

**Note:** YouTube access depends on `yt-dlp` and YouTube's current rules.
Keep it updated (`pip install -U yt-dlp`) and respect the terms of service of
any site you stream from.

## Troubleshooting

**"No audio player found"**
→ `winget install Gyan.FFmpeg` (or `winget install VideoLAN.VLC`), then run
again. A new shell is normally needed to refresh PATH, but the app also
searches the winget folder itself, so `run.bat` usually just works.

**"YouTube error: Sign in to confirm you're not a bot"**
→ YouTube is blocking that network. Try `pip install -U yt-dlp`. If it keeps
happening, try another network (e.g. a mobile hotspot).

**Audio stutters or loads slowly from YouTube**
→ Your connection to the video CDN is slow. The app streams, so on a slow
link it may buffer. Try again or use a different network.

**Colors/emoji look broken in cmd.exe**
→ Use Windows Terminal (the default on Windows 11), or just use `run.bat`
(which sets UTF-8).

**Want to use another player (mpv/ffplay)**
→ It falls back automatically if VLC is missing: `winget install Gyan.FFmpeg`
or `winget install mpv.net`.

**No lyrics / wrong lyrics**
→ LRCLIB is a community database, so rare or very new songs may be missing.
Drop a `.lrc` or `.txt` file with the same name as the song next to it and the
player will use that instead. If the artist is wrong in the filename, rename
the file to `Artist - Title.mp3` for a better match.

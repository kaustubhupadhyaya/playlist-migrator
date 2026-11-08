# playlist-migrator

Move Spotify playlists to YouTube Music. It reads a Spotify playlist through the
signed-in web player, matches every track against YouTube Music, creates or
reuses a playlist with the same name, adds tracks in batches, and writes a
report of anything it could not find.

## Features

- Exact and variant matching, so a slowed, sped-up, remix, or live version counts when the original release is not on YouTube.
- Batched adds, 25 videos per request.
- Resumable runs: state is saved per playlist and the YouTube playlist is re-read before every run, so nothing is duplicated.
- An unmatched-track report with the source track, chosen video, and status for every entry.
- A second pass (`recover_unmatched.py`) that searches full YouTube for tracks YouTube Music search misses.
- No Spotify client ID or OAuth app. The tool reads the same internal endpoints the Spotify web player uses.

## Signed-in web-player requirement

Both services must be signed in inside their own persistent browser profile:

- Spotify, at `open.spotify.com`
- YouTube Music, at `music.youtube.com`

The first time a profile is used, a Chrome or Edge window opens with an empty
profile. Sign in there and leave the session in place. Later runs reuse it. If a
session expires, run the command again and sign in in the window that opens.

The tool never asks for a password and never writes cookies itself. The browser
keeps the session in its profile; this code reads cookies in memory only while
building requests. Use a browser profile you are comfortable keeping on the
machine.

## Requirements

- Python 3.10 or newer.
- Chrome or Edge installed. Playwright drives it over the DevTools protocol.
- A Spotify account that can read the playlists you want to copy.
- A YouTube Music account that can create playlists.

## Install

```bash
python -m venv .venv
```

Windows:

```powershell
.venv\Scripts\activate
```

macOS or Linux:

```bash
source .venv/bin/activate
```

Then:

```bash
pip install -r requirements.txt
```

Playwright uses the installed Chrome or Edge, so `playwright install` is not
needed.

## Configure

Copy the examples:

```bash
cp config.example.json config.json
cp playlists.example.json playlists.json
```

`config.json`:

```json
{
  "spotify_profile": "spotify",
  "youtube_profile": "youtube",
  "youtube_authuser": 0,
  "state_dir": null,
  "profiles_dir": null,
  "artist_aliases": {}
}
```

- `spotify_profile` and `youtube_profile` are folder names under `profiles_dir`.
- `profiles_dir` defaults to `~/.playlist-migrator/profiles`.
- `state_dir` defaults to `%LOCALAPPDATA%\playlist-migrator\state` on Windows and `~/.local/share/playlist-migrator/state` elsewhere.
- `youtube_authuser` selects a Google account when the browser profile has more than one signed in. `0` is the first account.
- `artist_aliases` maps an artist name to alternate spellings or scripts, for example `{"artist name": ["別名", "alternate spelling"]}`.

For `run-all`, list the playlists in `playlists.json`:

```json
[
  {
    "name": "Example playlist",
    "uri": "spotify:playlist:0000000000000000000000",
    "id": "0000000000000000000000"
  }
]
```

`playlists.example.json` has the same shape with placeholder values. The `name`
is what the YouTube playlist is called. The `uri` and `id` come from Spotify;
`python migrate.py list` prints both.

## Usage

```bash
# List Spotify playlists. A leading * means owned or editable.
python migrate.py list

# Migrate one playlist. Privacy defaults to private.
python migrate.py run --name "Example playlist"
python migrate.py run --name "Example playlist" --privacy public
python migrate.py run --uri "spotify:playlist:0000000000000000000000"

# Retry only the tracks that did not match.
python migrate.py run --name "Example playlist" --retry-unmatched

# Migrate every playlist in playlists.json, excluding names you are done with.
python migrate.py run-all --owned-file playlists.json --exclude finished

# Check what YouTube returns for a playlist.
python migrate.py verify --name "Example playlist"

# Find matches for unmatched tracks on full YouTube, review first.
python recover_unmatched.py --input "%LOCALAPPDATA%\playlist-migrator\state\unmatched-titled.json" --dry-run
python recover_unmatched.py --input "%LOCALAPPDATA%\playlist-migrator\state\unmatched-titled.json"
```

`recover_unmatched.py` expects a JSON array where each item has `source`
(`title`, `artists`) and `yt` (the YouTube playlist id to append to). The plan
is written next to the input as `recovery_plan.json`.

## Matching

Each source track gets up to three passes:

1. Exact: songs search, then videos search. The base title, version tags, and artists must agree.
2. Variant: the same base song in any version, with an artist link through a shared name, compact spelling, alias, or a title/channel credit.
3. Title-only variant search for re-uploads that credit the artist differently.

Version tags include slowed, super and ultra slowed, sped up, rock version,
hardtekk, hardstyle, nightcore, instrumental, acoustic, extended, live, reverb,
remix, phonk, 8D, bass boost, edit, and numbered sequels such as V2 or Pt. 2.
`matching.py` is the single source of truth for title cleanup and scoring.

A variant counts as a match because the goal is to have every source track
represented on YouTube, not to require the exact release.

## Resumability

State lives in the state directory, one JSON file per playlist. Every run:

- reads the current Spotify track list,
- skips source tracks already recorded as added,
- reads the YouTube playlist and skips versions already present,
- searches only the remainder,
- saves the report and the added URI list as it goes.

If a run stops, run the same command again. The YouTube playlist is re-read and
checked, and added source URIs are recorded, so tracks are not duplicated.

## Reports

Each playlist report contains:

- `source_total`
- `matched` and `added`
- `already_present`
- `unmatched`
- `yt_playlist_id` and `yt_url`
- `results`, one entry per source track with the source title, chosen YouTube title, video ID, and status (`added`, `already-present`, `unmatched`)

`run-all` also writes `migration-summary.json`.

## Limits and notes

- Playlist privacy defaults to `private`. Pass `--privacy public` to publish.
- Adds go in batches of 25. Search requests sleep 0.2 seconds.
- The tool never deletes from Spotify and never removes tracks from YouTube.
- If a YouTube playlist with the same name already exists, it is reused and only missing tracks are added. Otherwise a new private playlist is created.
- Spotify tracks with no title or artist metadata cannot be matched.
- YouTube Music sometimes omits playable tracks from playlist reads. The count in the YouTube Music UI is authoritative.
- Spotify can change or remove the internal endpoints this tool uses. If playlist reads start failing, the persisted query hashes in `spotify_client.py` need updating.

## License

MIT. See [LICENSE](LICENSE).

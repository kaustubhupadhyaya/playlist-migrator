"""YouTube Music client for playlist creation, search, and batch adds.

Authenticates from a signed-in persistent browser profile. Cookies are read
in-process and turned into SAPISIDHASH headers for ytmusicapi. Nothing is
printed or written to disk.
"""
from __future__ import annotations

import time

from ytmusicapi import YTMusic
from ytmusicapi.auth.browser import get_authorization, initialize_headers

from browser_session import session
from config import load_config


class YouTubeClient:
    def __init__(self, profile: str | None = None):
        config = load_config()
        self.profile = profile or config["youtube_profile"]
        self.authuser = str(config.get("youtube_authuser", 0))
        self.yt: YTMusic | None = None

    def __enter__(self):
        with session(self.profile) as page:
            page.goto("https://music.youtube.com/", wait_until="domcontentloaded", timeout=60000)
            page.wait_for_timeout(3500)
            cookies = page.context.cookies("https://music.youtube.com")
        ck = {c["name"]: c["value"] for c in cookies}
        sapisid = ck.get("__Secure-3PAPISID") or ck.get("SAPISID")
        if not sapisid:
            raise RuntimeError("YouTube profile is not signed in")
        headers = initialize_headers()
        headers["cookie"] = "; ".join(f'{c["name"]}={c["value"]}' for c in cookies)
        headers["authorization"] = get_authorization(sapisid + " https://music.youtube.com")
        headers["x-goog-authuser"] = self.authuser
        self.yt = YTMusic(auth=headers)
        return self

    def __exit__(self, exc_type, exc, tb):
        self.yt = None

    def library_playlists(self) -> list[dict]:
        return self.yt.get_library_playlists(limit=300) or []

    def find_playlist(self, name: str) -> dict | None:
        target = name.strip().lower()
        exact = [p for p in self.library_playlists()
                 if (p.get("title") or "").strip().lower() == target]
        if exact:
            return exact[0]
        return None

    def create_playlist(self, name: str, description: str = "", privacy: str = "PRIVATE") -> str:
        playlist_id = self.yt.create_playlist(
            title=name,
            description=description or f"Migrated from Spotify: {name}",
            privacy_status=privacy.upper(),
        )
        return playlist_id

    def add_items(self, playlist_id: str, video_ids: list[str], chunk: int = 25) -> dict:
        added = []
        failed = []
        for i in range(0, len(video_ids), chunk):
            part = video_ids[i:i + chunk]
            try:
                resp = self.yt.add_playlist_items(playlist_id, part, duplicates=False)
                ok = {r.get("videoId") for r in (resp.get("playlistEditResults") or [])}
                added.extend([v for v in part if v in ok])
                failed.extend([v for v in part if v not in ok])
            except Exception as exc:
                failed.extend(part)
                print(f"  add chunk {i // chunk + 1} error: {type(exc).__name__}", flush=True)
            time.sleep(1.0)
        return {"added": added, "failed": failed}

    def get_tracks(self, playlist_id: str) -> list[dict]:
        try:
            pl = self.yt.get_playlist(playlist_id, limit=500) or {}
        except Exception:
            # A brand-new empty playlist can return a shell without contents.
            return []
        out = []
        for t in pl.get("tracks", []):
            out.append({
                "videoId": t.get("videoId"),
                "title": t.get("title") or "",
                "artists": [a.get("name") for a in (t.get("artists") or []) if a.get("name")],
            })
        return out

    def search(self, query: str, filter_type: str | None = None, limit: int = 15) -> list[dict]:
        try:
            results = self.yt.search(query, filter=filter_type, limit=limit) or []
        except Exception:
            return []
        out = []
        for r in results:
            vid = r.get("videoId")
            if not vid:
                continue
            out.append({
                "videoId": vid,
                "title": r.get("title") or "",
                "artists": [a.get("name") for a in (r.get("artists") or []) if a.get("name")],
                "channel": r.get("channel") or "",
                "duration": r.get("duration"),
            })
        return out

    def song_ok(self, video_id: str) -> bool:
        try:
            song = self.yt.get_song(video_id)
            return (song.get("playabilityStatus") or {}).get("status") == "OK"
        except Exception:
            return False

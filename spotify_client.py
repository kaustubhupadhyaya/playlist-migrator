"""Read Spotify playlists through the web player's Pathfinder API.

The public Web API is heavily rate-limited, so reads use the same internal
query the Spotify web player uses. No client ID, client secret, or OAuth app is
needed. Cookies stay in the signed-in browser profile and are never printed.
"""
from __future__ import annotations

import json
import time

import requests

from browser_session import session
from config import load_config

FETCH_HASH = "21ea11a6ac75a5f3e01fd365d29c18e0a4a8b7dc09f89bbb5d73910190c6acaf"
LIBRARY_HASH = "390c78e5b951029bad359785e69b07b536a509c581cbcd0aded5e5067f187455"
LIBRARY_FEATURES = ["LIKED_SONGS", "YOUR_EPISODES_V2", "PRERELEASES", "PRERELEASES_V2", "CLIPS", "EVENTS"]


class SpotifyClient:
    def __init__(self, profile: str | None = None, timeout: int = 40):
        self.profile = profile or load_config()["spotify_profile"]
        self.timeout = timeout
        self._ctx = None
        self.page = None
        self.url = None
        self.headers = None
        self.library_body = None

    def __enter__(self):
        self._ctx = session(self.profile)
        self.page = self._ctx.__enter__()
        captured = {}

        def on_response(resp):
            if "pathfinder" not in resp.url or resp.status != 200 or not resp.request.post_data:
                return
            try:
                body = resp.request.post_data_json or {}
            except Exception:
                return
            op = body.get("operationName")
            record = {
                "url": resp.request.url,
                "headers": dict(resp.request.headers),
                "body": body,
            }
            captured.setdefault("_any", record)
            if op in {"libraryV3", "fetchPlaylist"} and op not in captured:
                captured[op] = record

        self.page.on("response", on_response)
        self.page.goto("https://open.spotify.com/collection/playlists", wait_until="domcontentloaded", timeout=60000)
        self.page.wait_for_timeout(7000)
        template = captured.get("libraryV3")
        if not template:
            # Fallback: use the known persisted query. Headers come from any request.
            any_req = captured.get("_any")
            if not any_req:
                raise RuntimeError("Could not capture Spotify Pathfinder headers. Is the Spotify profile signed in?")
            template = {
                "url": any_req["url"],
                "headers": any_req["headers"],
                "body": {
                    "operationName": "libraryV3",
                    "variables": {
                        "order": None, "textFilter": "", "features": LIBRARY_FEATURES,
                        "limit": 50, "offset": 0, "flatten": False, "expandedFolders": [],
                        "folderUri": None, "includeFoldersWhenFlattening": True,
                    },
                    "extensions": {"persistedQuery": {"version": 1, "sha256Hash": LIBRARY_HASH}},
                },
            }
        self.url = template["url"]
        self.headers = {k: v for k, v in template["headers"].items()
                        if k.lower() not in {"content-length", "host"}}
        self.library_body = template["body"]
        return self

    def __exit__(self, exc_type, exc, tb):
        if self._ctx:
            self._ctx.__exit__(exc_type, exc, tb)

    def _post(self, body: dict) -> requests.Response:
        for attempt in range(5):
            resp = requests.post(self.url, headers=self.headers, json=body, timeout=self.timeout)
            if resp.status_code == 429:
                wait = int(resp.headers.get("Retry-After", "5"))
                time.sleep(min(wait, 60))
                continue
            return resp
        return resp

    def library_playlists(self) -> list[dict]:
        items = []
        offset = 0
        total = None
        while True:
            body = json.loads(json.dumps(self.library_body))
            body["variables"]["offset"] = offset
            body["variables"]["limit"] = 50
            resp = self._post(body)
            if not resp.ok:
                raise RuntimeError(f"libraryV3 failed: {resp.status_code} {resp.text[:200]}")
            node = ((resp.json().get("data") or {}).get("me") or {}).get("libraryV3") or {}
            total = node.get("totalCount")
            page_items = node.get("items") or []
            items.extend(page_items)
            offset += len(page_items)
            if not page_items or (total is not None and offset >= total):
                break
        out = []
        for entry in items:
            data = (entry.get("item") or {}).get("data") or {}
            if data.get("__typename") != "Playlist":
                continue
            owner = ((data.get("ownerV2") or {}).get("data") or {})
            caps = data.get("currentUserCapabilities") or {}
            out.append({
                "name": data.get("name"),
                "uri": data.get("uri"),
                "id": (data.get("uri") or "").split(":")[-1],
                "owner_id": owner.get("id"),
                "owner_name": owner.get("name"),
                "can_edit": bool(caps.get("canEdit") or caps.get("canAddItems")),
            })
        return out

    def fetch_playlist(self, uri: str) -> dict:
        items = []
        offset = 0
        total = None
        name = None
        while True:
            body = {
                "operationName": "fetchPlaylist",
                "variables": {
                    "uri": uri, "offset": offset, "limit": 100,
                    "enableWatchFeedEntrypoint": True,
                    "includeEpisodeContentRatingsV2": True,
                },
                "extensions": {"persistedQuery": {"version": 1, "sha256Hash": FETCH_HASH}},
            }
            resp = self._post(body)
            if not resp.ok:
                raise RuntimeError(f"fetchPlaylist failed: {resp.status_code} {resp.text[:200]}")
            pv = ((resp.json().get("data") or {}).get("playlistV2") or {})
            name = name or pv.get("name")
            content = pv.get("content") or {}
            total = content.get("totalCount")
            page_items = content.get("items") or []
            items.extend(page_items)
            offset += len(page_items)
            if not page_items or (total is not None and offset >= total):
                break
        tracks = []
        for item in items:
            data = (item.get("itemV2") or {}).get("data") or {}
            if data.get("__typename") != "Track":
                continue
            uri_value = data.get("uri") or ""
            if not uri_value.startswith("spotify:track:"):
                continue
            tracks.append({
                "uri": uri_value,
                "id": uri_value.split(":")[-1],
                "title": data.get("name") or "",
                "artists": [(a.get("profile") or {}).get("name") for a in ((data.get("artists") or {}).get("items") or [])],
                "album": ((data.get("albumOfTrack") or {}).get("name")),
            })
        return {"uri": uri, "name": name, "total": total, "tracks": tracks}

    def find_playlist(self, name: str) -> dict | None:
        target = name.strip().lower()
        playlists = self.library_playlists()
        exact = [p for p in playlists if (p.get("name") or "").strip().lower() == target]
        if exact:
            return exact[0]
        contains = [p for p in playlists if target in (p.get("name") or "").lower()]
        return contains[0] if len(contains) == 1 else None

    def owned_playlists(self) -> list[dict]:
        return [p for p in self.library_playlists() if p.get("can_edit")]

"""Migrate Spotify playlists to YouTube Music.

Usage:
  python migrate.py list
  python migrate.py run --name "My playlist"
  python migrate.py run-all --owned-file playlists.json --exclude finished
  python migrate.py verify --name "My playlist"

State and reports live in the state directory configured in config.json.
"""
from __future__ import annotations

import argparse
import datetime as dt
import json
import os
import re
import sys
import time
from pathlib import Path

os.environ.setdefault("SESSION_CLEANUP_GRACE", "86400")

sys.path.insert(0, str(Path(__file__).resolve().parent))
from config import state_dir  # noqa: E402
from matching import is_already_present, pick, variant_match  # noqa: E402
from spotify_client import SpotifyClient  # noqa: E402
from youtube_client import YouTubeClient  # noqa: E402

STATE_DIR = state_dir()
DEFAULT_OWNED = Path(__file__).resolve().parent / "playlists.json"


def slug(name: str, playlist_id: str = "") -> str:
    base = re.sub(r"[^A-Za-z0-9._-]+", "-", name or "playlist").strip("-")
    return f"{base[:60]}-{playlist_id[:6]}" if playlist_id else base[:70]


def now_iso() -> str:
    return dt.datetime.now().isoformat(timespec="seconds")


def load_state(path: Path) -> dict:
    if path.exists():
        try:
            return json.loads(path.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {}


def save_state(path: Path, state: dict) -> None:
    path.write_text(json.dumps(state, ensure_ascii=False, indent=2), encoding="utf-8")


def search_candidates(yt: YouTubeClient, source: dict) -> list[dict]:
    query = f"{source['title']} {' '.join(source['artists'][:2])}".strip()
    cands = yt.search(query, filter_type="songs", limit=15)
    cands += yt.search(query, filter_type="videos", limit=15) if not cands else []
    return cands


def match_track(yt: YouTubeClient, source: dict) -> tuple[dict | None, dict | None, str]:
    title = source.get("title") or ""
    artists = source.get("artists") or []
    if not title:
        return None, None, "empty source metadata"
    query = f"{title} {' '.join(artists[:2])}".strip()
    cands = yt.search(query, filter_type="songs", limit=15)
    best, info = pick(source, cands, "strict")
    if best:
        return best, info, "exact"
    cands += yt.search(query, filter_type="videos", limit=15)
    best, info = pick(source, cands, "strict")
    if best:
        return best, info, "exact-video"
    best, info = pick(source, cands, "variant")
    if best:
        return best, info, "variant"
    # Title-only fallback for re-uploads with different artist credits.
    base = re.sub(r"\s*[-–—]\s*(slowed|sped up|remix|hardstyle|hardtekk|instrumental|live).*$", "", title, flags=re.I)
    for q in (title, base):
        if not q or q == query:
            continue
        more = yt.search(q, filter_type="songs", limit=15) + yt.search(q, filter_type="videos", limit=10)
        best, info = pick(source, more, "variant")
        if best:
            return best, info, "variant-title"
    return None, None, "no match"


def run_playlist(yt: YouTubeClient, playlist: dict, tracks: list[dict], privacy: str,
                 dry_run: bool = False, retry_unmatched: bool = False) -> dict:
    name = playlist.get("name") or playlist.get("id")
    spotify_uri = playlist.get("uri") or f"spotify:playlist:{playlist['id']}"
    playlist_id = playlist.get("id") or spotify_uri.split(":")[-1]
    state_path = STATE_DIR / f"{slug(name, playlist_id)}.json"
    state = load_state(state_path)

    print(f"\n=== {name} ({playlist_id}) ===", flush=True)
    print(f"source tracks: {len(tracks)}", flush=True)

    yt_playlist = yt.find_playlist(name)
    if yt_playlist:
        yt_id = yt_playlist.get("playlistId")
        print(f"using existing YouTube playlist: {yt_id}", flush=True)
    elif dry_run:
        yt_id = None
        print("dry run: would create YouTube playlist", flush=True)
    else:
        yt_id = yt.create_playlist(name, privacy=privacy)
        print(f"created YouTube playlist: {yt_id}", flush=True)

    existing = yt.get_tracks(yt_id) if yt_id else []
    added_state = set(state.get("added") or [])
    results = []
    new_videos = []

    for index, track in enumerate(tracks, 1):
        source = {"uri": track["uri"], "title": track["title"], "artists": track["artists"]}
        if track["uri"] in added_state and not retry_unmatched:
            results.append({"source": source, "status": "added-previous", "match": None})
            continue
        already = is_already_present(source, existing)
        if already:
            results.append({"source": source, "status": "already-present", "match": None})
            if index % 25 == 0:
                print(f"  {index}/{len(tracks)} processed", flush=True)
            continue
        best, info, how = match_track(yt, source)
        if best:
            results.append({"source": source, "status": "matched", "match": best,
                            "how": how, "info": info})
            if best["videoId"] not in {v["videoId"] for v in existing}:
                new_videos.append(best)
                existing.append(best)
        else:
            results.append({"source": source, "status": "unmatched", "match": None, "how": how})
        if index % 25 == 0:
            matched = sum(1 for r in results if r["status"] == "matched")
            print(f"  {index}/{len(tracks)} processed, matched {matched}", flush=True)
        time.sleep(0.20)

    unique_videos = []
    seen = set()
    for item in new_videos:
        if item["videoId"] not in seen:
            seen.add(item["videoId"])
            unique_videos.append(item)

    add_result = {"added": [], "failed": []}
    if unique_videos and yt_id and not dry_run:
        print(f"adding {len(unique_videos)} tracks to YouTube", flush=True)
        add_result = yt.add_items(yt_id, [v["videoId"] for v in unique_videos])
        added_state.update(add_result["added"])

    for r in results:
        if r["status"] == "matched" and r.get("match") and r["match"]["videoId"] in add_result["added"]:
            r["status"] = "added"
    unmatched = [r for r in results if r["status"] == "unmatched"]
    summary = {
        "name": name,
        "spotify_uri": spotify_uri,
        "yt_playlist_id": yt_id,
        "yt_url": f"https://music.youtube.com/playlist?list={yt_id}" if yt_id else None,
        "source_total": len(tracks),
        "matched": sum(1 for r in results if r["status"] in {"matched", "added"}),
        "added": len(add_result["added"]),
        "already_present": sum(1 for r in results if r["status"] == "already-present"),
        "unmatched": len(unmatched),
        "privacy": privacy,
        "updated": now_iso(),
        "results": results,
    }
    state.update(summary)
    state["added"] = sorted(added_state)
    save_state(state_path, state)
    print(json.dumps({k: v for k, v in summary.items() if k != "results"}, ensure_ascii=False), flush=True)
    return summary


def cmd_list(args):
    with SpotifyClient() as sp:
        playlists = sp.library_playlists()
    for p in playlists:
        marker = "*" if p.get("can_edit") else " "
        print(f"{marker} {p['name']} | {p['id']} | owner={p.get('owner_name')}", flush=True)


def cmd_run(args):
    with SpotifyClient() as sp:
        if args.uri:
            playlist = {"uri": args.uri, "id": args.uri.split(":")[-1], "name": args.name or args.uri}
        else:
            playlist = sp.find_playlist(args.name)
        if not playlist:
            raise SystemExit(f"Spotify playlist not found: {args.name or args.uri}")
        if not playlist.get("name"):
            playlist["name"] = args.name
        data = sp.fetch_playlist(playlist["uri"])
    with YouTubeClient() as yt:
        run_playlist(yt, playlist, data.get("tracks") or [], args.privacy, args.dry_run, args.retry_unmatched)


def cmd_run_all(args):
    owned_file = Path(args.owned_file)
    if not owned_file.exists():
        raise SystemExit(f"Playlist file not found: {owned_file}. Copy playlists.example.json to playlists.json and edit it.")
    playlists = json.loads(owned_file.read_text(encoding="utf-8"))
    exclude = {x.strip().lower() for x in (args.exclude or [])}
    playlists = [p for p in playlists if (p.get("name") or "").strip().lower() not in exclude]
    print(f"playlists to migrate: {len(playlists)}", flush=True)
    prefetched = []
    with SpotifyClient() as sp:
        for playlist in playlists:
            uri = playlist.get("uri") or f"spotify:playlist:{playlist['id']}"
            data = sp.fetch_playlist(uri)
            playlist["uri"] = uri
            prefetched.append((playlist, data.get("tracks") or []))
            print(f"read {playlist.get('name')}: {len(data.get('tracks') or [])} tracks", flush=True)
    summaries = []
    with YouTubeClient() as yt:
        for playlist, tracks in prefetched:
            try:
                summaries.append(run_playlist(yt, playlist, tracks, args.privacy, args.dry_run, args.retry_unmatched))
            except Exception as exc:
                print(f"FAILED {playlist.get('name')}: {type(exc).__name__}: {str(exc)[:200]}", flush=True)
                summaries.append({"name": playlist.get("name"), "error": str(exc)[:300]})
    out = STATE_DIR / "migration-summary.json"
    out.write_text(json.dumps(summaries, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"\nsummary: {out}", flush=True)
    for s in summaries:
        print(json.dumps({k: s.get(k) for k in ("name", "source_total", "matched", "added", "unmatched", "yt_url", "error")}, ensure_ascii=False), flush=True)


def cmd_verify(args):
    with YouTubeClient() as yt:
        pl = yt.find_playlist(args.name)
        if not pl:
            raise SystemExit(f"YouTube playlist not found: {args.name}")
        tracks = yt.get_tracks(pl["playlistId"])
    print(json.dumps({"name": pl.get("title"), "id": pl.get("playlistId"),
                      "count": pl.get("count"), "readable": len(tracks)}, ensure_ascii=False))


def main():
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)

    p_list = sub.add_parser("list")
    p_list.set_defaults(func=cmd_list)

    p_run = sub.add_parser("run")
    p_run.add_argument("--name")
    p_run.add_argument("--uri")
    p_run.add_argument("--privacy", default="private", choices=["private", "public", "unlisted"])
    p_run.add_argument("--dry-run", action="store_true")
    p_run.add_argument("--retry-unmatched", action="store_true")
    p_run.set_defaults(func=cmd_run)

    p_all = sub.add_parser("run-all")
    p_all.add_argument("--owned-file", default=str(DEFAULT_OWNED))
    p_all.add_argument("--exclude", nargs="*", default=[])
    p_all.add_argument("--privacy", default="private", choices=["private", "public", "unlisted"])
    p_all.add_argument("--dry-run", action="store_true")
    p_all.add_argument("--retry-unmatched", action="store_true")
    p_all.set_defaults(func=cmd_run_all)

    p_verify = sub.add_parser("verify")
    p_verify.add_argument("--name", required=True)
    p_verify.set_defaults(func=cmd_verify)

    args = parser.parse_args()
    args.func(args)


if __name__ == "__main__":
    main()

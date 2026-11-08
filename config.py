"""Configuration for playlist-migrator.

Values come from ``config.json`` next to this file. Environment variables
override the file:

  PLAYLIST_MIGRATOR_SPOTIFY_PROFILE
  PLAYLIST_MIGRATOR_YOUTUBE_PROFILE
  PLAYLIST_MIGRATOR_YOUTUBE_AUTHUSER
  PLAYLIST_MIGRATOR_STATE_DIR
  PLAYLIST_MIGRATOR_PROFILES_DIR

No credentials are read or stored here. Browser sessions live in the local
profile directory configured below.
"""
from __future__ import annotations

import json
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent
CONFIG_PATH = ROOT / "config.json"

DEFAULTS = {
    "spotify_profile": "spotify",
    "youtube_profile": "youtube",
    "youtube_authuser": 0,
    "state_dir": None,
    "profiles_dir": None,
    "artist_aliases": {},
}

ENV_KEYS = {
    "spotify_profile": "PLAYLIST_MIGRATOR_SPOTIFY_PROFILE",
    "youtube_profile": "PLAYLIST_MIGRATOR_YOUTUBE_PROFILE",
    "youtube_authuser": "PLAYLIST_MIGRATOR_YOUTUBE_AUTHUSER",
    "state_dir": "PLAYLIST_MIGRATOR_STATE_DIR",
    "profiles_dir": "PLAYLIST_MIGRATOR_PROFILES_DIR",
}


def load_config() -> dict:
    config = dict(DEFAULTS)
    if CONFIG_PATH.exists():
        data = json.loads(CONFIG_PATH.read_text(encoding="utf-8"))
        if not isinstance(data, dict):
            raise SystemExit(f"{CONFIG_PATH} must contain a JSON object")
        config.update({key: value for key, value in data.items() if key in DEFAULTS})
    for key, env in ENV_KEYS.items():
        value = os.environ.get(env)
        if value:
            config[key] = value
    try:
        config["youtube_authuser"] = int(config["youtube_authuser"])
    except (TypeError, ValueError):
        config["youtube_authuser"] = 0
    if not isinstance(config.get("artist_aliases"), dict):
        config["artist_aliases"] = {}
    return config


def state_dir(config: dict | None = None) -> Path:
    config = config or load_config()
    if config.get("state_dir"):
        path = Path(config["state_dir"]).expanduser()
    else:
        base = os.environ.get("LOCALAPPDATA")
        root = Path(base) if base else Path.home() / ".local" / "share"
        path = root / "playlist-migrator" / "state"
    path.mkdir(parents=True, exist_ok=True)
    return path


def profiles_dir(config: dict | None = None) -> Path:
    config = config or load_config()
    if config.get("profiles_dir"):
        return Path(config["profiles_dir"]).expanduser()
    return Path.home() / ".playlist-migrator" / "profiles"

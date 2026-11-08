"""Track matching for Spotify -> YouTube Music migration.

Two levels:
  strict_match  same title/version and artist
  variant_match same song, any version (slowed, sped up, remix, etc.)

The base title is the title with version tags removed. Artist matching accepts
shared/alias/compact names and title-level artist credit on re-uploads.
"""
from __future__ import annotations

import re
import unicodedata
from difflib import SequenceMatcher

from config import load_config

VERSION_TAGS = [
    (r"super\s+slowed", "super slowed"),
    (r"ultra\s+slowed", "ultra slowed"),
    (r"extremely\s+slowed", "extremely slowed"),
    (r"mega\s+slowed", "mega slowed"),
    (r"slowed\s*(?:and|&|\+)\s*reverb(?:ed)?", "slowed reverb"),
    (r"slowed", "slowed"),
    (r"sped\s*up|speed\s*up", "sped up"),
    (r"rock\s*version", "rock version"),
    (r"hardtekk|hard\s*tekk", "hardtekk"),
    (r"hardstyle", "hardstyle"),
    (r"nightcore", "nightcore"),
    (r"instrumental", "instrumental"),
    (r"acoustic", "acoustic"),
    (r"extended", "extended"),
    (r"\blive\b", "live"),
    (r"reverb(?:ed)?", "reverb"),
    (r"remix", "remix"),
    (r"phonk", "phonk"),
    (r"\b8d\b", "8d"),
    (r"bass\s*boost", "bass boost"),
    (r"edit", "edit"),
    (r"\bsped\b", "sped up"),
]

SEQ_PATTERNS = [
    (r"\bv\s*(\d+)\b", "seq:v"),
    (r"\bpt\.?\s*(\d+)\b", "seq:p"),
    (r"\bp\.\s*(\d+)\b", "seq:p"),
    (r"\bpart\s*(\d+)\b", "seq:p"),
    (r"\bvol\.?\s*(\d+)\b", "seq:vol"),
]

NOISE_RE = re.compile(
    r"\b(official|music|video|audio|lyrics?|lyric|visuali[sz]er|hd|4k|8k|explicit|"
    r"clean|premiere|premier|mv|m/v|out\s*now|new\s*song|full\s*song|topic)\b",
    re.IGNORECASE,
)
BRACKET_RE = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")

ALIASES = {
    key.lower(): {value.lower() for value in values}
    for key, values in (load_config().get("artist_aliases") or {}).items()
}


def fold(text: str) -> str:
    text = unicodedata.normalize("NFKD", text or "")
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    return text.lower().replace("&", " and ").replace("+", " and ")


def sequence_tags(text: str) -> set[str]:
    tags = set()
    for pattern, prefix in SEQ_PATTERNS:
        for match in re.finditer(pattern, text):
            tags.add(f"{prefix}{int(match.group(1))}")
    trailing = re.search(r"\b([2-9])\b\s*$", text.strip())
    if trailing:
        tags.add(f"seq:t{trailing.group(1)}")
    return tags


def parse_title(title: str) -> tuple[str, frozenset[str]]:
    text = fold(title)
    versions = {tag for pattern, tag in VERSION_TAGS if re.search(pattern, text)}
    versions |= sequence_tags(text)
    for pattern, _tag in VERSION_TAGS:
        text = re.sub(pattern, " ", text)
    text = re.sub(r"\b(?:feat|ft|featuring|with)\b\.?\s+[^\)\]\}\-|]+", " ", text)
    text = BRACKET_RE.sub(" ", text)
    text = NOISE_RE.sub(" ", text)
    text = re.sub(r"\s+[-–—]\s+", " zzsep ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    text = text.replace(" zzsep ", " - ")
    text = re.sub(r"\s+", " ", text).strip()
    text = re.sub(r"^(?:\s*-\s*)+|(?:\s*-\s*)+$", "", text)
    return text.strip(), frozenset(versions)


def clean_artist(artist: str) -> str:
    text = fold(artist)
    text = re.sub(r"\b(feat|ft|featuring|prod|produced by|the)\b", " ", text)
    text = re.sub(r"[^a-z0-9]+", " ", text)
    return re.sub(r"\s+", " ", text).strip()


def artist_tokens(artists) -> set[str]:
    if isinstance(artists, str):
        artists = [artists]
    tokens = set()
    for artist in artists or []:
        for part in re.split(r",|;|/|\band\b|\bfeat\b|\bft\b", fold(artist)):
            cleaned = clean_artist(part)
            if cleaned and cleaned not in {"various artists", "unknown"}:
                tokens.add(cleaned)
    return tokens


def artist_score(a, b) -> float:
    sa, sb = artist_tokens(a), artist_tokens(b)
    if not sa or not sb:
        return 0.0
    direct = len(sa & sb) / len(sa | sb)
    ca = {x.replace(" ", "") for x in sa}
    cb = {x.replace(" ", "") for x in sb}
    compact = len(ca & cb) / len(ca | cb)
    return max(direct, compact)


def artist_link(source_artists, candidate_artists, candidate_title: str = "", candidate_channel: str = "") -> bool:
    sa = artist_tokens(source_artists)
    ca = artist_tokens(candidate_artists)
    if not sa:
        return False
    if ca and artist_score(source_artists, candidate_artists) >= 0.30:
        return True
    compact_a = {x.replace(" ", "") for x in sa}
    compact_b = {x.replace(" ", "") for x in ca}
    if compact_a & compact_b:
        return True
    for token in sa:
        for alias in ALIASES.get(token, set()):
            alias_c = alias.replace(" ", "")
            if alias_c in compact_b or alias_c in re.sub(r"[^a-z0-9\u00c0-\uffff]+", "", fold(candidate_title)):
                return True
    # Re-upload channels often put the artist in the video title.
    title_c = re.sub(r"[^a-z0-9\u00c0-\uffff]+", "", fold(candidate_title))
    channel_c = re.sub(r"[^a-z0-9\u00c0-\uffff]+", "", fold(candidate_channel))
    for token in compact_a:
        if len(token) >= 4 and (token in title_c or token in channel_c):
            return True
    return False


def _segments(base: str) -> list[str]:
    parts = [p.strip() for p in base.split(" - ") if p.strip()]
    return parts or [base]


def base_similarity(a: str, b: str) -> float:
    if not a or not b:
        return 0.0
    best = 0.0
    for sa in _segments(a):
        for sb in _segments(b):
            best = max(best, SequenceMatcher(None, sa, sb).ratio())
    return best


def compare(source: dict, candidate: dict) -> dict:
    ba, va = parse_title(source["title"])
    bb, vb = parse_title(candidate["title"])
    base_sim = base_similarity(ba, bb)
    art = artist_score(source.get("artists", []), candidate.get("artists", []))
    return {
        "base": base_sim,
        "artist": art,
        "same_version": va == vb,
        "versions_source": sorted(va),
        "versions_candidate": sorted(vb),
        "base_source": ba,
        "base_candidate": bb,
    }


def strict_match(source: dict, candidate: dict) -> bool:
    info = compare(source, candidate)
    return bool(info["base_source"] and info["base_candidate"]
                and info["base"] >= 0.90 and info["artist"] >= 0.30
                and info["same_version"])


def variant_match(source: dict, candidate: dict, min_base: float = 0.85) -> bool:
    info = compare(source, candidate)
    if not info["base_source"] or not info["base_candidate"] or info["base"] < min_base:
        return False
    return artist_link(source.get("artists", []), candidate.get("artists", []),
                       candidate.get("title", ""), candidate.get("channel", ""))


def pick(source: dict, candidates: list[dict], mode: str = "strict"):
    """Return (candidate, info) for the best matching candidate."""
    best = None
    best_info = None
    for cand in candidates:
        if mode == "strict":
            ok = strict_match(source, cand)
        else:
            ok = variant_match(source, cand)
        if not ok:
            continue
        info = compare(source, cand)
        key = (info["base"], info["artist"], 1 if info["same_version"] else 0)
        if best is None or key > best_info["_key"]:
            best, best_info = cand, {**info, "_key": key}
    return best, best_info


def dedupe(items: list[dict], key: str) -> list[dict]:
    seen = set()
    out = []
    for item in items:
        value = item.get(key)
        if value and value not in seen:
            seen.add(value)
            out.append(item)
    return out

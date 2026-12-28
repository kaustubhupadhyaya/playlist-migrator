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
from functools import lru_cache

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
# Precompiled once: re.search(pattern, text) re-looked up the string cache on every call.
VERSION_TAG_RES = [(re.compile(pattern), tag) for pattern, tag in VERSION_TAGS]

SEQ_PATTERNS = [
    (r"\bv\s*(\d+)\b", "seq:v"),
    (r"\bpt\.?\s*(\d+)\b", "seq:p"),
    (r"\bp\.\s*(\d+)\b", "seq:p"),
    (r"\bpart\s*(\d+)\b", "seq:p"),
    (r"\bvol\.?\s*(\d+)\b", "seq:vol"),
]
SEQ_PATTERN_RES = [(re.compile(pattern), prefix) for pattern, prefix in SEQ_PATTERNS]
TRAILING_SEQ_RE = re.compile(r"\b([2-9])\b\s*$")

NOISE_RE = re.compile(
    r"\b(official|music|video|audio|lyrics?|lyric|visuali[sz]er|hd|4k|8k|explicit|"
    r"clean|premiere|premier|mv|m/v|out\s*now|new\s*song|full\s*song|topic)\b",
    re.IGNORECASE,
)
BRACKET_RE = re.compile(r"[\(\[\{]([^\)\]\}]*)[\)\]\}]")
FEAT_RE = re.compile(r"\b(?:feat|ft|featuring|with)\b\.?\s+[^\)\]\}\-|]+")
SEP_RE = re.compile(r"\s+[-–—]\s+")
NON_ALNUM_RE = re.compile(r"[^a-z0-9]+")
SPACES_RE = re.compile(r"\s+")
EDGE_SEP_RE = re.compile(r"^(?:\s*-\s*)+|(?:\s*-\s*)+$")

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
    for pattern, prefix in SEQ_PATTERN_RES:
        for match in pattern.finditer(text):
            tags.add(f"{prefix}{int(match.group(1))}")
    trailing = TRAILING_SEQ_RE.search(text.strip())
    if trailing:
        tags.add(f"seq:t{trailing.group(1)}")
    return tags


@lru_cache(maxsize=4096)
def parse_title(title: str) -> tuple[str, frozenset[str]]:
    text = fold(title)
    versions = {tag for pattern, tag in VERSION_TAG_RES if pattern.search(text)}
    versions |= sequence_tags(text)
    for pattern, _tag in VERSION_TAG_RES:
        text = pattern.sub(" ", text)
    text = FEAT_RE.sub(" ", text)
    text = BRACKET_RE.sub(" ", text)
    text = NOISE_RE.sub(" ", text)
    text = SEP_RE.sub(" zzsep ", text)
    text = NON_ALNUM_RE.sub(" ", text)
    text = text.replace(" zzsep ", " - ")
    text = SPACES_RE.sub(" ", text).strip()
    text = EDGE_SEP_RE.sub("", text)
    return text.strip(), frozenset(versions)


def clean_artist(artist: str) -> str:
    text = fold(artist)
    text = re.sub(r"\b(feat|ft|featuring|prod|produced by|the)\b", " ", text)
    text = NON_ALNUM_RE.sub(" ", text)
    return SPACES_RE.sub(" ", text).strip()


ARTIST_SPLIT_RE = re.compile(r",|;|/|\band\b|\bfeat\b|\bft\b")


def artist_tokens(artists) -> set[str]:
    if isinstance(artists, str):
        artists = [artists]
    if artists is None:
        artists = []
    key = tuple(artists)
    if all(isinstance(a, str) for a in key):
        return set(_artist_tokens_cached(key))
    return _artist_tokens_uncached(artists)


@lru_cache(maxsize=4096)
def _artist_tokens_cached(artists: tuple[str, ...]) -> frozenset[str]:
    return frozenset(_artist_tokens_uncached(artists))


def _artist_tokens_uncached(artists) -> set[str]:
    tokens = set()
    for artist in artists or []:
        for part in ARTIST_SPLIT_RE.split(fold(artist)):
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
    return _base_similarity_cached(a, b)


@lru_cache(maxsize=65536)
def _base_similarity_cached(a: str, b: str) -> float:
    best = 0.0
    for sa in _segments(a):
        for sb in _segments(b):
            best = max(best, SequenceMatcher(None, sa, sb).ratio())
    return best


def compare(source: dict, candidate: dict, _cache: dict | None = None) -> dict:
    if _cache is None:
        _cache = {}
    def parsed(track: dict):
        title = track["title"]
        if title not in _cache:
            _cache[title] = parse_title(title)
        return _cache[title]
    ba, va = parsed(source)
    bb, vb = parsed(candidate)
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
    # Same decision as before (compare() then the base check): both checks only read
    # the source title, the candidate title and the artists/channel.
    info = compare(source, candidate, {})
    if not info["base_source"] or not info["base_candidate"] or info["base"] < min_base:
        return False
    return artist_link(source.get("artists", []), candidate.get("artists", []),
                       candidate.get("title", ""), candidate.get("channel", ""))


def pick(source: dict, candidates: list[dict], mode: str = "strict"):
    """Return (candidate, info) for the best matching candidate."""
    best = None
    best_info = None
    # One parsed title per candidate for the whole call (was: parse again for every
    # strict_match/variant_match and once more in compare for the winner).
    cache: dict = {}
    for cand in candidates:
        info = compare(source, cand, cache)
        if mode == "strict":
            ok = bool(info["base_source"] and info["base_candidate"]
                      and info["base"] >= 0.90 and info["artist"] >= 0.30
                      and info["same_version"])
        else:
            ok = bool(info["base_source"] and info["base_candidate"] and info["base"] >= 0.85
                      and artist_link(source.get("artists", []), cand.get("artists", []),
                                      cand.get("title", ""), cand.get("channel", "")))
        if not ok:
            continue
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


def is_already_present(source: dict, existing: list[dict], min_base: float = 0.85) -> bool:
    """any(variant_match(source, x) for x in existing), with titles parsed once (lru_cache)."""
    ba, _va = parse_title(source["title"])
    if not ba:
        return False
    artists = source.get("artists", [])
    for x in existing:
        title = x.get("title", "")
        bb, _vb = parse_title(title)
        if not bb or base_similarity(ba, bb) < min_base:
            continue
        if artist_link(artists, x.get("artists", []), title, x.get("channel", "")):
            return True
    return False

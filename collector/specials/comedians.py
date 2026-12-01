"""Comedian list: import from the seed file, name lookup, and TMDB/YouTube resolution."""

from __future__ import annotations

import re
from pathlib import Path

from ruamel.yaml.comments import CommentedMap, CommentedSeq

from .store import State
from .util import iso, norm, parse_iso_date, slugify

SUFFIX_RE = re.compile(r"\s*\((comedy|comedian|comic|stand[- ]?up|humor|humour)\)\s*$", re.I)
GROUP_RE = re.compile(r"(\s&\s|\band\b|\bband\b|\borchestra\b|\btrio\b|\bduo\b|\bquartet\b|\bbrothers\b|\bsisters\b)", re.I)


def new_comedian(name: str, *, tracked: bool, flags: list[str] | None = None) -> CommentedMap:
    c = CommentedMap()
    c["slug"] = slugify(name)
    c["name"] = name
    c["aliases"] = CommentedSeq()
    c["tmdb_id"] = None
    c["youtube_channel_id"] = None
    c["followed"] = False
    c["tracked"] = tracked
    if flags:
        c["flags"] = CommentedSeq(flags)
        c["checked"] = False
    return c


def clean_seed_name(raw: str) -> tuple[str, list[str]]:
    """Strip Pandora suffixes and return (name, flags)."""
    flags: list[str] = []
    name = raw.strip()
    if SUFFIX_RE.search(name):
        name = SUFFIX_RE.sub("", name).strip()
        # Pandora only adds "(Comedy)"-style suffixes to tell an artist apart from
        # someone else with the same name, usually a musician.
        flags.append("name shared with another artist on Pandora (likely a musician)")
    if GROUP_RE.search(name):
        flags.append("looks like a group or band name")
    return " ".join(name.split()), flags


def import_seed(state: State, path: Path, *, retrack: bool = True) -> dict:
    """Add names from the seed file. Returns counts."""
    existing = {c["slug"] for c in state.comedians}
    added, dupes, flagged = 0, 0, 0
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#"):
            continue
        name, flags = clean_seed_name(line)
        if not name:
            continue
        slug = slugify(name)
        if slug in existing:
            c = state.comedian(slug)
            if retrack and c is not None and not c.get("tracked"):
                c["tracked"] = True
            dupes += 1
            continue
        state.comedians.append(new_comedian(name, tracked=True, flags=flags))
        existing.add(slug)
        added += 1
        flagged += bool(flags)
    return {"added": added, "duplicates": dupes, "flagged": flagged}


class NameIndex:
    """Normalized name / alias -> comedian slug."""

    def __init__(self, comedians):
        self.by_name: dict[str, str] = {}
        self.names: dict[str, str] = {}
        for c in comedians:
            slug = c.get("slug")
            if not slug:
                continue
            self.names[slug] = c.get("name", slug)
            for n in [c.get("name", ""), *(c.get("aliases") or [])]:
                if n:
                    self.by_name.setdefault(norm(n), slug)

    def lookup(self, name: str) -> str | None:
        return self.by_name.get(norm(name))

    def find_in(self, text: str) -> list[str]:
        """Known comedian names that appear as whole phrases in text, longest first."""
        t = f" {norm(text)} "
        hits = [(len(n), s) for n, s in self.by_name.items() if len(n) > 3 and f" {n} " in t]
        out: list[str] = []
        for _, s in sorted(hits, reverse=True):
            if s not in out:
                out.append(s)
        return out

    def add(self, slug: str, name: str) -> None:
        self.names.setdefault(slug, name)
        self.by_name.setdefault(norm(name), slug)


def ensure_performers(state: State, names: list[str], index: NameIndex) -> list[str]:
    """Slugs for these names, adding untracked comedians for new names."""
    slugs = []
    for name in names:
        slug = index.lookup(name)
        if not slug:
            slug = slugify(name)
            if state.comedian(slug) is None:
                state.comedians.append(new_comedian(name, tracked=False))
            index.add(slug, name)
        if slug not in slugs:
            slugs.append(slug)
    return slugs


# --- resolution -------------------------------------------------------------

def resolve(state: State, ctx, *, limit: int, retry_after_days: int = 30,
            tmdb_limit: int = 1000) -> dict:
    """Find TMDB person IDs and YouTube channel IDs for tracked comedians.

    TMDB lookups are free, so every tracked comedian is tried each run (up to tmdb_limit).
    YouTube channel searches cost 100 quota units each, so only `limit` run per night.
    """
    from .sources import tmdb, youtube_api

    stats = {"tmdb": 0, "youtube": 0, "needs_review": 0, "tmdb_tried": 0, "youtube_tried": 0}
    today = ctx.today

    def due(c, key: str) -> bool:
        last = parse_iso_date(c.get(key) or c.get("resolve_attempted"))
        return not last or (today - last).days >= retry_after_days

    tracked = [c for c in state.comedians if c.get("tracked")]
    if ctx.env.get("TMDB_READ_TOKEN"):
        rescore = [c for c in tracked if c.get("tmdb_id") and "people named" in (c.get("tmdb_review") or "")
                   and not c.get("tmdb_rescored")]       # picked by popularity before; pick again by credits
        todo = [c for c in tracked if not c.get("tmdb_id") and due(c, "tmdb_attempted")] + rescore
        for c in todo[:tmdb_limit]:
            stats["tmdb_tried"] += 1
            pid, note = tmdb.find_person(ctx, c["name"])
            if c in rescore:
                c["tmdb_rescored"] = True
            if pid and pid != c.get("tmdb_id"):
                if c.get("tmdb_id"):
                    stats["tmdb_changed"] = stats.get("tmdb_changed", 0) + 1
                    c.pop("tmdb_history_checked", None)     # new person: check their whole career
                    c.pop("imdb_id", None)
                    c.pop("imdb_lookup", None)
                c["tmdb_id"] = pid
                stats["tmdb"] += 1
            _note(c, "tmdb_review", note)
            c["tmdb_attempted"] = iso(today)
    if ctx.env.get("TMDB_READ_TOKEN"):
        # Their IMDb ID (via TMDB) lets the IMDb source find specials whose titles don't name them.
        for c in [c for c in tracked if c.get("tmdb_id") and not c.get("imdb_id")
                  and c.get("imdb_lookup") != c.get("tmdb_id")][:tmdb_limit]:
            try:
                ext = tmdb._get(ctx, f"/person/{c['tmdb_id']}/external_ids")
            except Exception:
                continue
            c["imdb_lookup"] = c["tmdb_id"]
            if ext.get("imdb_id"):
                c["imdb_id"] = ext["imdb_id"]
                stats["imdb"] = stats.get("imdb", 0) + 1
    if ctx.env.get("YOUTUBE_API_KEY"):
        for c in [c for c in tracked if not c.get("youtube_channel_id") and due(c, "youtube_attempted")][:limit]:
            stats["youtube_tried"] += 1
            cid, note = youtube_api.find_channel(ctx, c["name"], c.get("youtube_handle"))
            if cid:
                c["youtube_channel_id"] = cid
                stats["youtube"] += 1
            _note(c, "youtube_review", note)
            c["youtube_attempted"] = iso(today)
    for c in tracked:   # tidy up the fields used by the first version
        if c.get("tmdb_attempted") or c.get("youtube_attempted"):
            c.pop("resolve_attempted", None)
        if "tmdb_review" in c or "youtube_review" in c:
            c.pop("needs_review", None)
    stats["needs_review"] = sum(1 for c in tracked if c.get("tmdb_review") or c.get("youtube_review"))
    return stats


def _note(c, key: str, note: str | None) -> None:
    if note:
        c[key] = note
    elif key in c:
        del c[key]


def flagged(state: State) -> list[dict]:
    return [c for c in state.comedians
            if (c.get("flags") and not c.get("checked"))
            or c.get("needs_review") or c.get("tmdb_review") or c.get("youtube_review")]



# --- adding comedians ----------------------------------------------------------------

def normalize(state: State) -> int:
    """Fill in entries added by hand as just `- name: Josh Johnson`; merge duplicates. Returns how many changed."""
    changed = 0
    seen: dict[str, dict] = {}
    keep = []
    for c in list(state.comedians):
        if not isinstance(c, dict) or not (c.get("name") or c.get("slug")):
            changed += 1
            continue
        if not c.get("slug"):
            name, flags = clean_seed_name(str(c["name"]))
            full = new_comedian(name, tracked=c.get("tracked", True), flags=flags)
            for k, v in c.items():
                if k != "name" and v is not None:
                    full[k] = v
            c = full
            changed += 1
        if c["slug"] in seen:                       # same person twice: keep the first, keep it tracked
            first = seen[c["slug"]]
            first["tracked"] = bool(first.get("tracked") or c.get("tracked"))
            for k in ("tmdb_id", "youtube_channel_id"):
                first[k] = first.get(k) or c.get(k)
            changed += 1
            continue
        seen[c["slug"]] = c
        keep.append(c)
    if changed:
        state.comedians.clear()
        state.comedians.extend(keep)
    return changed


def _youtube_ref(value: str | None) -> dict:
    """'@handle', a channel URL, or a UC… channel ID → fields for comedians.yaml."""
    v = (value or "").strip()
    if not v:
        return {}
    m = re.search(r"(UC[0-9A-Za-z_-]{22})", v)
    if m:
        return {"youtube_channel_id": m[1]}
    m = re.search(r"@([0-9A-Za-z_.\-]+)", v)
    return {"youtube_handle": "@" + m[1]} if m else {}


def _tmdb_ref(value: str | None) -> int | None:
    m = re.search(r"(?:person/)?(\d+)", (value or "").strip())
    return int(m[1]) if m else None


def add(state: State, name: str, *, youtube: str | None = None, tmdb: str | None = None) -> tuple[str, str]:
    """Add (or start tracking) one comedian. Returns (slug, 'added' | 'now tracked' | 'already tracked')."""
    clean, flags = clean_seed_name(name)
    slug = slugify(clean)
    c = state.comedian(slug)
    if c is None:
        c = new_comedian(clean, tracked=True, flags=flags)
        state.comedians.append(c)
        status = "added"
    elif not c.get("tracked"):
        c["tracked"] = True
        status = "now tracked"
    else:
        status = "already tracked"
    for k, v in _youtube_ref(youtube).items():
        c[k] = v
        c.pop("youtube_attempted", None)
    if _tmdb_ref(tmdb):
        c["tmdb_id"] = _tmdb_ref(tmdb)
        c.pop("tmdb_review", None)
    if status != "already tracked":
        for k in ("tmdb_attempted", "youtube_attempted", "tmdb_history_checked"):
            c.pop(k, None)                          # look them up and check their whole career tonight
    return slug, status

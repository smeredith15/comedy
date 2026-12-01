"""IMDb non-commercial datasets: the most complete catalog of specials.

Information courtesy of IMDb (https://www.imdb.com). Used with permission.
Personal, non-commercial use: https://developer.imdb.com/non-commercial-datasets/

Two files are streamed (never saved): title.basics (every title's type, year, runtime,
genres) and title.principals (who is billed, and as what). A title becomes a candidate
when it's a TV special, video or short film-length movie in Comedy and either

  * its title starts with a comedian's name ("Bob Saget: That Ain't Right"), or
  * a comedian with a known IMDb ID is billed first as themselves.

IMDb only gives a release year, so these records carry `date_precision: year` until
TMDB, Wikipedia or YouTube supply a real date.
"""

from __future__ import annotations

import gzip
import io
import re
from pathlib import Path

from ..util import looks_non_english, norm
from . import Context, SourceSkipped, make_candidate

BASE = "https://datasets.imdbws.com/"
TYPES = {"tvSpecial", "video", "movie", "tvMovie"}
SELF_CHAR = re.compile(r'"(self|him\s*self|her\s*self|themselves?)\b', re.I)


def _lines(ctx: Context, name: str):
    """Yield the lines of one dataset file (header skipped). Uses IMDB_DATA_DIR if set (tests, local runs)."""
    local = ctx.env.get("IMDB_DATA_DIR")
    if local and (Path(local) / name).exists():
        f = gzip.open(Path(local) / name, "rt", encoding="utf-8", newline="\n")
    else:
        raw = ctx.http.open_stream(BASE + name)
        f = io.TextIOWrapper(gzip.GzipFile(fileobj=raw), encoding="utf-8", newline="\n")
    with f:
        next(f, None)
        for line in f:
            yield line.rstrip("\n")


def _due(ctx: Context) -> bool:
    if ctx.since_year:
        return True
    every = int(ctx.config.collector("imdb").get("every_days", 7))
    last = ctx.imdb_last_run
    return not last or (ctx.today - last).days >= every


def name_prefixes(names: dict[str, str]) -> dict[str, str]:
    """normalized name -> slug, for matching "Name: Title" prefixes."""
    return {norm(n): slug for slug, n in names.items() if norm(n)}


def title_names(raw: str, prefixes: dict[str, str]) -> str | None:
    """The comedian a title starts with ("Bob Saget: That Ain't Right" → bob-saget), if any.

    The name must be followed by more title. One-word names (Sinbad, Godfrey) only count
    when a colon comes right after them.
    """
    words = norm(raw).split()
    for k in range(min(4, len(words) - 1), 0, -1):
        key = " ".join(words[:k])
        if key not in prefixes:
            continue
        if k == 1 and (":" not in raw or norm(raw.split(":", 1)[0]) != key):
            continue
        return prefixes[key]
    return None


def collect(ctx: Context) -> list[dict]:
    cfg = ctx.config.collector("imdb")
    if not _due(ctx):
        raise SourceSkipped(f"runs every {cfg.get('every_days', 7)} days; last run {ctx.imdb_last_run}")
    min_rt = int(cfg.get("min_runtime", 20))
    max_rt = int(cfg.get("max_runtime", 110))
    since = ctx.since_year or int(cfg.get("since_year", 1960))

    names = {c["slug"]: c.get("name") or c["slug"] for c in ctx.comedians
             if c.get("slug") and (c.get("tracked") or c["slug"] in ctx.performers)}
    prefixes = name_prefixes(names)
    by_nconst = {c["imdb_id"]: c["slug"] for c in ctx.comedians if c.get("imdb_id") and c.get("slug") in names}

    # 1. title.basics → titles that could be specials
    titles: dict[str, dict] = {}
    for line in _lines(ctx, "title.basics.tsv.gz"):
        parts = line.split("\t")
        if len(parts) < 9:
            continue
        tconst, ttype, primary, _orig, adult, year, _end, runtime, genres = parts[:9]
        if ttype not in TYPES or adult == "1" or year == "\\N" or int(year) < since:
            continue
        g = set(genres.split(",")) if genres != "\\N" else set()
        if g and not g & {"Comedy", "Documentary", "Talk-Show"}:
            continue
        rt = int(runtime) if runtime.isdigit() else None
        if rt is not None and not (min_rt <= rt <= max_rt):
            continue
        if ttype in ("movie", "tvMovie") and "Comedy" not in g:
            continue
        titles[tconst] = {"type": ttype, "title": primary, "year": int(year), "runtime": rt, "genres": g,
                          "named": title_names(primary, prefixes)}

    # 2. title.principals → who's billed on those titles
    billing: dict[str, list[tuple[int, str, str, bool]]] = {}
    for line in _lines(ctx, "title.principals.tsv.gz"):
        tab = line.find("\t")
        tconst = line[:tab]
        if tconst not in titles:
            continue
        parts = line.split("\t")
        if len(parts) < 6:
            continue
        _t, ordering, nconst, category, _job, characters = parts[:6]
        if category not in ("self", "actor", "actress"):
            continue
        is_self = category == "self" or bool(SELF_CHAR.search(characters))
        billing.setdefault(tconst, []).append((int(ordering) if ordering.isdigit() else 99, nconst, category, is_self))

    # 3. decide
    out = []
    for tconst, t in titles.items():
        bills = sorted(billing.get(tconst, []))
        selfs = [b for b in bills if b[3]]
        top = bills[0] if bills else None
        slug = t["named"]
        via = "named_title" if slug else None
        if not slug and top and top[3] and top[1] in by_nconst:
            slug, via = by_nconst[top[1]], "billed_first_as_self"
        if not slug:
            continue
        # Billed first *as themselves*: a comic playing Santa in a film is billed first too.
        top_is_them = bool(top) and top[3] and (by_nconst.get(top[1]) == slug or via == "named_title")
        evidence = [via, f"imdb_{t['type']}"]
        if top_is_them or via == "billed_first_as_self":
            evidence.append("top_billed")
        elif not bills:
            evidence.append("unbilled")          # IMDb lists no cast; the title naming them is the evidence
        if "Comedy" in t["genres"]:
            evidence.append("comedy_genre")
        elif not t["genres"]:
            evidence.append("no_genre")
        name = names[slug]
        title = t["title"]
        if via == "named_title" and (re.match(rf"^.{{{len(name)}}}\s*[:\-–—|]", title) or
                                     re.search(r"\blive\b", title, re.I)):
            evidence.append("special_title")         # "Name: Title", "Name - Live at …"
        if norm(title).startswith(norm(name) + " "):
            title = title[len(name):].strip(" :-–—") or title
        out.append(make_candidate(
            "imdb", f"imdb:{tconst}",
            title=title,
            raw_title=t["title"],
            performer_names=[name],
            release_date=f"{t['year']}-01-01",
            date_precision="year",
            language="xx" if looks_non_english(t["title"]) else None,
            runtime_min=t["runtime"],
            ids={"imdb": tconst},
            url=f"https://www.imdb.com/title/{tconst}/",
            evidence=sorted(evidence),
            showcase=len(selfs) >= 4 or _showcase(ctx, t["title"]),
            trusted=True,
        ))
    return out


def _showcase(ctx: Context, title: str) -> bool:
    from ..util import contains_phrase
    return any(contains_phrase(title, h) for h in ctx.config.scope.get("showcase_title_hints", []))

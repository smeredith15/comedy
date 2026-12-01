"""TMDB: stand-up specials on streaming and TV, with runtimes, IMDb IDs and where to watch.

This product uses the TMDB API but is not endorsed or certified by TMDB.
Where-to-watch data comes from JustWatch via TMDB.
"""

from __future__ import annotations

import datetime as dt

import re

from ..util import iso, norm, parse_iso_date
from . import Context, SourceSkipped, make_candidate

API = "https://api.themoviedb.org/3"
COMEDY_GENRE = 35
DOCUMENTARY_GENRE = 99
ANIMATION_GENRE = 16
FAMILY_GENRE = 10751
SELF_CHARACTER = re.compile(r"^\s*(self|him\s*self|her\s*self|them\s*selves|themselves|himself|herself|narrator, self)\b", re.I)
KIND = {"flatrate": "subscription", "free": "free", "ads": "ads"}


def _headers(ctx: Context) -> dict:
    token = ctx.env.get("TMDB_READ_TOKEN")
    if not token:
        raise SourceSkipped("TMDB_READ_TOKEN not set")
    return {"Authorization": f"Bearer {token}", "Accept": "application/json"}


def _get(ctx: Context, path: str, **params):
    return ctx.http.get_json(API + path, params=params or None, headers=_headers(ctx))


def keyword_ids(ctx: Context) -> list[int]:
    out = []
    for name in ctx.config.collector("tmdb").get("discover_keywords") or ["stand-up comedy"]:
        res = _get(ctx, "/search/keyword", query=name)
        hits = [k["id"] for k in res.get("results", []) if norm(k.get("name", "")) == norm(name)]
        if hits:
            out.append(hits[0])
        else:
            ctx.warn(f"tmdb: keyword {name!r} not found")
    return out


def find_person(ctx: Context, name: str) -> tuple[int | None, str | None]:
    """(person id, review note).

    Several people often share a comedian's name (TMDB has 12 Ron Taylors). Popularity
    picks the famous actor, so instead score each same-name person by how many of their
    credits look like their own stand-up specials, and take the best.
    """
    res = _get(ctx, "/search/person", query=name)
    exact = [p for p in res.get("results", []) if norm(p.get("name", "")) == norm(name)]
    if len(exact) == 1:
        return exact[0]["id"], None
    if len(exact) > 1:
        scored = []
        for p in exact[:12]:
            try:
                credits = _get(ctx, f"/person/{p['id']}/movie_credits").get("cast", [])
            except Exception:
                credits = []
            score = 0
            for m in credits:
                f = credit_flags(m, name)
                if f:
                    score += 2 if "named_title" in f else 1
            scored.append((score, p.get("popularity") or 0, p["id"]))
        scored.sort(reverse=True)
        best_score, _, best = scored[0]
        ids = ", ".join(str(p["id"]) for p in exact)
        if best_score and (len(scored) == 1 or best_score > scored[1][0]):
            return best, None                       # one of them clearly has the specials
        why = "none has special-shaped credits" if not best_score else "several have special-shaped credits"
        return best, f"tmdb: {len(exact)} people named {name} ({ids}); {why}; picked {best}"
    if res.get("results"):
        p = res["results"][0]
        return None, f"tmdb: no exact match; closest is {p.get('name')} ({p['id']})"
    return None, "tmdb: no person found"


def search_titles(ctx: Context, name: str) -> list[int]:
    """Movies whose title starts with the comedian's name ("Ron Taylor: Avalanche").

    Specials on TMDB are titled this way far more consistently than they're tagged or
    credited, so this finds them even when the person match is wrong or missing.
    """
    out: list[int] = []
    n = norm(name)
    for page in (1, 2):
        res = _get(ctx, "/search/movie", query=name, include_adult="false", page=page)
        for m in res.get("results", []):
            t = norm(m.get("title") or "")
            if t.startswith(n + " ") or t == n:
                out.append(m["id"])
        if page >= (res.get("total_pages") or 1):
            break
    return out


def collect(ctx: Context) -> list[dict]:
    _headers(ctx)
    cfg = ctx.config.collector("tmdb")
    today = ctx.today
    if ctx.since_year:
        start = dt.date(ctx.since_year, 1, 1)
    else:
        start = today - dt.timedelta(days=int(cfg.get("lookback_days", 60)))
    end = today + dt.timedelta(days=int(cfg.get("lookahead_days", 365)))

    kw = keyword_ids(ctx)
    movie_ids: dict[int, set[str]] = {}
    if kw:
        page, pages = 1, 1
        max_pages = int(cfg.get("max_pages", 200))
        while page <= min(pages, max_pages, 500):
            res = _get(ctx, "/discover/movie", with_keywords="|".join(map(str, kw)),
                       **{"primary_release_date.gte": iso(start), "primary_release_date.lte": iso(end)},
                       sort_by="primary_release_date.desc", include_adult="false", page=page)
            pages = res.get("total_pages", 1)
            for m in res.get("results", []):
                movie_ids.setdefault(m["id"], set()).add("keyword")
            page += 1

    if cfg.get("person_credits", True):
        known = {k.split(":", 1)[1] for k in ctx.known_ids if k.startswith("tmdb:")}
        for slug, person, name in _tracked_people(ctx):
            full = slug in ctx.tmdb_history        # first look at this comedian: whole career
            try:
                credits = _get(ctx, f"/person/{person}/movie_credits")
            except Exception as e:  # one bad person shouldn't stop the run
                ctx.warn(f"tmdb: credits for {slug}: {e}")
                continue
            for m in credits.get("cast", []):
                flags = credit_flags(m, name)
                if flags is None:
                    continue
                d = parse_iso_date(m.get("release_date"))
                if not full and d and not (start <= d <= end):
                    continue
                if full and str(m["id"]) in known and not (d and start <= d <= end):
                    continue                       # already in the database; nothing new to learn
                movie_ids.setdefault(m["id"], set()).update({"person_credit", f"credit_of:{slug}"} | flags)

    if cfg.get("title_search", True):
        known = {k.split(":", 1)[1] for k in ctx.known_ids if k.startswith("tmdb:")}
        names = {c["slug"]: c.get("name") or c["slug"] for c in ctx.comedians if c.get("slug")}
        for slug in sorted(ctx.tmdb_name_search):
            try:
                hits = search_titles(ctx, names.get(slug, slug))
            except Exception as e:
                ctx.warn(f"tmdb: title search for {slug}: {e}")
                continue
            for mid in hits:
                if str(mid) not in known:
                    movie_ids.setdefault(mid, set()).update({"person_credit", "name_search", f"credit_of:{slug}"})

    out = []
    for mid, how in sorted(movie_ids.items()):
        try:
            details = _get(ctx, f"/movie/{mid}",
                           append_to_response="credits,external_ids,watch/providers,release_dates,keywords")
        except Exception as e:
            ctx.warn(f"tmdb: movie {mid}: {e}")
            continue
        cand = to_candidate(ctx, details, kw, how)
        if cand:
            out.append(cand)
    return out


def _tracked_people(ctx: Context):
    for c in ctx.comedians:
        if c.get("tracked") and c.get("tmdb_id"):
            yield c["slug"], c["tmdb_id"], c.get("name") or c["slug"]


def names_in_title(title: str, name: str) -> bool:
    t, n = f" {norm(title)} ", norm(name)
    return bool(n) and (t.startswith(f" {n} ") or f" {n} " in t)


def credit_flags(credit: dict, name: str) -> set[str] | None:
    """Cheap filter on a person's credit list, before fetching details.

    Keep a credit only if it could be their own special: the title names them, or they're
    billed as themselves at the top. This drops their acting roles, cameos, roasts and
    other people's shows without a details request each.
    """
    title = credit.get("title") or ""
    genres = set(credit.get("genre_ids") or [])
    if genres & {ANIMATION_GENRE, FAMILY_GENRE}:
        return None
    is_self = bool(SELF_CHARACTER.match(credit.get("character") or ""))
    order = credit.get("order")
    top = order is None or order == 0
    named = names_in_title(title, name)
    if not (named or (is_self and top)):
        return None
    if genres and COMEDY_GENRE not in genres and not (named and is_self):
        return None
    return ({"named_title"} if named else set()) | ({"self_credit"} if is_self else set()) | (
        {"top_billed"} if top else set())


def to_candidate(ctx: Context, m: dict, keyword_ids_: list[int], how: set[str]) -> dict | None:
    region = ctx.config.scope.get("region", "US")
    kw_ids = {k["id"] for k in (m.get("keywords") or {}).get("keywords", [])}
    evidence = sorted(how | ({"keyword"} if kw_ids & set(keyword_ids_) else set()))
    cast = sorted((m.get("credits") or {}).get("cast", []), key=lambda c: c.get("order", 99))
    cast_names = [c["name"] for c in cast]

    credited = [x.split(":", 1)[1] for x in sorted(how) if x.startswith("credit_of:")]
    evidence = [e for e in evidence if not e.startswith("credit_of:")]
    if "person_credit" in how and "keyword" not in evidence:
        # A tracked comic's credit that TMDB didn't tag stand-up. Decide from the details.
        rt = m.get("runtime") or 0
        genres = {g.get("id") for g in m.get("genres") or []}
        if not 20 <= rt <= 100 or genres & {ANIMATION_GENRE, FAMILY_GENRE}:
            return None
        names = [ctx.index.names.get(sl, sl) for sl in credited]
        named = any(names_in_title(m.get("title") or "", n) for n in names)
        is_self = "self_credit" in how
        top_name = cast_names[0] if cast_names else None
        top = top_name is None or any(norm(top_name) == norm(n) for n in names)
        if DOCUMENTARY_GENRE in genres and not (named and (is_self or (top and len(cast) <= 3))):
            return None                  # specials are sometimes filed as documentaries; real docs have big casts
        solo = top and (len(cast) <= 6 or named)
        if named and (is_self or top) and solo:
            evidence += ["special_shaped_title", "solo_credit"]
        elif is_self and solo and len(cast) <= 4:
            evidence += ["plays_self", "solo_credit"]
        elif named:
            evidence.append("special_shaped_title")       # review: names them, but others are billed above
        else:
            return None
        performers, title = names[:1], _strip_name(m.get("title") or "", names[:1])
    else:
        performers, title = _performers_and_title(ctx, m.get("title") or "", cast_names)

    release = _us_release(m, region) or m.get("release_date") or None
    platforms = []
    wp = ((m.get("watch/providers") or {}).get("results") or {}).get(region) or {}
    for key, kind in KIND.items():
        for p in wp.get(key, []) or []:
            e = ctx.platforms.entry(p.get("provider_name", ""), kind=kind)
            if not any(x["platform"] == e["platform"] for x in platforms):
                platforms.append(e)

    showcase = len(set(n for n in performers)) > 2 or _showcase_title(ctx, m.get("title", ""))
    return make_candidate(
        "tmdb", f"tmdb:{m['id']}",
        title=title or m.get("title"),
        raw_title=m.get("title"),
        performer_names=performers,
        release_date=release,
        runtime_min=m.get("runtime") or None,
        language=m.get("original_language"),
        platforms=platforms,
        ids={"tmdb": str(m["id"]), "imdb": (m.get("external_ids") or {}).get("imdb_id") or m.get("imdb_id")},
        url=f"https://www.themoviedb.org/movie/{m['id']}",
        evidence=evidence,
        showcase=showcase,
        trusted=True,
    )


def _strip_name(raw: str, names: list[str]) -> str:
    for n in names:
        if norm(raw).startswith(norm(n) + " "):
            rest = raw[len(n):].strip(" :-–—")
            return rest or raw
    return raw


def _performers_and_title(ctx: Context, raw: str, cast_names: list[str]) -> tuple[list[str], str]:
    """'Jane Doe: Example Hour' -> (['Jane Doe'], 'Example Hour'); otherwise top-billed cast."""
    cast_norm = {norm(n): n for n in cast_names}
    if ":" in raw:
        prefix, rest = (x.strip() for x in raw.split(":", 1))
        names = [n.strip() for n in re.split(r"\s+(?:&|and)\s+|,\s*", prefix) if n.strip()]
        found = []
        for n in names:
            if norm(n) in cast_norm:
                found.append(cast_norm[norm(n)])
            elif ctx.index.lookup(n):
                found.append(ctx.index.names.get(ctx.index.lookup(n), n))
        if names and len(found) == len(names) and rest:
            return found, rest
    if cast_names:
        first = cast_names[0]
        if norm(raw).startswith(norm(first) + " "):
            return [first], raw[len(first):].strip(" :-–—") or raw
        return [first], raw
    return [], raw


def _us_release(m: dict, region: str) -> str | None:
    for r in (m.get("release_dates") or {}).get("results", []):
        if r.get("iso_3166_1") == region:
            dates = sorted(d["release_date"][:10] for d in r.get("release_dates", []) if d.get("release_date"))
            if dates:
                return dates[0]
    return None


def _showcase_title(ctx: Context, title: str) -> bool:
    from ..util import contains_phrase
    return any(contains_phrase(title, h) for h in ctx.config.scope.get("showcase_title_hints", []))

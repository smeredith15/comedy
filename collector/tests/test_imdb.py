"""IMDb datasets source, against small fictional files in IMDb's exact TSV layout."""
import gzip

from conftest import TODAY, FakeHttp

from specials import comedians, pipeline

BASICS = """tconst\ttitleType\tprimaryTitle\toriginalTitle\tisAdult\tstartYear\tendYear\truntimeMinutes\tgenres
tt0000001\ttvSpecial\tBob Sample: That Ain't Right\tBob Sample: That Ain't Right\t0\t2007\t\\N\t59\tComedy
tt0000002\ttvSpecial\tRon Sample: Avalanche\tRon Sample: Avalanche\t0\t2024\t\\N\t\\N\tComedy
tt0000003\tmovie\tBob Sample Saves Christmas\tBob Sample Saves Christmas\t0\t2010\t\\N\t95\tComedy,Family
tt0000004\ttvSpecial\tThe Big Comedy Night\tThe Big Comedy Night\t0\t2012\t\\N\t60\tComedy
tt0000005\tvideo\tZero to Sixty\tZero to Sixty\t0\t2017\t\\N\t74\tComedy
tt0000006\ttvEpisode\tBob Sample: Episode\tBob Sample: Episode\t0\t2015\t\\N\t22\tComedy
tt0000007\ttvSpecial\tBob Sample: Le spectacle sans fin\tBob Sample: Le spectacle sans fin\t0\t2016\t\\N\t70\tComedy
tt0000008\ttvSpecial\tBob Sample: Rock Show\tBob Sample: Rock Show\t0\t2018\t\\N\t80\tMusic,Documentary
tt0000009\ttvSpecial\tJane Sample: Example Hour\tJane Sample: Example Hour\t0\t2026\t\\N\t58\tComedy
"""
PRINCIPALS = """tconst\tordering\tnconst\tcategory\tjob\tcharacters
tt0000001\t1\tnm0000100\tself\t\\N\t["Self"]
tt0000002\t1\tnm0000999\tdirector\t\\N\t\\N
tt0000003\t1\tnm0000100\tactor\t\\N\t["Santa"]
tt0000004\t1\tnm0000100\tself\t\\N\t["Self"]
tt0000004\t2\tnm0000201\tself\t\\N\t["Self"]
tt0000004\t3\tnm0000202\tself\t\\N\t["Self"]
tt0000004\t4\tnm0000203\tself\t\\N\t["Self"]
tt0000005\t1\tnm0000100\tself\t\\N\t["Self - Comedian"]
tt0000007\t1\tnm0000100\tself\t\\N\t["Self"]
tt0000009\t1\tnm0000300\tself\t\\N\t["Self"]
"""


def write_files(tmp_path):
    d = tmp_path / "imdb"
    d.mkdir()
    for name, body in (("title.basics.tsv.gz", BASICS), ("title.principals.tsv.gz", PRINCIPALS)):
        with gzip.open(d / name, "wt", encoding="utf-8") as f:
            f.write(body)
    return d


def test_imdb_source(repo, config, state, tmp_path):
    d = write_files(tmp_path)
    for n in ("Bob Sample", "Ron Sample", "Jane Sample"):
        state.comedians.append(comedians.new_comedian(n, tracked=True))
    state.comedian("bob-sample")["imdb_id"] = "nm0000100"
    # Already in the database from TMDB with a real date: IMDb matches it by its tt ID.
    state.specials["jane-sample--example-hour--2026"] = {
        "id": "jane-sample--example-hour--2026", "title": "Example Hour", "performers": ["jane-sample"],
        "release_date": "2026-03-10", "ids": {"imdb": "tt0000009"}, "platforms": [], "sources": []}
    env = {"IMDB_DATA_DIR": str(d)}
    report = pipeline.run(state, config, FakeHttp({}), today=TODAY, env=env, sources=["imdb"])
    assert report.sources["imdb"]["status"] == "ok", report.sources

    ids = set(state.specials)
    assert "bob-sample--that-aint-right--2007" in ids         # named and billed as Self
    assert "ron-sample--avalanche--2024" in ids               # named; IMDb lists no performer
    assert "bob-sample--zero-to-sixty--2017" in ids           # title doesn't name him, but he's billed first as Self
    assert not any("christmas" in i for i in ids)             # an acting role in a film
    assert not any("big-comedy-night" in i for i in ids)      # four comics billed: showcase
    assert not any("episode" in i or "spectacle" in i or "rock-show" in i for i in ids)  # episode / French / music doc

    s = state.specials["bob-sample--that-aint-right--2007"]
    assert s["date_precision"] == "year" and s["release_date"] == "2007-01-01" and s["status"] == "released"
    jane = state.specials["jane-sample--example-hour--2026"]
    assert jane["release_date"] == "2026-03-10" and "date_precision" not in jane   # real date kept
    assert state.meta["imdb_last_run"] == TODAY.isoformat()

    # Weekly: the next night skips it.
    again = pipeline.run(state, config, FakeHttp({}), today=TODAY, env=env, sources=["imdb"])
    assert again.sources["imdb"]["status"] == "skipped"


def test_real_date_replaces_imdb_year(state, config):
    from specials.match import derive, merge_into, new_special
    imdb = {"title": "That Ain't Right", "performers": ["bob-sample"], "release_date": "2007-01-01",
            "date_precision": "year", "ids": {"imdb": "tt1"}, "platforms": []}
    s = new_special(imdb, {}, TODAY)
    merge_into(s, {"title": "That Ain't Right", "release_date": "2007-08-14", "ids": {"tmdb": "5"},
                   "platforms": [{"platform": "netflix", "kind": "subscription"}]})
    derive(s, config.scope, TODAY)
    assert s["release_date"] == "2007-08-14" and "date_precision" not in s


def test_imdb_film_rules(repo, config, state, tmp_path):
    d = tmp_path / "imdb2"
    d.mkdir()
    basics = BASICS.split("\n")[0] + "\n" + "\n".join([
        "tt0000011\tmovie\tBob Sample Saves Christmas\tx\t0\t2010\t\\N\t95\tComedy",
        "tt0000012\tmovie\tBob Sample: Barrel of Fun Live\tx\t0\t2011\t\\N\t80\tComedy",
        "tt0000013\tmovie\tBob Sample - Live in Leeds\tx\t0\t2012\t\\N\t70\tComedy"]) + "\n"
    princ = PRINCIPALS.split("\n")[0] + "\n" + "\n".join([
        "tt0000011\t1\tnm0000100\tactor\t\\N\t[\"Santa\"]",
        "tt0000012\t1\tnm0000100\tactor\t\\N\t[\"The Landlord\"]",
        "tt0000013\t1\tnm0000100\tself\t\\N\t[\"Self\"]"]) + "\n"
    for name, body in (("title.basics.tsv.gz", basics), ("title.principals.tsv.gz", princ)):
        with gzip.open(d / name, "wt", encoding="utf-8") as f:
            f.write(body)
    state.comedians.append(comedians.new_comedian("Bob Sample", tracked=True))
    state.comedian("bob-sample")["imdb_id"] = "nm0000100"
    pipeline.run(state, config, FakeHttp({}), today=TODAY, env={"IMDB_DATA_DIR": str(d)}, sources=["imdb"])
    assert "bob-sample--live-in-leeds--2012" in state.specials                       # billed as Self
    waiting = {c["raw_title"] for c in state.candidates.values()}
    assert waiting == {"Bob Sample: Barrel of Fun Live"}                              # billed as a character
    assert not any("christmas" in s for s in state.specials)                         # a film, dropped

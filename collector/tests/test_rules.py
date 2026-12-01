"""Rules added after the first real runs: Wikipedia prose pages, YouTube noise, review checkboxes,
removals, TMDB self-credits, and the gaps report."""
from conftest import ENV, TODAY, FakeHttp, fixture_text, tmdb_movie

from specials import comedians, gaps, pipeline, review
from specials.classify import classify
from specials.ids import candidate_id
from specials.pipeline import make_context
from specials.sources.wikipedia import parse_page
from specials.sources.youtube_api import video_candidate


def test_wikipedia_prose_page():
    rows = parse_page(fixture_text("wikipedia_prose.html"), 2026)
    got = [(r["date"], r["performers"], r["title"], r["platform"], r["kind"]) for r in rows]
    assert got == [
        ("2026-01-06", ["Jane Doe"], "Example Hour", "Netflix", "special"),
        ("2026-01-09", ["Sam Rivera"], "Kitchen Table", "YouTube", "special"),
        ("2026-01-12", ["Riley Demo"], "Spoken Album", "Stand Up! Records", "audio"),
        ("2026-02-02", ["Alex Fernández"], "The Best Comedian", "Netflix", "special"),   # missing apostrophe
        ("2026-02-03", ["Ryan Sample"], "Maybe Tomorrow", "YouTube", "special"),       # no italics
        ("2026-02-04", ["D. L. Placeholder"], "Contrarian Hour", "Netflix", "special"),
    ]   # skipped: death, award, "Various comedians" compilation, tour documentary, roast, See also


def _ctx(state, config, channel=None):
    ctx = make_context(state, config, None, TODAY)
    if channel:
        ctx.trusted_channels[channel["id"]] = channel
    return ctx


def _yt(ctx, config, title, runtime, ch_id="UCx", ch_title="Somebody"):
    c = video_candidate(ctx, "youtube_feed", "VID00000001", title, "2026-02-01", ch_id, ch_title,
                        {"runtime_min": runtime})
    c["performers"] = c["performer_names"]
    return classify(c, config.scope)


def test_youtube_noise_is_dropped(state, config):
    sam = {"id": "UCsam", "name": "Sam Rivera", "kind": "comedian", "comedian_name": "Sam Rivera",
           "comedian_slug": "sam-rivera"}
    state.comedians.append(comedians.new_comedian("Sam Rivera", tracked=True))
    state.comedians.append(comedians.new_comedian("Gary Placeholder", tracked=True))
    ctx = _ctx(state, config, sam)
    own = dict(ch_id="UCsam", ch_title="Sam Rivera")
    assert _yt(ctx, config, "Sam Rivera | Kitchen Table (Full Comedy Special)", 58, **own).action == "accept"
    # podcast with a guest: no "special" in the title → dropped, not queued
    assert _yt(ctx, config, "Gary Placeholder on Fatherhood & Starting Over | Whiskey Ginger", 82, **own).action == "reject"
    assert _yt(ctx, config, "Told an old lady off #standupcomedy", 1, **own).action == "reject"
    assert _yt(ctx, config, "Best of October | Sam Rivera", 23, **own).action == "reject"
    # re-upload spam from a random channel
    spam = _yt(ctx, config, "Famous Comic Funniest Roast EVER 😂🔥 || Full Stand Up Comedy 2026", 63)
    assert spam.action == "reject"
    # a comedian uploading their own special to their own channel
    self_up = _yt(ctx, config, "Yoni Sample: Fun Age | Full Comedy Special", 65, ch_id="UCyoni", ch_title="Yoni Sample")
    assert self_up.action == "accept", self_up.reasons
    # same special from an unknown channel still gets a look
    assert _yt(ctx, config, "Yoni Sample: Fun Age | Full Comedy Special", 65).action == "review"


def test_review_checkboxes_round_trip(state, config):
    c1 = {"id": "cand_00000001", "source": "youtube_search", "title": "A", "performer_names": ["X"],
          "channel": {"id": "UCspam", "title": "Spam"}, "reasons": ["untrusted"], "url": "https://y"}
    c2 = {"id": "cand_00000002", "source": "tmdb", "title": "B", "performer_names": ["Y"],
          "match": "y--b--2026", "reasons": ["partial"]}
    c3 = {"id": "cand_00000003", "source": "tmdb", "title": "C", "performer_names": ["Z"], "reasons": []}
    state.candidates = {c["id"]: c for c in (c1, c2, c3)}
    body = review.queue_markdown(state, "me/repo")
    assert body.count("- [ ] ") == 8
    ticked = (body.replace(f"- [ ] {review.BOX_BLOCK}", f"- [x] {review.BOX_BLOCK}")
                  .replace(f"- [ ] {review.BOX_MERGE}", f"- [X] {review.BOX_MERGE}"))
    lines, seen_c3 = [], False
    for line in ticked.splitlines():           # accept only the third one
        seen_c3 = seen_c3 or "cand_00000003" in line
        if seen_c3 and line == f"- [ ] {review.BOX_ACCEPT}":
            line, seen_c3 = f"- [x] {review.BOX_ACCEPT}", False
        lines.append(line)
    decisions = sorted(review.parse_decisions("\n".join(lines)))
    assert decisions == [("cand_00000001", "block", None), ("cand_00000002", "merge", "y--b--2026"),
                         ("cand_00000003", "accept", None)]
    review.apply_decisions(state, decisions)
    assert "cand_00000001" in state.override_list("reject")
    assert state.override_list("block_channels") == ["UCspam"]
    assert ["cand_00000002", "y--b--2026"] in [list(m) for m in state.override_list("merge")]
    assert state.override_list("accept") == ["cand_00000003"]

    # A later upload from the blocked channel is rejected without asking.
    later = {"id": "cand_00000009", "source": "youtube_search", "title": "D", "performer_names": ["X"],
             "channel": {"id": "UCspam"}, "evidence": ["title_hint"], "runtime_min": 60, "ids": {}, "platforms": []}
    report = pipeline.process(state, config, [later], TODAY)
    assert "cand_00000009" not in state.candidates and report.rejected_by_rules >= 1


def test_not_a_special_issue_hides_record(state):
    state.specials["jane-doe--x--2026"] = {"id": "jane-doe--x--2026", "title": "X", "performers": ["jane-doe"],
                                           "ids": {"youtube_channel": "UCpod"}, "platforms": [], "sources": []}
    body = "### Special ID\n\njane-doe--x--2026\n\n### Also ignore its YouTube channel?\n\nYes\n\n### Notes\n\n_No response_"
    http = FakeHttp({"/repos/me/repo/issues": [{"number": 7, "url": "https://api.github.com/repos/me/repo/issues/7",
                                                "body": body}]})
    assert review.apply_removal_requests(http, "tok", "me/repo", state) == 1
    assert state.override_list("reject") == ["jane-doe--x--2026"]
    assert state.override_list("block_channels") == ["UCpod"]
    assert http.calls[-1][0] == "PATCH" and http.calls[-1][2]["state"] == "closed"


def test_tmdb_resolves_everyone_and_finds_untagged_self_credits(repo, config, state):
    for n in ("Jane Doe", "Sam Rivera", "Lee Sample"):
        state.comedians.append(comedians.new_comedian(n, tracked=True))
    people = {"Jane Doe": 11, "Sam Rivera": 12, "Lee Sample": 13}
    untagged = tmdb_movie(201, "Lee Sample: Quiet Hour", ["Lee Sample"], 62, "2026-01-20", keyword=False)
    untagged["genres"] = [{"id": 35, "name": "Comedy"}]
    doc = tmdb_movie(202, "Lee Sample Goes Home", ["Lee Sample"], 85, "2026-01-25", keyword=False)
    doc["genres"] = [{"id": 99, "name": "Documentary"}]
    routes = {
        "/3/search/keyword": {"results": [{"id": 9716, "name": "stand-up comedy"}]},
        "/3/discover/movie": {"total_pages": 1, "results": []},
        "/3/search/person": lambda p: {"results": [{"id": people[p["query"]], "name": p["query"]}]},
        "/3/person/11/movie_credits": {"cast": []},
        "/3/person/12/movie_credits": {"cast": []},
        "/3/person/13/movie_credits": {"cast": [
            {"id": 201, "character": "Self", "genre_ids": [35], "release_date": "2026-01-20"},
            {"id": 202, "character": "Himself", "genre_ids": [99], "release_date": "2026-01-25"},
            {"id": 203, "character": "Detective Ray", "genre_ids": [80], "release_date": "2026-01-25"}]},
        "/3/movie/201": untagged, "/3/movie/202": doc,
    }
    pipeline.run(state, config, FakeHttp(routes), today=TODAY, env=ENV, sources=["tmdb"], resolve_limit=1)
    assert all(state.comedian(s)["tmdb_id"] for s in ("jane-doe", "sam-rivera", "lee-sample"))  # not capped at 1
    assert "lee-sample--quiet-hour--2026" in state.specials
    assert not any("goes-home" in s for s in state.specials)     # documentary dropped


def test_gaps_explains_local_state(state, config):
    state.comedians.append(comedians.new_comedian("Jane Doe", tracked=True))
    state.specials["jane-doe--example-hour--2026"] = {"id": "jane-doe--example-hour--2026", "title": "Example Hour",
                                                      "performers": ["jane-doe"], "release_date": "2026-01-06",
                                                      "ids": {}, "platforms": []}
    state.rejected["cand_x"] = {"id": "cand_x", "source": "tmdb", "performer_names": ["Jane Doe"],
                                "title": "Short Thing", "reasons": ["runtime 15 min"]}
    out = gaps.explain(state, "Jane Doe: Example Hour")
    assert "In the database" in out and "no TMDB ID" in out
    assert "dropped by a rule" in gaps.explain(state, "Jane Doe - Short Thing")
    assert "isn't in `data/comedians.yaml`" in gaps.explain(state, "Nobody Known: Whatever")
    report = gaps.coverage(state)
    assert "No TMDB ID yet (1)" in report


def test_rejections_are_logged_but_youtube_noise_is_not(state, config):
    tm = {"id": candidate_id("tmdb:5"), "source": "tmdb", "title": "Tiny", "performer_names": ["A"],
          "runtime_min": 12, "evidence": ["keyword"], "ids": {}, "platforms": []}
    yt = {"id": candidate_id("youtube:abc"), "source": "youtube_feed", "title": "clip", "performer_names": ["A"],
          "evidence": ["short"], "ids": {}, "platforms": []}
    pipeline.process(state, config, [tm, yt], TODAY)
    assert list(state.rejected) == [tm["id"]]


def test_credit_filter_keeps_only_their_own_specials():
    from specials.sources.tmdb import credit_flags
    me = "Bob Sample"
    assert credit_flags({"title": "Bob Sample: That Ain't Right", "character": "Himself", "order": 0,
                         "genre_ids": [35]}, me) == {"named_title", "self_credit", "top_billed"}
    assert credit_flags({"title": "Zero to Sixty", "character": "Self", "order": 0, "genre_ids": [35]}, me)
    assert credit_flags({"title": "Madagascar 3: Europe's Most Wanted", "character": "Marty", "order": 1,
                         "genre_ids": [16, 35]}, me) is None                       # an acting role
    assert credit_flags({"title": "Comedy Central Roast of Somebody", "character": "Himself", "order": 4,
                         "genre_ids": [35]}, me) is None                           # someone else's show
    assert credit_flags({"title": "Dickie Roberts: Former Child Star", "character": "Sidney", "order": 0,
                         "genre_ids": [35]}, me) is None                           # top-billed, but acting


def test_add_comedians_by_hand_and_by_issue(state):
    from ruamel.yaml.comments import CommentedMap
    state.comedians.append(CommentedMap({"name": "Elon Sample"}))            # hand-edited `- name:` line
    state.comedians.append(comedians.new_comedian("Ron Example", tracked=False))  # found by a collector
    assert comedians.normalize(state) == 1
    assert state.comedian("elon-sample")["tracked"] is True
    slug, status = comedians.add(state, "Ron Example")
    assert (slug, status) == ("ron-example", "now tracked")
    assert comedians.add(state, "Christian Placeholder", youtube="https://youtube.com/@cplace",
                         tmdb="https://www.themoviedb.org/person/4242-christian")[1] == "added"
    c = state.comedian("christian-placeholder")
    assert c["youtube_handle"] == "@cplace" and c["tmdb_id"] == 4242

    body = "### Comedians\n\nAnn One\nBen Two\n- Cy Three\n\n### YouTube channel (optional)\n\n_No response_"
    http = FakeHttp({"/repos/me/repo/issues": [{"number": 9, "url": "https://api.github.com/repos/me/repo/issues/9",
                                                "body": body}]})
    assert review.apply_add_requests(http, "tok", "me/repo", state) == 3
    assert all(state.comedian(s)["tracked"] for s in ("ann-one", "ben-two", "cy-three"))
    assert http.calls[-1][2]["state"] == "closed"


def test_new_comedians_get_their_whole_career_checked(repo, config, state):
    state.comedians.append(comedians.new_comedian("Bob Sample", tracked=True))
    state.comedian("bob-sample")["tmdb_id"] = 31
    old = tmdb_movie(301, "Bob Sample: That Ain't Right", ["Bob Sample"], 59, "2007-08-01", keyword=False)
    old["genres"] = [{"id": 35, "name": "Comedy"}]
    routes = {
        "/3/search/keyword": {"results": [{"id": 9716, "name": "stand-up comedy"}]},
        "/3/discover/movie": {"total_pages": 1, "results": []},
        "/3/person/31/movie_credits": {"cast": [
            {"id": 301, "title": "Bob Sample: That Ain't Right", "character": "Himself", "order": 0,
             "genre_ids": [35], "release_date": "2007-08-01"}]},
        "/3/movie/301": old,
    }
    pipeline.run(state, config, FakeHttp(routes), today=TODAY, env=ENV, sources=["tmdb"])
    assert "bob-sample--that-aint-right--2007" in state.specials        # 19 years before the 60-day window
    assert state.comedian("bob-sample")["tmdb_history_checked"] == TODAY.isoformat()
    # The next night only looks at recent credits again.
    assert pipeline.history_due(state, config, TODAY) == set()


def _tmdb_base():
    return {"/3/search/keyword": {"results": [{"id": 9716, "name": "stand-up comedy"}]},
            "/3/discover/movie": {"total_pages": 1, "results": []}}


def test_wrong_same_name_person_still_finds_named_special(repo, config, state):
    """The 'Ron Taylor: Avalanche' case: list points at an actor with the same name."""
    state.comedians.append(comedians.new_comedian("Ron Sample", tracked=True))
    state.comedian("ron-sample")["tmdb_id"] = 500                 # the wrong Ron Sample
    special = tmdb_movie(401, "Ron Sample: Avalanche", ["Ron Sample"], 63, "2024-06-04", keyword=False)
    special["genres"] = [{"id": 35, "name": "Comedy"}]
    routes = _tmdb_base() | {
        "/3/person/500/movie_credits": {"cast": [{"id": 999, "title": "Cop Drama", "character": "Officer",
                                                  "order": 3, "genre_ids": [80]}]},
        "/3/search/movie": lambda p: {"total_pages": 1, "results": [
            {"id": 401, "title": "Ron Sample: Avalanche"}, {"id": 402, "title": "Avalanche Rescue"}]},
        "/3/movie/401": special,
    }
    pipeline.run(state, config, FakeHttp(routes), today=TODAY, env=ENV, sources=["tmdb"])
    assert "ron-sample--avalanche--2024" in state.specials


def test_same_name_people_are_told_apart_by_their_credits(state, config):
    from specials.sources.tmdb import find_person
    routes = {
        "/3/search/person": {"results": [{"id": 1, "name": "Ron Sample", "popularity": 30},
                                         {"id": 2, "name": "Ron Sample", "popularity": 1}]},
        "/3/person/1/movie_credits": {"cast": [{"title": "Big Action Film", "character": "Sgt. Kane", "order": 0,
                                                "genre_ids": [28]}]},
        "/3/person/2/movie_credits": {"cast": [{"title": "Ron Sample: Avalanche", "character": "Himself",
                                                "order": 0, "genre_ids": [35]}]},
    }
    ctx = make_context(state, config, FakeHttp(routes), TODAY, env=ENV)
    assert find_person(ctx, "Ron Sample") == (2, None)            # not the more popular actor


def test_untracked_performer_special_filed_as_documentary(repo, config, state):
    """The 'D.L. Hughley: Clear' case: not tracked, untagged, filed as a documentary, pre-2015."""
    state.comedians.append(comedians.new_comedian("D. L. Sample", tracked=False))
    state.specials["d-l-sample--contrarian--2018"] = {
        "id": "d-l-sample--contrarian--2018", "title": "Contrarian", "performers": ["d-l-sample"],
        "release_date": "2018-09-18", "ids": {"tmdb": None}, "platforms": [], "sources": []}
    clear = tmdb_movie(501, "D.L. Sample: Clear", ["D.L. Sample"], 59, "2014-04-01", keyword=False)
    clear["genres"] = [{"id": 99, "name": "Documentary"}]
    routes = _tmdb_base() | {
        "/3/search/movie": {"total_pages": 1, "results": [{"id": 501, "title": "D.L. Sample: Clear"}]},
        "/3/movie/501": clear,
    }
    pipeline.run(state, config, FakeHttp(routes), today=TODAY, env=ENV, sources=["tmdb"])
    assert "d-l-sample--clear--2014" in state.specials
    assert state.comedian("d-l-sample")["tmdb_title_search_checked"] == TODAY.isoformat()


def test_gaps_names_the_wrong_person(state):
    state.comedians.append(comedians.new_comedian("Ron Sample", tracked=True))
    state.comedian("ron-sample")["tmdb_id"] = 500
    movie = {"id": 401, "title": "Ron Sample: Avalanche", "runtime": 63, "release_date": "2024-06-04",
             "keywords": {"keywords": []}, "credits": {"cast": [{"id": 777, "name": "Ron Sample"}]}, "genres": []}
    http = FakeHttp({"/3/search/movie": {"results": [{"id": 401, "title": "Ron Sample: Avalanche"}]},
                     "/3/movie/401": movie})
    out = gaps.explain(state, "Ron Sample: Avalanche", http, ENV)
    assert "different Ron Sample (person 777)" in out and "tmdb_id: 777" in out

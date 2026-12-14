"""analytics report: Markdown from the store, read-only, with the sentence on screen at each drop."""

import json

import psycopg
import pytest
from psycopg.types.json import Jsonb

from metatube_helper import cli
from metatube_helper.config import Config, save_config
from metatube_helper.store.analytics import cut_length, drops, mmss, sentence_at
from store_seed import seed_walker_run
from test_store_mode import R1, row, source

TIMELINE = {"scenes": [
    {"sentences": [{"start": 0.0, "duration": 30.0, "text": "Welcome."}]},
    {"sentences": [{"start": 30.0, "duration": 30.0, "text": "Then we run the first job."},
                   {"start": 60.0, "duration": 40.0, "text": "That is all."}]}]}


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_drops_largest_first():
    got = drops([[0.0, 1.0, 0], [0.01, 0.6, 0], [0.02, 0.55, 0], [0.03, 0.2, 0]])
    assert got == [(0.01, pytest.approx(0.4)), (0.03, pytest.approx(0.35)), (0.02, pytest.approx(0.05))]
    assert [r for r, _ in drops([[0, 1, 0], [0.1, 0.5, 0], [0.2, 0.5, 0], [0.3, 0.0, 0]])] == [0.1, 0.3]
    assert drops([[0, 0.5, 0], [0.1, 0.6, 0]]) == []


def test_drops_ties_by_earlier_ratio():
    assert drops([[0, 1, 0], [0.1, 0.9, 0], [0.2, 0.8, 0], [0.3, 0.7, 0]], n=2) == [
        (0.1, pytest.approx(0.1)), (0.2, pytest.approx(0.1))]


def test_sentence_at():
    assert sentence_at(TIMELINE, 0.0) == "Welcome."
    assert sentence_at(TIMELINE, 29.999) == "Welcome."
    assert sentence_at(TIMELINE, 30.0) == "Then we run the first job."  # start inclusive, end exclusive
    assert sentence_at(TIMELINE, 100.0) is None
    assert cut_length(TIMELINE) == 100.0 and mmss(42.4) == "0:42" and mmss(125) == "2:05"
    assert cut_length({**TIMELINE, "total": 112.5}) == 112.5  # the timeline's own total wins (a CTA card after)
    assert cut_length({**TIMELINE, "total": "x"}) == 100.0


def test_sentence_at_other_shape_is_none():
    assert sentence_at({"x": 1}, 3.0) is None
    assert sentence_at({"scenes": [{"sentences": [{"start": "a"}]}]}, 3.0) is None


def curve(drop_at: float, fall: float) -> list[list[float]]:
    pts, level = [], 0.9
    for i in range(1, 101):
        ratio = round(i / 100, 2)
        if ratio == drop_at:
            level -= fall
        elif ratio in (0.7, 0.9):
            level -= 0.05
        pts.append([ratio, round(level, 4), 0.5])
    return pts


@pytest.fixture
def env(configured_store, tmp_path):
    save_config(Config(channel_id="UCa"))
    configured_store.src = source(tmp_path)
    seed_walker_run(configured_store.db_url, "myrepo", "cube-gs", "ep1", "en", R1, timeline=TIMELINE,
                    shorts=[{"number": 1, "title": "s", "from_s": 30.0, "to_s": 60.0}])
    row(configured_store.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "Episode one"})
    row(configured_store.db_url, "UCa", "ep1", "en", R1, video_id="shoDEF12345", short=1,
        sidecar={"title": "Short one"})
    with psycopg.connect(configured_store.db_url, autocommit=True) as c:
        for vid, at in (("abcDEF12345", 0.42), ("shoDEF12345", 0.5)):
            c.execute("INSERT INTO metatube.publication_daily (platform, post_id, day, views, minutes) VALUES "
                      "('youtube', %s, '2026-12-09', 30, 30), ('youtube', %s, '2026-12-10', 10, 10)", (vid, vid))
            c.execute("INSERT INTO metatube.publication_retention (platform, post_id, views_at_fetch, points) "
                      "VALUES ('youtube', %s, 40, %s)", (vid, Jsonb(curve(at, 0.35))))
        c.execute("INSERT INTO metatube.publication_traffic (platform, post_id, source, views, start_day, end_day) "
                  "VALUES ('youtube', 'abcDEF12345', 'YT_SEARCH', 25, '2026-12-01', '2026-12-11'), "
                  "('youtube', 'abcDEF12345', 'SUGGESTED', 15, '2026-12-01', '2026-12-11'), "
                  "('x', 'abcDEF12345', 'OTHER', 99, '2026-12-01', '2026-12-11')")  # another platform's post
    return configured_store


@pytest.mark.docker
def test_report_markdown_for_episode_and_short(env, capsys):
    code, out = run(capsys, "analytics", "report", str(env.src))
    md = out["markdown"]
    assert code == 0 and "## Episode one (abcDEF12345)" in md and "## Short one (shoDEF12345)" in md
    episode, short = md.split("## Short one")
    assert "- Views (since 2026-12-09): 40" in episode and "- Average view duration: 1:00" in episode
    assert "- Traffic sources: YT_SEARCH 25, SUGGESTED 15" in episode
    assert 'at approx. 0:42 (-35%): "Then we run the first job."' in episode
    assert 'at approx. 1:10 (-5%): "That is all."' in episode
    assert 'at approx. 0:45 (-35%): "Then we run the first job."' in short


@pytest.mark.docker
def test_report_without_timeline_or_fetch(env, capsys):
    row(env.db_url, "UCa", "ep2", "en", "", video_id="ep2DEF12345", sidecar={"title": "Two"})
    md = run(capsys, "analytics", "report", str(env.src))[1]["markdown"]
    assert "## Two (ep2DEF12345)\n\nNo analytics fetched yet" in md
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("INSERT INTO metatube.publication_daily (platform, post_id, day, views) VALUES "
                  "('youtube', 'ep2DEF12345', '2026-12-09', 5)")
        c.execute("INSERT INTO metatube.publication_retention (platform, post_id, points) VALUES "
                  "('youtube', 'ep2DEF12345', %s)", (Jsonb(curve(0.42, 0.35)),))
    md = run(capsys, "analytics", "report", str(env.src))[1]["markdown"]
    assert "at 42% of the video (-35%): sentence unknown" in md.split("## Two")[1]


@pytest.mark.docker
def test_report_of_other_channel(env, capsys):
    code, out = run(capsys, "analytics", "report", str(env.src), "--channel", "UCb")
    assert code == 0 and "No videos with an id on this channel." in out["markdown"]


@pytest.mark.docker
def test_report_never_calls_ytstudio(env, capsys):
    # the conftest guard fails any ytstudio call: the report reads the store only
    assert run(capsys, "analytics", "report", str(env.src))[0] == 0


@pytest.mark.docker
def test_report_needs_a_channel_and_never_asks_youtube(env, capsys):
    save_config(Config())  # no channel_id
    code, out = run(capsys, "analytics", "report", str(env.src))
    assert code == 1 and "--channel" in out["error"] and "channel_id" in out["error"]
    code, out = run(capsys, "analytics", "report", str(env.src), "--channel", "UCa", "--profile", "other")
    assert code == 0 and "## Episode one" in out["markdown"]  # another profile: still no YouTube call

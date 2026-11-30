from metatube_helper.episodes import EpisodeState
from metatube_helper.manifest import PlaylistRecord
from pathlib import Path

from metatube_helper.playlists import (
    episode_videos,
    flag_items,
    insert_position,
    lint_playlist,
    live_shorts,
    pending,
    plan_adds,
    same_title,
    shorts_text,
)
from metatube_helper.walker import ShortVideo
from metatube_helper.ytstudio import PlaylistItem


def items(*vids):
    return [PlaylistItem(v, f"title {v}", i) for i, v in enumerate(vids)]


def state(key, position, status="live", video_id=None):
    return EpisodeState(key, position, status, None, None, video_id, [], None, [])


def test_insert_position():
    order = ["a", "b", "c"]
    assert insert_position(order, "b", items("a", "x", "c")) == 2
    assert insert_position(order, "b", []) == 0
    assert insert_position(order, "a", items("c")) == 0
    assert insert_position(order, "c", items("a", "b")) == 2
    assert insert_position(order, "b", items("a")) == 1


def test_plan_adds_skips_present_and_orders():
    states = [state("ep1", 1, video_id="a"), state("ep2", 2, video_id="b"),
              state("ep3", 3, status="not_rendered"), state("ep4", 4, video_id="d"),
              state("ep5", 5, status="live_run_missing", video_id="e")]
    plan = plan_adds(episode_videos(states), {"b"}, items("b"))
    # a goes before b; d and e go after b, each position counting the adds before it
    assert plan == [("ep1", "a", 0), ("ep4", "d", 2), ("ep5", "e", 3)]


def test_plan_adds_does_not_readd_what_owner_removed():
    plan = plan_adds([("ep1", "a"), ("ep2", "b")], {"a"}, [])
    assert plan == [("ep2", "b", 0)]


def test_episode_videos_skips_disagreement():
    assert episode_videos([state("ep1", 1, status="disagreement", video_id="a")]) == []


def short(number, video_id, sidecar=True, missing=False):
    return ShortVideo("r1", Path("."), Path(f"s{number}.mp4"), None, Path(f"s{number}.yaml") if sidecar else None,
                      video_id, 0.0, number=number, missing=missing)


def test_live_shorts_order_and_filter():
    ep1, ep2 = state("ep1", 1, video_id="a"), state("ep2", 2, status="disagreement", video_id="b")
    ep1.shorts = [short(2, "b2"), short(1, "b1", missing=True)]
    ep2.shorts = [short(1, None), short(3, "c3", sidecar=False), short(2, "c2")]
    assert live_shorts([ep1, ep2]) == [("ep1#short1", 1, "b1"), ("ep1#short2", 2, "b2"), ("ep2#short2", 2, "c2")]


def test_pending_keeps_order_and_skips_added():
    assert pending([("k1", "a"), ("k2", "b"), ("k3", "c")], ["b"]) == [("k1", "a"), ("k3", "c")]


def test_shorts_text_plain():
    t, d, p = shorts_text(PlaylistRecord("Cube GS", "What it covers.", "unlisted"))
    assert t == "Cube GS · Shorts" and p == "unlisted"
    assert d == 'Short clips from Cube GS. The full episodes are in the playlist "Cube GS".\n\nWhat it covers.'


def test_shorts_text_long_title_keeps_suffix():
    t, _, _ = shorts_text(PlaylistRecord("word " * 40, "", "public"))
    assert len(t) <= 150 and t.endswith("… · Shorts") and lint_playlist(t, "", "public") == []


def test_shorts_text_long_description_is_cut():
    assert len(shorts_text(PlaylistRecord("T", "x" * 6000, "public"))[1]) == 5000


def test_same_title():
    assert same_title(" Cube-GS ", "cube-gs") and not same_title("cube-gs · Shorts", "cube-gs")


def test_flag_items():
    its = [PlaylistItem("a", "Cube GS: install", 0),   # known id, carries the title: fine
           PlaylistItem("z", "Cube GS: part 9", 1),    # unknown id, even with the title: flagged
           PlaylistItem("b", "Install the solver", 2),  # known id, title lacks the series title: flagged
           PlaylistItem("y", "Cooking pasta", 3)]
    flagged = flag_items(its, {"a", "b"}, "cube gs")
    assert [i.video_id for i in flagged] == ["z", "b", "y"]


def test_lint_playlist():
    assert lint_playlist("Cube GS", "A series.", "public") == []
    errors = lint_playlist("", "x" * 5001, "secret")
    assert len(errors) == 3
    assert lint_playlist("t" * 151, "", "private")
    assert lint_playlist("a <b>", "", "unlisted")
    assert lint_playlist("ok", "has > sign", "unlisted")
    assert lint_playlist("   ", "", "public")

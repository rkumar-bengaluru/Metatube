from datetime import UTC, datetime
from pathlib import Path

import pytest

from metatube_helper import platforms, ytstudio
from metatube_helper.platforms import Metadata, youtube
from metatube_helper.sidecars import load_sidecar
from metatube_helper.store.source import sidecar_json

EXAMPLES = Path(__file__).resolve().parents[4] / "examples"
NOW = datetime(2026, 12, 14, tzinfo=UTC)


def example_sidecars():
    flat = [p for p in EXAMPLES.glob("*/*.yaml") if p.parent.name in ("single-video", "series")]
    return sorted(flat) + sorted((EXAMPLES / "walker-series").glob("_home/*/series/*/*/video/*/*.yaml"))


def test_split_moves_text_and_tags_and_drops_video_id():
    m = youtube.split({"title": "T", "description": "D", "tags": ["a", "b"], "privacy": "public",
                       "category_id": "28", "video_id": "abc", "uploaded_at": "2026-12-11T10:00:00+05:30"})
    assert m == Metadata("T", "D", ["a", "b"], {"privacy": "public", "category_id": "28",
                                                "uploaded_at": "2026-12-11T10:00:00+05:30"})


def test_join_round_trips_every_example_sidecar():
    sidecars = example_sidecars()
    assert sidecars
    for path in sidecars:
        want = sidecar_json(load_sidecar(path))
        got = youtube.join(youtube.split(want), want.get("video_id"))
        if want.get("video_id") is None:
            want.pop("video_id", None)
        assert got == want, path


def test_empty_sidecar_round_trips():
    assert youtube.join(youtube.split({}), "vid") == {"video_id": "vid"}


def test_wrong_types_stay_in_platform_meta():
    m = youtube.split({"title": 7, "tags": "a,b"})
    assert m.title is None and m.tags is None
    assert m.platform_meta == {"title": 7, "tags": "a,b"} and youtube.join(m, None) == {"title": 7, "tags": "a,b"}


def test_same_metadata_ignores_video_id():
    assert youtube.same_metadata({"title": "T", "video_id": None}, {"title": "T", "video_id": "x"})


def test_status_rule():
    assert youtube.status_of(None, {"publish_at": "2027-01-01T00:00:00+00:00"}, NOW) == "draft"
    assert youtube.status_of("v", {"publish_at": "2027-01-01T00:00:00+00:00"}, NOW) == "scheduled"
    assert youtube.status_of("v", {"publish_at": "2026-01-01T00:00:00+00:00"}, NOW) == "live"
    assert youtube.status_of("v", {}, NOW) == "live"


def test_offset_time_reads_only_explicit_offsets():
    assert [youtube.offset_time(c) is not None for c in youtube.TIME_CASES] == \
        [False, True, True, True, False, False, False, False, False, False, False, False]


def test_posted_at_of_uses_the_same_rule():
    assert youtube.posted_at_of({"uploaded_at": "2026-12-11"}) is None
    assert youtube.posted_at_of({"uploaded_at": "2026-12-11T10:00:00+05:30"}) is not None


def test_url_of():
    assert youtube.url_of("abc") == "https://www.youtube.com/watch?v=abc"


def test_get_unknown_platform():
    with pytest.raises(ValueError, match="no adapter for platform myspace"):
        platforms.get("myspace")
    assert platforms.get("youtube").NAME == "youtube"


def test_post_gone_maps_video_exists(monkeypatch):
    for exists, gone in [(False, True), (True, False), (None, None)]:
        monkeypatch.setattr(ytstudio, "video_exists", lambda vid, profile, e=exists: e)
        assert youtube.post_gone("v", "p") is gone


def test_offset_time_rejects_non_ascii_digits():
    assert youtube.offset_time("2027-01-01T00:00:00+00:00") is not None
    assert youtube.offset_time("٢٠٢٧-01-01T00:00:00+00:00") is None


def test_posted_sidecar_round_trips():
    sidecar = {"title": "T", "publish_at": "2027-01-01T00:00:00+00:00", "video_id": "abc",
               "uploaded_at": "2026-12-11T10:00:00+05:30"}
    assert youtube.join(youtube.split(sidecar), "abc") == sidecar

"""The Shorts playlist in walker-status and quota (spec 2026-11-29)."""

import pytest
from test_cli import run
from test_cli_shorts_playlist import TITLE, _shorts_record, _shorts_series

from metatube_helper.manifest import EpisodeRecord, load_manifest, save_manifest


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("METATUBE_CONFIG", str(tmp_path / "cfg" / "config.yaml"))


def keys(pending):
    return [(p["key"], p["short_number"], p["video_id"]) for p in pending]


def test_walker_status_reports_shorts_playlist(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    code, out = run(capsys, "walker-status", str(s))
    assert code == 0
    assert out["shorts_playlist"] is None
    assert out["shorts_playlist_suggested"]["title"] == TITLE
    assert out["shorts_playlist_suggested"]["privacy"] == "public"
    assert keys(out["shorts_playlist_pending"]) == [
        ("ep1#short1", 1, "shortep1n1a"), ("ep1#short2", 2, "shortep1n2a"), ("ep2#short1", 1, "shortep2n1a")]


def test_walker_status_pending_skips_added_and_keeps_disagreement(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record(id="PLs", added=["shortep1n1a", "shortep2n1a"]))
    m = load_manifest(s)
    m.episodes["ep1"] = EpisodeRecord(video_id="zzzzzzzzzzz")  # ep1 disagrees: its Short is still pending
    save_manifest(s, m)
    _, out = run(capsys, "walker-status", str(s))
    assert out["shorts_playlist"]["id"] == "PLs"
    assert keys(out["shorts_playlist_pending"]) == [("ep1#short2", 2, "shortep1n2a")]


def test_walker_status_without_series_playlist(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    m = load_manifest(s)
    m.playlist = None
    save_manifest(s, m)
    _, out = run(capsys, "walker-status", str(s))
    assert out["shorts_playlist_suggested"] is None and len(out["shorts_playlist_pending"]) == 3


def test_quota_counts_shorts_playlist(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    code, out = run(capsys, "quota", str(s), "--mode", "update")
    assert code == 0 and out["shorts_playlist_creates"] == 1 and out["shorts_playlist_adds"] == 3
    # 2 episode updates + 3 Short updates + 0 series create (id PL1) + 2 episode adds + 1 Shorts create + 3 adds
    assert out["estimated_units"] == (2 + 3 + 0 + 2 + 1 + 3) * 50


def test_quota_shorts_playlist_skips_added_and_upload_mode(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record(id="PLs", added=["shortep1n1a"]))
    _, out = run(capsys, "quota", str(s), "--mode", "update")
    assert out["shorts_playlist_creates"] == 0 and out["shorts_playlist_adds"] == 2
    _, out = run(capsys, "quota", str(s), "--mode", "upload")
    assert out["shorts_playlist_creates"] == 0 and out["shorts_playlist_adds"] == 0

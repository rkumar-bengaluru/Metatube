"""The Shorts playlist: --shorts on playlist-draft, playlist and playlist-adopt (spec 2026-11-29)."""

import pytest
from test_cli import SIDECAR, FakeYt, _playlist_series, run, write, write_p

from metatube_helper import cli
from metatube_helper.manifest import (
    EpisodeRecord,
    PlaylistRecord,
    load_manifest,
    save_manifest,
)
from metatube_helper.ytstudio import PlaylistInfo, PlaylistItem

TITLE = "cube-gs · Shorts"
SHORT_IDS = {("ep1", 1): "shortep1n1a", ("ep1", 2): "shortep1n2a", ("ep2", 1): "shortep2n1a"}


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("METATUBE_CONFIG", str(tmp_path / "cfg" / "config.yaml"))


def _shorts_series(tmp_path, monkeypatch, short_ids=SHORT_IDS, series_id="PL1", shorts=None):
    """A two-episode series with its playlist recorded (id `series_id`), each episode's run with Shorts."""
    s = _playlist_series(tmp_path, monkeypatch, playlist_id=series_id)
    home = tmp_path / "wh" / "myrepo" / "series" / "cube-gs"
    for (ep, k), vid in short_ids.items():
        name = f"cube-gs-{ep}-short" + ("" if k == 1 else f"-{k}")
        d = home / ep / "video" / "20261027-100000" / "shorts"
        write_p(d / f"{name}.mp4")
        write_p(d / f"{name}.yaml", SIDECAR + (f"video_id: {vid}\n" if vid else ""))
    if shorts is not None:
        m = load_manifest(s)
        m.shorts_playlist = shorts
        save_manifest(s, m)
    return s


def _shorts_record(**kw):
    return PlaylistRecord(TITLE, "Short clips.", "public", **kw)


def _no_channel(monkeypatch, yt=None):
    yt = yt or FakeYt(created="✓ Created: x (PLshorts)\n")
    monkeypatch.setattr(cli, "run_ytstudio", yt)
    monkeypatch.setattr(cli, "list_playlists", lambda profile: [])
    return yt


# playlist-draft --shorts

def test_playlist_draft_shorts_derived(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    code, out = run(capsys, "playlist-draft", str(s), "--shorts")
    assert code == 0, out
    spl = load_manifest(s).shorts_playlist
    assert (spl.title, spl.privacy, spl.id) == (TITLE, "public", None)
    assert spl.description.startswith('Short clips from cube-gs. The full episodes are in the playlist "cube-gs".')
    assert load_manifest(s).playlist.title == "cube-gs"


def test_playlist_draft_shorts_from_draft_and_keeps_id(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record(id="PLs", added=["shortep1n1a"]))
    write(tmp_path, "d.yaml", 'title: "Cube clips"\ndescription: "Clips."\nprivacy: unlisted\n')
    code, out = run(capsys, "playlist-draft", str(s), "--shorts", "--from", str(tmp_path / "d.yaml"))
    assert code == 0, out
    spl = load_manifest(s).shorts_playlist
    assert (spl.title, spl.privacy, spl.id, spl.added) == ("Cube clips", "unlisted", "PLs", ["shortep1n1a"])


def test_playlist_draft_shorts_needs_series_playlist(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    m = load_manifest(s)
    m.playlist = None
    save_manifest(s, m)
    code, out = run(capsys, "playlist-draft", str(s), "--shorts")
    assert code == 1 and out["error"] == "draft the series playlist first"
    assert load_manifest(s).shorts_playlist is None


def test_playlist_draft_shorts_refuses_series_title(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    write(tmp_path, "d.yaml", 'title: " CUBE-GS "\ndescription: "x"\nprivacy: public\n')
    code, out = run(capsys, "playlist-draft", str(s), "--shorts", "--from", str(tmp_path / "d.yaml"))
    assert code == 1 and "series playlist" in out["error"]
    assert load_manifest(s).shorts_playlist is None


def test_playlist_draft_needs_from_without_shorts(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    code, out = run(capsys, "playlist-draft", str(s))
    assert code == 1 and "--from" in out["error"]


# playlist --shorts

def test_playlist_shorts_requires_draft(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch)
    code, out = run(capsys, "playlist", str(s), "--shorts")
    assert code == 1 and out["error"] == "no Shorts playlist draft; run playlist-draft --shorts"


def test_playlist_shorts_waits_for_series_playlist_id(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, series_id=None, shorts=_shorts_record())
    yt = _no_channel(monkeypatch)
    code, out = run(capsys, "playlist", str(s), "--shorts", "--execute")
    assert code == 1 and out["error"] == "create the series playlist first" and yt.calls == []


def test_playlist_shorts_dry_run(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record())
    before = (s / "metatube.yaml").read_bytes()
    yt = _no_channel(monkeypatch)
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [])
    code, out = run(capsys, "playlist", str(s), "--shorts")
    assert code == 0, out
    assert yt.calls == [] and (s / "metatube.yaml").read_bytes() == before
    assert (out["create"]["title"], out["create"]["description"], out["create"]["privacy"]) == (
        TITLE, "Short clips.", "public")
    assert out["create"]["argv"][:4] == ["ytstudio", "playlists", "create", "--title"]
    assert [(a["episode"], a["short_number"], a["video_id"], a["position"]) for a in out["adds"]] == [
        ("ep1#short1", 1, "shortep1n1a", 0), ("ep1#short2", 2, "shortep1n2a", 1), ("ep2#short1", 1, "shortep2n1a", 2)]


def test_series_playlist_dry_run_create_carries_its_text(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, series_id=None)
    _no_channel(monkeypatch)
    code, out = run(capsys, "playlist", str(s))
    assert code == 0 and out["create"]["title"] == "cube-gs"
    assert [a["episode"] for a in out["adds"]] == ["ep1", "ep2"]


def test_playlist_shorts_execute_records_id_then_adds(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record())
    ids_at_add = []
    yt = _no_channel(monkeypatch, FakeYt(created="✓ Created: x (PLshorts)\n",
                                         on_add=lambda a: ids_at_add.append(load_manifest(s).shorts_playlist.id)))
    after = [PlaylistItem(v, "s", i) for i, v in enumerate(["shortep1n1a", "shortep1n2a", "shortep2n1a"])]
    reads = iter([[], after])
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: next(reads))
    code, out = run(capsys, "playlist", str(s), "--shorts", "--execute")
    assert code == 0, out
    assert yt.calls[0][:2] == ["playlists", "create"] and yt.calls[0][2:4] == ["--title", TITLE]
    assert yt.calls[1] == ["playlists", "add", "PLshorts", "--video", "shortep1n1a", "--position", "0", "--execute"]
    assert ids_at_add == ["PLshorts"] * 3
    m = load_manifest(s)
    assert m.shorts_playlist.id == "PLshorts"
    assert m.shorts_playlist.added == ["shortep1n1a", "shortep1n2a", "shortep2n1a"]
    assert m.playlist.id == "PL1" and m.playlist.added == []


def test_playlist_shorts_does_not_readd_removed(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record(id="PLs", added=["shortep1n1a"]))
    _no_channel(monkeypatch)
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [])
    code, out = run(capsys, "playlist", str(s), "--shorts")
    assert code == 0 and [a["video_id"] for a in out["adds"]] == ["shortep1n2a", "shortep2n1a"]
    assert out["create"] is None


def test_playlist_shorts_nothing_live(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, short_ids={("ep1", 1): None}, shorts=_shorts_record())
    yt = _no_channel(monkeypatch)
    code, out = run(capsys, "playlist", str(s), "--shorts", "--execute")
    assert code == 0 and out["adds"] == [] and out["create"] is None and yt.calls == []
    assert load_manifest(s).shorts_playlist.id is None


def test_playlist_shorts_collision_flags_by_id_only(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record())
    yt = _no_channel(monkeypatch)
    monkeypatch.setattr(cli, "list_playlists", lambda profile: [PlaylistInfo("PLold", TITLE.upper(), 2, "public")])
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [
        PlaylistItem("shortep1n1a", "A clip with no series name", 0), PlaylistItem("zzzzzzzzzzz", "Pasta", 1)])
    code, out = run(capsys, "playlist", str(s), "--shorts", "--execute")
    assert code == 1 and yt.calls == []
    [c] = out["collision"]
    assert [f["video_id"] for f in c["flagged"]] == ["zzzzzzzzzzz"]


def test_playlist_shorts_refuses_on_disagreement(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record(id="PLs"))
    m = load_manifest(s)
    m.episodes["ep1"] = EpisodeRecord(video_id="zzzzzzzzzzz")
    save_manifest(s, m)
    yt = _no_channel(monkeypatch)
    code, out = run(capsys, "playlist", str(s), "--shorts", "--execute")
    assert code == 1 and out["disagreements"][0]["episode"] == "ep1" and yt.calls == []


# playlist-adopt --shorts

def test_playlist_adopt_shorts_records_short_ids(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record())
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [
        PlaylistItem("shortep1n2a", "clip", 0), PlaylistItem("abcdefghijk", "an episode", 1)])
    code, out = run(capsys, "playlist-adopt", str(s), "PLold", "--shorts", "--confirm")
    assert code == 0 and out["adopted"] is True
    m = load_manifest(s)
    assert m.shorts_playlist.id == "PLold" and m.shorts_playlist.added == ["shortep1n2a"]
    assert m.playlist.id == "PL1"
    assert [f["video_id"] for f in out["flagged"]] == ["abcdefghijk"]


def test_playlist_adopt_refuses_the_other_playlists_id(tmp_path, capsys, monkeypatch):
    s = _shorts_series(tmp_path, monkeypatch, series_id="PL1", shorts=_shorts_record())
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [])
    code, out = run(capsys, "playlist-adopt", str(s), "PL1", "--shorts", "--confirm")
    assert code == 1 and "series playlist" in out["error"]
    m = load_manifest(s)
    m.playlist.id, m.shorts_playlist.id = None, "PLs"
    save_manifest(s, m)
    code, out = run(capsys, "playlist-adopt", str(s), "PLs", "--confirm")
    assert code == 1 and "Shorts playlist" in out["error"]


def test_playlist_shorts_execute_records_shorts_already_in_it(tmp_path, capsys, monkeypatch):
    # an add that timed out but went through (or a Short added by hand): it is in the playlist, not in `added`
    s = _shorts_series(tmp_path, monkeypatch, shorts=_shorts_record(id="PLs", added=["shortep1n1a"]))
    yt = _no_channel(monkeypatch)
    there = [PlaylistItem(v, "s", i) for i, v in enumerate(["shortep1n1a", "shortep1n2a", "shortep2n1a"])]
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: there)
    code, out = run(capsys, "playlist", str(s), "--shorts", "--execute")
    assert code == 0 and out["adds"] == [] and yt.calls == []
    assert load_manifest(s).shorts_playlist.added == ["shortep1n1a", "shortep1n2a", "shortep2n1a"]
    _, status = run(capsys, "walker-status", str(s))
    assert status["shorts_playlist_pending"] == []

"""Series and Shorts playlists in store mode: collections of the profile's live channel, exported after a save."""

import json

import psycopg
import pytest
from ruamel.yaml import YAML

from metatube_helper import channel, cli, ytstudio
from metatube_helper.config import Config, save_config
from metatube_helper.ytstudio import PlaylistItem, RunResult
from test_store_mode import R1, SIDECAR, local_run, row, source, write_p

pytestmark = pytest.mark.docker
DRAFT = 'title: "cube-gs"\ndescription: "What the series covers."\nprivacy: public\n'
IDS = {"ep1": "abcdefghijk", "ep2": "lmnopqrstuv"}


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


class FakeYt:
    def __init__(self, on_add=None, add_out="Done: 1 added, 0 failed\n"):
        self.calls, self.on_add, self.add_out = [], on_add, add_out

    def __call__(self, args, profile=None):
        self.calls.append(args)
        if args[:2] == ["playlists", "add"] and self.on_add:
            self.on_add(args)
        out = "✓ Created: cube-gs (PLnew_1)\n" if args[:2] == ["playlists", "create"] else self.add_out
        return RunResult(["ytstudio", *args], 0, out, "")


@pytest.fixture
def env(configured_store, tmp_path, monkeypatch):
    """A store-mode series whose two episodes are live on UCa; the default profile is logged in to UCa."""
    channels = {"default": ("UCa", "A")}

    def fake(script, args, profile=None):
        cid, title = channels[profile]
        return RunResult([script], 0, json.dumps({"channel_id": cid, "title": title}), "")

    monkeypatch.setattr(ytstudio, "run_ytstudio_python", fake)
    save_config(Config(channel_id="UCa"))
    s = source(tmp_path)
    for ep, vid in IDS.items():
        local_run(tmp_path, ep, "en", R1, sidecar=SIDECAR + f"video_id: {vid}\n")
        row(configured_store.db_url, "UCa", ep, "en", R1, video_id=vid,
            sidecar={"title": "Café — intro", "category_id": "28", "video_id": vid})
    configured_store.src, configured_store.channels = s, channels
    configured_store.draft = write_p(tmp_path / "draft.yaml", DRAFT)
    configured_store.yt = FakeYt()
    monkeypatch.setattr(cli, "run_ytstudio", configured_store.yt)
    monkeypatch.setattr(cli, "list_playlists", lambda profile: [])
    return configured_store


def playlists(db_url):
    with psycopg.connect(db_url, autocommit=True) as c:
        return {(r[0], r[1]): r[2:] for r in c.execute(
            "SELECT d.account_id, c.kind, c.platform_id, c.title, c.platform_meta->>'privacy', c.added "
            "FROM metatube.collection c JOIN metatube.destination d ON d.id = c.destination_id")}


def exported(src):
    return YAML(typ="safe").load((src / "metatube.yaml").read_text(encoding="utf-8"))


def test_playlist_draft_writes_row_and_export(env, capsys):
    code, out = run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    assert code == 0 and out["export"].endswith("metatube.yaml")
    assert playlists(env.db_url) == {("UCa", "episodes"): (None, "cube-gs", "public", [])}
    raw = exported(env.src)
    assert raw["channel"] == "UCa" and raw["playlist"]["title"] == "cube-gs"


def test_playlist_execute_records_id_before_adds(env, capsys, monkeypatch):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    at_add = []
    env.yt.on_add = lambda args: at_add.append(playlists(env.db_url)[("UCa", "episodes")][0])
    env.yt.add_out = "Done: 0 added, 1 failed\n"
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [])
    code, out = run(capsys, "playlist", str(env.src), "--execute")
    assert code == 1 and at_add == ["PLnew_1"]
    assert playlists(env.db_url)[("UCa", "episodes")][0] == "PLnew_1"
    assert playlists(env.db_url)[("UCa", "episodes")][3] == []


def test_playlist_adds_recorded_in_row(env, capsys, monkeypatch):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    reads = iter([[], [PlaylistItem(IDS["ep1"], "ep1", 0), PlaylistItem(IDS["ep2"], "ep2", 1)]])
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: next(reads))
    code, out = run(capsys, "playlist", str(env.src), "--execute")
    assert code == 0 and out["added"] == list(IDS.values())
    assert playlists(env.db_url)[("UCa", "episodes")][3] == list(IDS.values())
    assert exported(env.src)["playlist"]["added"] == list(IDS.values())


def test_playlist_dry_run_writes_nothing(env, capsys):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    before = (env.src / "metatube.yaml").read_bytes()
    code, out = run(capsys, "playlist", str(env.src))
    assert code == 0 and env.yt.calls == [] and [a["episode"] for a in out["adds"]] == ["ep1", "ep2"]
    assert playlists(env.db_url)[("UCa", "episodes")][0] is None
    assert (env.src / "metatube.yaml").read_bytes() == before


def test_shorts_playlist_kind_shorts(env, capsys):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    code, out = run(capsys, "playlist-draft", str(env.src), "--shorts")
    assert code == 0
    got = playlists(env.db_url)
    assert ("UCa", "shorts") in got and got[("UCa", "shorts")][1] != "cube-gs"
    assert exported(env.src)["shorts_playlist"]["title"] == got[("UCa", "shorts")][1]


def test_playlist_of_other_channel_not_visible(env, capsys):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    env.channels["default"] = ("UCb", "B")
    channel.forget()  # the live channel is told once per process; a new command is a new process
    code, out = run(capsys, "playlist", str(env.src))
    assert code == 1 and out["error"] == "no playlist draft; run generate"
    assert env.yt.calls == []


def test_playlist_adopt_confirm_writes_row(env, capsys, monkeypatch):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    monkeypatch.setattr(cli, "playlist_items", lambda pid, profile: [PlaylistItem(IDS["ep1"], "ep1", 0)])
    code, out = run(capsys, "playlist-adopt", str(env.src), "PLold")
    assert code == 0 and out["adopted"] is False and playlists(env.db_url)[("UCa", "episodes")][0] is None
    code, out = run(capsys, "playlist-adopt", str(env.src), "PLold", "--confirm")
    assert code == 0 and out["export"].endswith("metatube.yaml")
    assert playlists(env.db_url)[("UCa", "episodes")][0::3] == ("PLold", [IDS["ep1"]])


def test_quota_reads_store_playlist(env, capsys):
    run(capsys, "playlist-draft", str(env.src), "--from", str(env.draft))
    assert run(capsys, "quota", str(env.src), "--mode", "update")[1]["playlist_creates"] == 1
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("UPDATE metatube.collection SET platform_id = 'PL1'")
    assert run(capsys, "quota", str(env.src), "--mode", "update")[1]["playlist_creates"] == 0


def test_walker_sync_in_store_mode_writes_nothing(env, capsys):
    code, out = run(capsys, "walker-sync", str(env.src))
    assert code == 1 and out["store"] is True
    assert {d["kind"] for d in out["differences"]} == {"manifest_stale"}
    assert not (env.src / "metatube.yaml").exists()
    run(capsys, "store", "export", str(env.src))
    assert run(capsys, "walker-sync", str(env.src)) == (0, {"store": True, "consistent": True, "differences": []})

"""Sidecars and video ids in yt_video: the row is the record, the file beside the video mirrors one channel."""

import json

import psycopg
import pytest

from metatube_helper import cli, ytstudio
from metatube_helper.config import Config, save_config
from metatube_helper.sidecars import load_sidecar, write_sidecar
from metatube_helper.ytstudio import RunResult
from test_store_mode import R1, SIDECAR, eps_home, row, source, write_p

pytestmark = pytest.mark.docker


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def yt(monkeypatch):
    """ytstudio's Python faked: profile -> (channel_id, title)."""
    channels = {"default": ("UCa", "A")}

    def fake(script, args, profile=None):
        cid, title = channels[profile]
        return RunResult([script], 0, json.dumps({"channel_id": cid, "title": title}), "")

    monkeypatch.setattr(ytstudio, "run_ytstudio_python", fake)
    return channels


@pytest.fixture
def env(configured_store, tmp_path, yt):
    save_config(Config(channel_id="UCa"))
    configured_store.src = source(tmp_path)
    configured_store.draft = write_p(tmp_path / "draft.yaml", SIDECAR)
    configured_store.run_dir = eps_home(tmp_path) / "ep1" / "video" / "en" / R1
    configured_store.target = configured_store.run_dir / "cube-gs-ep1.yaml"
    return configured_store


def rows(db_url, episode="ep1"):
    with psycopg.connect(db_url, autocommit=True) as c:
        return {ch: (vid, side) for ch, vid, side in c.execute(
            "SELECT channel_id, video_id, sidecar FROM metatube.yt_video WHERE episode = %s AND short_number IS NULL",
            (episode,)).fetchall()}


def present(env):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "v")


def test_write_sidecar_to_pruned_run_writes_row_only(env, capsys):
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))
    assert code == 0 and out["channel"] == "UCa" and out["file_written"] is False
    assert rows(env.db_url) == {"UCa": (None, {"title": "Café — intro", "category_id": "28"})}
    assert not env.run_dir.exists()


def test_write_sidecar_present_run_writes_row_and_file(env, capsys, tmp_path):
    present(env)
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))
    assert code == 0 and out["file_written"] is True
    expected = tmp_path / "expected.yaml"
    write_sidecar(expected, load_sidecar(env.draft))
    assert env.target.read_text(encoding="utf-8") == expected.read_text(encoding="utf-8")
    assert rows(env.db_url)["UCa"][1] == {"title": "Café — intro", "category_id": "28"}


def test_write_sidecar_keeps_row_video_id(env, capsys):
    present(env)
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "old"})
    code, _ = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))
    assert code == 0
    vid, side = rows(env.db_url)["UCa"]
    assert vid == "abcDEF12345" and side["video_id"] == "abcDEF12345" and side["title"] == "Café — intro"
    assert load_sidecar(env.target)["video_id"] == "abcDEF12345"


def test_write_sidecar_refuses_changing_video_id(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "old"})
    write_p(env.draft, SIDECAR + "video_id: xyzDEF12345\n")
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))
    assert code == 1 and "abcDEF12345" in out["error"]
    assert rows(env.db_url)["UCa"] == ("abcDEF12345", {"title": "old"})


def test_two_channels_one_present_run(env, capsys, yt):
    present(env)
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "A's"})
    write_p(env.target, SIDECAR + "video_id: abcDEF12345\n")
    before = env.target.read_bytes()
    yt["p2"] = ("UCb", "B")
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft), "--channel", "UCb",
                    "--profile", "p2")
    assert code == 0 and out["channel"] == "UCb" and out["file_written"] is False
    assert rows(env.db_url)["UCb"] == (None, {"title": "Café — intro", "category_id": "28"})
    assert env.target.read_bytes() == before
    code, out = run(capsys, "set-video-id", str(env.target), "bbbDEF12345", "--profile", "p2")
    assert code == 0 and out["channel"] == "UCb"
    assert rows(env.db_url)["UCb"][0] == "bbbDEF12345" and rows(env.db_url)["UCa"][0] == "abcDEF12345"
    assert env.target.read_bytes() == before


def test_mirror_channel_from_source_export(env, capsys, yt):
    present(env)
    write_p(env.src / "metatube.yaml", "channel: UCb\n")
    yt["p2"] = ("UCb", "B")
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft), "--channel", "UCb",
                    "--profile", "p2", "--source", str(env.src))
    assert code == 0 and out["file_written"] is True and env.target.is_file()


def test_file_with_other_id_blocks_before_commit(env, capsys):
    present(env)
    write_p(env.target, SIDECAR + "video_id: xyzDEF12345\n")
    before = env.target.read_bytes()
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))
    assert code == 1 and "xyzDEF12345" in out["error"]
    assert rows(env.db_url) == {} and env.target.read_bytes() == before


def test_unregistered_channel_is_registered_or_refused(env, capsys, yt):
    yt["px"] = ("UCx", "X")
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft), "--channel", "UCx",
                    "--profile", "px")
    assert code == 0 and "UCx" in rows(env.db_url)
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft), "--channel", "UCy")
    assert code == 1 and "channel register --profile" in out["error"] and "UCy" not in rows(env.db_url)


def test_set_video_id_uses_live_channel_row(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1)
    row(env.db_url, "UCb", "ep1", "en", R1)
    code, out = run(capsys, "set-video-id", str(env.target), "abcDEF12345")
    assert code == 0 and out["channel"] == "UCa"
    got = rows(env.db_url)
    assert got["UCa"][0] == "abcDEF12345" and got["UCa"][1]["video_id"] == "abcDEF12345" and got["UCb"][0] is None


def test_set_video_id_writes_mirror_file_when_present(env, capsys):
    present(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "t", "category_id": "28"})
    assert run(capsys, "set-video-id", str(env.target), "abcDEF12345")[0] == 0
    assert dict(load_sidecar(env.target)) == {"title": "t", "category_id": "28", "video_id": "abcDEF12345"}


def test_set_video_id_rerun_repairs_the_mirror_file(env, capsys):
    present(env)
    side = {"title": "t", "category_id": "28", "video_id": "abcDEF12345"}
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=side)
    write_p(env.target, 'title: t\ncategory_id: "28"\n')  # the file missed the id (a write that failed after commit)
    code, out = run(capsys, "set-video-id", str(env.target), "abcDEF12345")
    assert code == 0 and load_sidecar(env.target)["video_id"] == "abcDEF12345"
    assert rows(env.db_url)["UCa"] == ("abcDEF12345", side)


def test_set_video_id_without_row_for_channel_refuses(env, capsys):
    row(env.db_url, "UCb", "ep1", "en", R1)
    code, out = run(capsys, "set-video-id", str(env.target), "abcDEF12345")
    assert code == 1 and "write-sidecar --channel UCa" in out["error"]


def test_set_video_id_refuses_id_held_by_another_row(env, capsys):
    row(env.db_url, "UCa", "ep2", "en", R1, video_id="abcDEF12345")
    row(env.db_url, "UCa", "ep1", "en", R1)
    code, out = run(capsys, "set-video-id", str(env.target), "abcDEF12345")
    assert code == 1 and out["error"] == "video abcDEF12345 is already recorded for another video"
    assert rows(env.db_url)["UCa"][0] is None


def test_replace_deleted_goes_through_setting(env, capsys, monkeypatch):
    present(env)
    side = {"title": "t", "category_id": "28", "video_id": "abcDEF12345", "uploaded_at": "2026-12-01T10:00:00+00:00"}
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=side)
    write_p(env.target, 'title: t\ncategory_id: "28"\nvideo_id: abcDEF12345\nuploaded_at: 2026-12-01T10:00:00Z\n')
    monkeypatch.setattr(cli, "video_exists", lambda vid, profile=None: False)
    code, out = run(capsys, "set-video-id", str(env.target), "xyzDEF12345", "--replace-deleted")
    assert code == 0
    vid, got = rows(env.db_url)["UCa"]
    assert vid == "xyzDEF12345" and got["video_id"] == "xyzDEF12345" and "uploaded_at" not in got
    on_disk = load_sidecar(env.target)
    assert on_disk["video_id"] == "xyzDEF12345" and "uploaded_at" not in on_disk


def test_replace_deleted_refused_when_old_still_exists(env, capsys, monkeypatch):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345")
    monkeypatch.setattr(cli, "video_exists", lambda vid, profile=None: True)
    code, out = run(capsys, "set-video-id", str(env.target), "xyzDEF12345", "--replace-deleted")
    assert code == 1 and "still exists" in out["error"] and rows(env.db_url)["UCa"][0] == "abcDEF12345"


def test_replace_deleted_refused_for_other_channel_row(env, capsys, monkeypatch, yt):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345")
    yt["default"] = ("UCb", "Beta")  # the configured profile is now on another channel
    asked = []
    monkeypatch.setattr(cli, "video_exists", lambda vid, profile=None: asked.append(vid) or False)
    code, out = run(capsys, "set-video-id", str(env.target), "xyzDEF12345", "--replace-deleted")
    assert code == 1 and out["error"] == "this is channel A (UCa); profile default is logged in to Beta (UCb)"
    assert asked == [] and rows(env.db_url)["UCa"][0] == "abcDEF12345"


def test_store_unreachable_write_sidecar_writes_no_file(tmp_path, walker_dir_with, capsys, yt):
    walker_dir_with(config="store: {}\n", env="WALKER_STORE_URL=postgresql://x:y@127.0.0.1:1/z\n"
                                              "WALKER_BLOB_CONNECTION=x\n")
    save_config(Config(channel_id="UCa"))
    run_dir = eps_home(tmp_path) / "ep1" / "video" / "en" / R1
    write_p(run_dir / "cube-gs-ep1.mp4", "v")
    draft = write_p(tmp_path / "draft.yaml", SIDECAR)
    code, out = run(capsys, "write-sidecar", str(run_dir / "cube-gs-ep1.yaml"), "--from", str(draft))
    assert code == 1 and "store status" in out["error"] and not (run_dir / "cube-gs-ep1.yaml").exists()
    code, out = run(capsys, "set-video-id", str(run_dir / "cube-gs-ep1.yaml"), "abcDEF12345")
    assert code == 1 and "store status" in out["error"]

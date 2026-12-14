"""update and upload in store mode: only through a profile on the row's channel; a new video id is never lost."""

import json
from pathlib import Path

import psycopg
import pytest

from metatube_helper import cli, ytstudio
from metatube_helper.config import Config, save_config
from metatube_helper.platforms import Metadata, youtube
from metatube_helper.sidecars import load_sidecar
from metatube_helper.store import source as store_source
from metatube_helper.store.settings import StoreError
from metatube_helper.ytstudio import RunResult
from store_seed import seed_blobs, seed_walker_run
from test_store_mode import R1, eps_home, row, source, write_p

pytestmark = pytest.mark.docker
SIDE = {"title": "New title", "category_id": "28"}


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def yt(monkeypatch):
    channels = {"default": ("UCa", "Alpha")}

    def fake(script, args, profile=None):
        cid, title = channels[profile]
        return RunResult([script], 0, json.dumps({"channel_id": cid, "title": title}), "")

    monkeypatch.setattr(ytstudio, "run_ytstudio_python", fake)
    return channels


class Studio:
    """Fake ytstudio: an executed upload writes `video_id: NEWID` and `uploaded_at` into the YAML beside the video."""

    def __init__(self, returncode=0, raise_after=None):
        self.calls, self.returncode, self.raise_after, self.seen = [], returncode, raise_after, {}

    def __call__(self, args, profile=None):
        self.calls.append(list(args))
        if args[:2] == ["videos", "upload"]:
            video = Path(args[2])
            self.seen = {p.name: p.read_bytes() for p in video.parent.iterdir() if p.is_file()}
            if "--execute" in args:
                yaml = video.with_suffix(".yaml")
                yaml.write_text(yaml.read_text(encoding="utf-8") + "video_id: NEWIDxxxxxx\n"
                                "uploaded_at: 2026-12-11T10:00:00Z\n", encoding="utf-8")
                if self.raise_after:
                    raise self.raise_after
        return RunResult(["ytstudio", *args], self.returncode, "ok", "")


@pytest.fixture
def studio(monkeypatch):
    s = Studio()
    monkeypatch.setattr(cli, "run_ytstudio", s)
    monkeypatch.setattr(cli, "list_channel_videos", lambda profile, limit=50: [])
    return s


@pytest.fixture
def env(configured_store, tmp_path, yt, studio):
    save_config(Config(channel_id="UCa"))
    configured_store.src = source(tmp_path)
    configured_store.run_dir = eps_home(tmp_path) / "ep1" / "video" / "en" / R1
    configured_store.target = configured_store.run_dir / "cube-gs-ep1.yaml"
    configured_store.studio = studio
    return configured_store


def stored(env, video=b"the cut"):
    files = {"video/cube-gs-ep1.mp4": video}
    seed_walker_run(env.db_url, "myrepo", "cube-gs", "ep1", "en", R1, files)
    seed_blobs(env.blob_connection, env.container, files)


def row_of(env, channel="UCa"):
    """(post id, the sidecar joined back, posted_at) of the channel's ep1 cut not removed; None when there is none."""
    with psycopg.connect(env.db_url, autocommit=True) as c:
        got = c.execute("SELECT p.post_id, p.title, p.description, p.tags, p.platform_meta, p.posted_at "
                        "FROM metatube.publication p JOIN metatube.destination d ON d.id = p.destination_id "
                        "WHERE d.account_id = %s AND p.episode = 'ep1' AND p.short_number IS NULL "
                        "AND p.status <> 'removed'", (channel,)).fetchone()
    if got is None:
        return None
    post, title, description, tags, meta, posted = got
    return post, youtube.join(Metadata(title, description, tags, meta), post), posted


def revisions(env):
    """(kind, post_id, title, description, tags, changed) of every revision, in id order."""
    with psycopg.connect(env.db_url, autocommit=True) as c:
        return c.execute("SELECT kind, post_id, title, description, tags, changed FROM metatube.publication_revision "
                         "ORDER BY id").fetchall()


def test_update_refuses_row_of_other_channel(env, capsys, yt):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=SIDE)
    yt["default"] = ("UCb", "Beta")
    for argv in (["update", str(env.target)], ["update", str(env.target), "--execute"]):
        code, out = run(capsys, *argv)
        assert code == 1 and "this is channel A (UCa)" in out["error"] and "Beta (UCb)" in out["error"]
    assert env.studio.calls == []


def test_update_uses_row_not_file(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=SIDE)
    write_p(env.target, 'title: old\ncategory_id: "28"\nvideo_id: abcDEF12345\n')
    code, out = run(capsys, "update", str(env.target))
    assert code == 0 and out["channel"] == "UCa"
    assert env.studio.calls == [["videos", "update", "--title", "New title", "--", "abcDEF12345"]]


def test_two_channels_same_render_two_rows(env, capsys, yt):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="aaaDEF12345", sidecar=SIDE)
    row(env.db_url, "UCb", "ep1", "en", R1, video_id="bbbDEF12345", sidecar={"title": "B title"})
    yt["p2"] = ("UCb", "Beta")
    assert run(capsys, "update", str(env.target), "--execute")[0] == 0
    assert run(capsys, "update", str(env.target), "--execute", "--profile", "p2")[0] == 0
    assert [c[-1] for c in env.studio.calls] == ["aaaDEF12345", "bbbDEF12345"]
    assert env.studio.calls[1][3] == "B title"


def test_upload_pruned_run_downloads_to_temp_and_records_id(env, capsys, tmp_path):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute", "--source", str(env.src))
    assert code == 0 and out["staged"] is True and out["video_id"] == "NEWIDxxxxxx"
    assert env.studio.seen["cube-gs-ep1.mp4"] == b"the cut"
    vid, side, published = row_of(env)
    assert vid == "NEWIDxxxxxx" and side["video_id"] == "NEWIDxxxxxx" and side["title"] == "New title"
    assert side["uploaded_at"].startswith("2026-12-11T10:00:00") and published is not None
    assert not Path(out["upload"]).exists() and not (tmp_path / "_cache" / "blobs").exists()
    assert not env.run_dir.exists() and out["export"].endswith("metatube.yaml")


def test_upload_dry_run_runs_no_execute(env, capsys, tmp_path):
    from store_seed import blob_key, sha

    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir))
    # a pruned run's dry run downloads nothing: it says what an upload would fetch
    assert code == 0 and env.studio.calls == [] and out["possible_duplicates"] == [] and out["upload"] is None
    assert out["would_download"] == {"blob_key": blob_key(sha(b"the cut")), "bytes": len(b"the cut")}
    assert out["sidecar"] == SIDE and not (tmp_path / "_cache" / "blobs").exists()
    assert row_of(env)[0] is None


def test_upload_dry_run_of_present_run_runs_ytstudio(env, capsys):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "v")
    write_p(env.target, 'title: New title\ncategory_id: "28"\n')
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir))
    assert code == 0 and env.studio.calls and "--execute" not in env.studio.calls[0]


def test_upload_present_mirror_run_uploads_in_place(env, capsys):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "v")
    write_p(env.run_dir / "cube-gs-ep1.jpg", "thumb")
    write_p(env.target, 'title: New title\ncategory_id: "28"\n')
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 0 and out["staged"] is False
    assert Path(env.studio.calls[0][2]) == (env.run_dir / "cube-gs-ep1.mp4").resolve()
    assert "cube-gs-ep1.jpg" in env.studio.seen
    assert load_sidecar(env.target)["video_id"] == "NEWIDxxxxxx" and row_of(env)[0] == "NEWIDxxxxxx"
    assert out["export"] == "skipped: pass --source"


def test_upload_for_non_mirror_channel_leaves_file(env, capsys, yt):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "v")
    write_p(env.run_dir / "cube-gs-ep1.png", "thumb")
    write_p(env.target, 'title: A\ncategory_id: "28"\nvideo_id: aaaDEF12345\n')
    before = env.target.read_bytes()
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="aaaDEF12345", sidecar={"title": "A"})
    row(env.db_url, "UCb", "ep1", "en", R1, sidecar={"title": "B", "category_id": "28"})
    yt["p2"] = ("UCb", "Beta")
    code, out = run(capsys, "upload", str(env.run_dir), "--execute", "--profile", "p2")
    assert code == 0 and out["staged"] is True and out["channel"] == "UCb"
    assert "cube-gs-ep1.png" in env.studio.seen
    assert env.target.read_bytes() == before and row_of(env, "UCb")[0] == "NEWIDxxxxxx"


def test_upload_skips_live_row(env, capsys):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 0 and out["skipped_live"] is True and env.studio.calls == []


def test_upload_refuses_other_channel_row(env, capsys, yt):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    yt["default"] = ("UCb", "Beta")
    code, out = run(capsys, "upload", str(env.run_dir))
    assert code == 1 and "(UCa)" in out["error"] and env.studio.calls == []


def test_upload_db_failure_keeps_id(env, capsys, monkeypatch, tmp_path):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)

    def broken(*a, **k):
        raise StoreError("the store refused the write (connection exception)")

    monkeypatch.setattr(store_source, "set_row_video_id", broken)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute", "--source", str(env.src))
    kept = tmp_path / "_cache" / "recovered" / "cube-gs-ep1.yaml"
    assert code == 1 and "NEWIDxxxxxx" in out["error"] and kept.is_file()
    assert "the store may hold it already" in out["error"]
    assert f"set-video-id {env.target} NEWIDxxxxxx --source {env.src}" in out["error"]
    assert load_sidecar(kept)["video_id"] == "NEWIDxxxxxx" and row_of(env)[0] is None


def test_upload_nonzero_exit_with_id_is_recorded(env, capsys):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    env.studio.returncode = 1
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 1 and row_of(env)[0] == "NEWIDxxxxxx"


def test_upload_interrupted_keeps_id(env, capsys, tmp_path):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    env.studio.raise_after = KeyboardInterrupt()
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 130 and "NEWIDxxxxxx" in out["error"]
    assert (tmp_path / "_cache" / "recovered" / "cube-gs-ep1.yaml").is_file()


def test_upload_row_taken_meanwhile_is_skipped(env, capsys, monkeypatch):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    real = store_source.stage_upload

    def stage_then_race(*a, **k):
        out = real(*a, **k)
        with psycopg.connect(env.db_url, autocommit=True) as c:
            c.execute("UPDATE metatube.publication SET post_id = 'otherPROC01', status = 'live'")
        return out

    monkeypatch.setattr(store_source, "stage_upload", stage_then_race)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 0 and out["skipped_live"] is True and env.studio.calls == []


def test_file_mode_update_and_upload_unchanged(tmp_path, capsys, studio, walker_dir_with, monkeypatch):
    monkeypatch.setattr(ytstudio, "run_upload", lambda plan, execute, profile=None: [])
    walker_dir_with(config="store: {}\n", env="WALKER_STORE_URL=postgresql://x:y@127.0.0.1:1/z\n")
    plain = tmp_path / "plain"
    write_p(plain / "a.mp4", "v")
    write_p(plain / "a.yaml", 'title: t\ncategory_id: "28"\nvideo_id: abcDEF12345\n')
    write_p(plain / "b.mp4", "v")
    write_p(plain / "b.yaml", 'title: b\ncategory_id: "28"\n')
    code, out = run(capsys, "update", str(plain / "a.yaml"))
    assert code == 0 and "channel" not in out
    code, out = run(capsys, "upload", str(plain))
    assert code == 0 and set(out) == {"plan", "results", "now_live", "audit_passed", "possible_duplicates"}


def test_upload_in_place_refuses_file_that_differs(env, capsys):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "v")
    write_p(env.target, 'title: Old title\ncategory_id: "28"\n')
    before = env.target.read_bytes()
    for argv in (["upload", str(env.run_dir)], ["upload", str(env.run_dir), "--execute"]):
        row_exists = row_of(env)
        if row_exists is None:
            row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
        code, out = run(capsys, *argv)
        assert code == 1 and "the file differs from its row; run write-sidecar or walker-sync" in out["error"]
    assert env.target.read_bytes() == before and env.studio.calls == []


def test_upload_busy_row_is_skipped(env, capsys):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    lock = f"metatube.upload UCa myrepo/cube-gs/ep1/en/{R1}"
    with psycopg.connect(env.db_url, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(hashtext(%s))", (lock,))
        code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 0 and out["skipped_live"] is True and out["busy"] is True and env.studio.calls == []
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")  # the lock is let go after an upload
    assert code == 0 and out["video_id"] == "NEWIDxxxxxx"
    with psycopg.connect(env.db_url, autocommit=True) as other:
        assert other.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (lock,)).fetchone()[0] is True


def test_upload_max_is_a_warning(env, capsys):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir), "--max", "3")
    assert code == 0 and out["warnings"] == ["--max does not apply in store mode: one run folder is one upload"]


def test_upload_half_written_sidecar_is_kept(env, capsys, monkeypatch, tmp_path):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)

    def half(args, profile=None):
        Path(args[2]).with_suffix(".yaml").write_text("title: [half", encoding="utf-8")
        raise KeyboardInterrupt

    monkeypatch.setattr(cli, "run_ytstudio", half)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    kept = tmp_path / "_cache" / "recovered" / "cube-gs-ep1.yaml"
    assert code == 130 and kept.read_text(encoding="utf-8") == "title: [half"
    assert "the upload may have happened" in out["error"] and str(kept) in out["error"]


def test_upload_unchanged_staged_sidecar_not_kept(env, capsys, monkeypatch, tmp_path):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)

    def fails(args, profile=None):
        raise RuntimeError("ytstudio is not installed")

    monkeypatch.setattr(cli, "run_ytstudio", fails)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 1 and out["error"] == "ytstudio is not installed"
    assert not (tmp_path / "_cache" / "recovered").exists()


def test_upload_lock_lost_still_records_with_warning(env, capsys, monkeypatch):
    from metatube_helper.store.rows import PgStore

    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    monkeypatch.setattr(PgStore, "holds_lock", lambda self, name: False)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 0 and out["warnings"] == ["the upload lock was lost during the upload"]
    assert row_of(env)[0] == "NEWIDxxxxxx"


def test_holds_lock_follows_try_lock(env):
    from metatube_helper.store.rows import PgStore

    store = PgStore(env.db_url)
    try:
        assert store.holds_lock("zz") is False and store.try_lock("zz") is True and store.holds_lock("zz") is True
        store.unlock("zz")
        assert store.holds_lock("zz") is False
    finally:
        store.close()


def test_upload_sets_post_and_posted_revision(env, capsys):
    stored(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar=SIDE)
    code, out = run(capsys, "upload", str(env.run_dir), "--execute")
    assert code == 0 and out["video_id"] == "NEWIDxxxxxx"
    with psycopg.connect(env.db_url, autocommit=True) as c:
        status, url, posted = c.execute("SELECT status, url, posted_at FROM metatube.publication").fetchone()
    assert (status, url) == ("live", "https://www.youtube.com/watch?v=NEWIDxxxxxx")
    assert posted.isoformat() == "2026-12-11T10:00:00+00:00"
    assert revisions(env) == [("posted", "NEWIDxxxxxx", "New title", None, None, [])]


def test_update_execute_writes_applied_revision(env, capsys):
    side = {"title": "New title", "description": "About it.", "tags": ["a", "b"], "category_id": "28"}
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=side)
    baseline = revisions(env)
    assert run(capsys, "update", str(env.target))[0] == 0  # a dry run records nothing
    env.studio.returncode = 1
    assert run(capsys, "update", str(env.target), "--execute")[0] == 1  # nor does a failed update
    assert revisions(env) == baseline
    env.studio.returncode = 0
    assert run(capsys, "update", str(env.target), "--execute")[0] == 0
    assert env.studio.calls[-1] == ["videos", "update", "--title", "New title", "--description",
                                                  "About it.", "--tags", "a,b", "--execute", "--", "abcDEF12345"]
    assert revisions(env) == baseline + [("applied", "abcDEF12345", "New title", "About it.", ["a", "b"],
                                          ["title", "description", "tags"])]
    with psycopg.connect(env.db_url, autocommit=True) as c:
        meta, by = c.execute("SELECT platform_meta, by FROM metatube.publication_revision WHERE kind = 'applied'"
                             ).fetchone()
    assert meta == {"category_id": "28"} and by.startswith("metatube-helper ")


def test_update_execute_records_only_what_it_sent(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=SIDE)
    assert run(capsys, "update", str(env.target), "--execute")[0] == 0
    assert revisions(env)[-1] == ("applied", "abcDEF12345", "New title", None, None, ["title"])


def test_update_execute_keeps_youtubes_exit_when_recording_fails(env, capsys, monkeypatch):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar=SIDE)
    baseline = revisions(env)

    def refused(*a, **k):
        raise StoreError("the store refused the write (connection exception)")

    monkeypatch.setattr(store_source, "record_applied", refused)
    code, out = run(capsys, "update", str(env.target), "--execute")
    assert code == 0 and out["returncode"] == 0 and env.studio.calls[-1][-1] == "abcDEF12345"
    assert out["warnings"] == [("YouTube has the update; recording it in the store failed: the store refused the "
                                "write (connection exception)")]
    assert revisions(env) == baseline

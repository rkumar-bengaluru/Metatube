"""Sidecars and video ids in publications: the row is the record, the file beside the video mirrors one channel."""

import json

import psycopg
import pytest
from ruamel.yaml import YAML

from metatube_helper import cli, ytstudio
from metatube_helper.config import Config, save_config
from metatube_helper.platforms import Metadata, youtube
from metatube_helper.sidecars import load_sidecar, write_sidecar
from metatube_helper.store import publications
from metatube_helper.store import source as store_source
from metatube_helper.store.keys import YtKey
from metatube_helper.store.settings import StoreError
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
    """account -> (post id, the sidecar joined back) of the episode's publications not removed."""
    with psycopg.connect(db_url, autocommit=True) as c:
        return {ch: (post, youtube.join(Metadata(t, d, tags, pm), post)) for ch, post, t, d, tags, pm in c.execute(
            "SELECT d.account_id, p.post_id, p.title, p.description, p.tags, p.platform_meta "
            "FROM metatube.publication p JOIN metatube.destination d ON d.id = p.destination_id "
            "WHERE p.episode = %s AND p.short_number IS NULL AND p.status <> 'removed'", (episode,)).fetchall()}


def all_rows(db_url):
    """(account, post id, status, title) of every publication, removed ones included, in id order."""
    with psycopg.connect(db_url, autocommit=True) as c:
        return c.execute("SELECT d.account_id, p.post_id, p.status, p.title FROM metatube.publication p "
                         "JOIN metatube.destination d ON d.id = p.destination_id ORDER BY p.id").fetchall()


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
    assert rows(env.db_url)["UCa"] == ("abcDEF12345", {"title": "old", "video_id": "abcDEF12345"})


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


# -- publications ---------------------------------------------------------------------------------------------------

KEY = YtKey("myrepo", "cube-gs", "ep1", "en", R1, None)
OLD, NEW = "abcDEF12345", "xyzDEF12345"


def ctx_of(env, profile="default", channel="UCa"):
    from metatube_helper.store.mode import StoreContext
    from metatube_helper.store.rows import PgStore

    return StoreContext(store=PgStore(env.db_url), settings=None, channel=channel, profile=profile, titles={})


def replaced(env, capsys, monkeypatch):
    """ep1 on UCa was OLD, deleted on YouTube, and replaced by NEW with set-video-id --replace-deleted."""
    row(env.db_url, "UCa", "ep1", "en", R1, video_id=OLD, sidecar={"title": "t", "category_id": "28"})
    monkeypatch.setattr(cli, "video_exists", lambda vid, profile=None: False)
    code, out = run(capsys, "set-video-id", str(env.target), NEW, "--replace-deleted")
    assert code == 0, out


def test_put_sidecar_splits_into_columns(env, capsys):
    draft = {"title": "Café — intro", "description": "About it.", "tags": ["a", "b"], "privacy": "public",
             "category_id": "28"}
    write_p(env.draft, "".join(f"{k}: {json.dumps(v, ensure_ascii=False)}\n" for k, v in draft.items()))
    assert run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))[0] == 0
    with psycopg.connect(env.db_url, autocommit=True) as c:
        got = c.execute("SELECT title, description, tags, platform_meta FROM metatube.publication").fetchone()
    assert Metadata(*got) == youtube.split(draft)
    ctx = ctx_of(env)
    try:
        assert store_source.get_sidecar(ctx, KEY, "UCa") == (draft, None)
    finally:
        ctx.store.close()


def test_draft_file_with_null_video_id_still_mirrors(env, capsys, monkeypatch):
    present(env)
    write_p(env.draft, SIDECAR + "video_id: null\n")
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))
    assert code == 0 and out["file_written"] is True and load_sidecar(env.target)["video_id"] is None
    calls = []
    monkeypatch.setattr(cli, "run_ytstudio", lambda args, profile=None: calls.append(args) or RunResult(
        ["ytstudio", *args], 0, "", ""))
    monkeypatch.setattr(cli, "list_channel_videos", lambda profile, limit=50: [])
    code, out = run(capsys, "upload", str(env.run_dir))
    assert code == 0 and out["staged"] is False and calls and "--execute" not in calls[0]


def test_rewriting_an_unchanged_sidecar_leaves_the_file_as_it_was(env, capsys):
    present(env)
    write_p(env.draft, 'privacy: public\ntags: [b, a]\ntitle: "Café — intro"\ncategory_id: "28"\n')
    assert run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))[0] == 0
    before = env.target.read_bytes()
    assert run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft))[0] == 0
    assert env.target.read_bytes() == before
    assert list(load_sidecar(env.target)) == ["privacy", "tags", "title", "category_id"]


def test_set_video_id_writes_a_missing_file_in_schema_order(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"category_id": "28", "tags": ["a"], "privacy": "public",
                                                       "title": "t", "description": "d"})
    env.run_dir.mkdir(parents=True)
    assert run(capsys, "set-video-id", str(env.target), OLD)[0] == 0
    assert list(load_sidecar(env.target)) == ["title", "description", "privacy", "tags", "category_id", "video_id"]


def test_replace_deleted_makes_removed_and_new_row(env, capsys, monkeypatch):
    replaced(env, capsys, monkeypatch)
    assert all_rows(env.db_url) == [("UCa", OLD, "removed", "t"), ("UCa", NEW, "live", "t")]
    ctx = ctx_of(env)
    try:
        assert store_source.get_sidecar(ctx, KEY, "UCa") == ({"title": "t", "category_id": "28", "video_id": NEW}, NEW)
    finally:
        ctx.store.close()
    with psycopg.connect(env.db_url, autocommit=True) as c:  # the old post keeps its baseline; the new one has its own
        assert c.execute("SELECT r.post_id, r.kind FROM metatube.publication_revision r ORDER BY r.id").fetchall() == [
            (OLD, "posted"), (NEW, "posted")]


def test_replace_in_the_wrong_order_hits_the_key(env):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id=OLD, sidecar={"title": "t"})
    before = all_rows(env.db_url)
    with psycopg.connect(env.db_url) as c:
        with pytest.raises(psycopg.errors.UniqueViolation) as e, c.transaction(), c.cursor() as cur:
            dest = publications.destination_id(cur, "UCa")
            cur.execute("SELECT set_config('metatube.remove_post_id', %s, true)", (OLD,))
            cur.execute("INSERT INTO metatube.publication (destination_id, platform, subject, series, episode, lang, "
                        "run_id, post_id, url, status, title) VALUES (%s, 'youtube', 'myrepo', 'cube-gs', 'ep1', 'en', "
                        "%s, %s, %s, 'live', 't')", (dest, R1, NEW, youtube.url_of(NEW)))
            cur.execute(f"UPDATE metatube.publication SET status = 'removed' WHERE {publications.KEY_WHERE} "
                        "AND post_id = %s", (*publications.key_params(dest, KEY), OLD))
        assert e.value.diag.constraint_name == "publication_key"
    assert all_rows(env.db_url) == before
    with psycopg.connect(env.db_url) as c, c.transaction(), c.cursor() as cur:  # the right order passes
        publications.replace(cur, publications.destination_id(cur, "UCa"), KEY, OLD, NEW, {"title": "t"})
    assert [r[1:3] for r in all_rows(env.db_url)] == [(OLD, "removed"), (NEW, "live")]


def test_removed_row_is_invisible_to_status_and_export(env, capsys, monkeypatch):
    present(env)
    replaced(env, capsys, monkeypatch)
    out = run(capsys, "walker-status", str(env.src))[1]
    e = next(x for x in out["episodes"] if x["key"] == "ep1")
    assert e["video_id"] == NEW
    code, out = run(capsys, "store", "export", str(env.src))
    assert code == 0
    raw = YAML(typ="safe").load((env.src / "metatube.yaml").read_text(encoding="utf-8"))
    assert raw["videos"]["en"]["ep1"] == [{"run_id": R1, "short": None, "video_id": NEW}]
    assert raw["episodes"]["ep1"]["video_id"] == NEW and OLD not in (env.src / "metatube.yaml").read_text("utf-8")


def test_removed_post_keeps_its_analytics(env, capsys, monkeypatch):
    replaced(env, capsys, monkeypatch)
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("INSERT INTO metatube.publication_daily (platform, post_id, day, views) VALUES "
                  "('youtube', %s, '2026-12-01', 10)", (OLD,))
        assert c.execute("SELECT p.status, sum(a.views) FROM metatube.publication_daily a JOIN metatube.publication p "
                         "ON p.platform = a.platform AND p.post_id = a.post_id GROUP BY p.status").fetchall() == [
            ("removed", 10)]


def test_import_of_a_removed_id_is_a_conflict(env, capsys, monkeypatch):
    replaced(env, capsys, monkeypatch)
    write_p(env.src / "metatube.yaml", f"repo: myrepo\nepisodes:\n  ep1: {{run_id: '{R1}', video_id: {OLD}}}\n")
    _, out = run(capsys, "store", "import", str(env.src))
    held = [i for i in out["items"] if i["table"] == "publication"]
    assert held and all(i["action"] == "conflict" for i in held) and OLD in held[0]["detail"]
    with psycopg.connect(env.db_url, autocommit=True) as c:
        assert c.execute("SELECT count(*) FROM metatube.publication").fetchone()[0] == 2


def test_posted_at_from_uploaded_at_is_strict(env, capsys, tmp_path):
    from datetime import UTC, datetime

    for episode, uploaded, vid, want in (("ep1", "2026-12-11T10:00:00+05:30", OLD, datetime(2026, 12, 11, 4, 30,
                                                                                          tzinfo=UTC)),
                                         ("ep2", "2026-12-11", NEW, None)):
        row(env.db_url, "UCa", episode, "en", R1, sidecar={"title": "t", "uploaded_at": uploaded})
        with psycopg.connect(env.db_url, autocommit=True) as c:  # a draft: set-video-id decides it
            c.execute("UPDATE metatube.publication SET posted_at = NULL WHERE episode = %s", (episode,))
        target = eps_home(tmp_path) / episode / "video" / "en" / R1 / f"cube-gs-{episode}.yaml"
        assert run(capsys, "set-video-id", str(target), vid)[0] == 0
        with psycopg.connect(env.db_url, autocommit=True) as c:
            got = c.execute("SELECT posted_at FROM metatube.publication WHERE post_id = %s", (vid,)).fetchone()[0]
        assert got == want


def test_unregistered_channel_message_is_unchanged(env, capsys):
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(env.draft), "--channel", "UCnot")
    assert code == 1 and "channel UCnot is not registered" in out["error"]
    assert "run channel register --profile" in out["error"] and rows(env.db_url) == {}
    ctx = ctx_of(env, profile="work", channel="UCnot")  # past the CLI's check (another machine unregistered it)
    try:
        with pytest.raises(StoreError) as e:
            store_source.put_sidecar(ctx, KEY, "UCnot", load_sidecar(env.draft), None)
        assert str(e.value) == "channel UCnot is not registered; run channel register --profile work"
        with pytest.raises(StoreError) as e:
            store_source.set_row_video_id(ctx, KEY, "UCnot", OLD)
        assert str(e.value) == "no sidecar for this video on channel UCnot; write-sidecar --channel UCnot first"
    finally:
        ctx.store.close()
    assert rows(env.db_url) == {}

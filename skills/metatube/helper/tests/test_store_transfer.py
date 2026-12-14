"""store import, store export, walker-sync as a check, pin."""

import json
import os
import stat
from pathlib import Path

import psycopg
import pytest
from ruamel.yaml import YAML

from metatube_helper import cli, ytstudio
from metatube_helper.config import Config, save_config
from metatube_helper.manifest import EpisodeRecord, Manifest, PlaylistRecord, load_manifest, save_manifest
from metatube_helper.platforms import Metadata, youtube
from metatube_helper.store.rows import PgStore
from metatube_helper.store.transfer import HEADER
from metatube_helper.ytstudio import RunResult
from store_seed import remove_publication as remove
from store_seed import seed_v1
from test_store_mode import R1, R2, eps_home, row, source, write_p

pytestmark = pytest.mark.docker
SERIES = "format: walker/0.2\nseries: {name: cube-gs}\nepisodes: [ep1, ep2]\nproject: {walked_tag: v1, languages: [en, hi]}\n"


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def yt(monkeypatch):
    channels = {"default": ("UCa", "A")}

    def fake(script, args, profile=None):
        cid, title = channels[profile]
        return RunResult([script], 0, json.dumps({"channel_id": cid, "title": title}), "")

    monkeypatch.setattr(ytstudio, "run_ytstudio_python", fake)
    return channels


def sidecar(vid=None, title="Café — intro"):
    return f'title: "{title}"\ncategory_id: "28"\n' + (f"video_id: {vid}\n" if vid else "")


@pytest.fixture
def env(configured_store, tmp_path, yt):
    """A series with en and hi cuts, Shorts, sidecars with and without ids, and a consistent 0.6.1 metatube.yaml."""
    save_config(Config(channel_id="UCa"))
    s = source(tmp_path, SERIES)
    home = eps_home(tmp_path)
    e1 = home / "ep1" / "video" / "en" / R1
    write_p(e1 / "cube-gs-ep1.mp4", "v")
    write_p(e1 / "cube-gs-ep1.yaml", sidecar("A1xxxxxxxxx"))
    write_p(e1 / "shorts" / "cube-gs-ep1-short.mp4", "s")
    write_p(e1 / "shorts" / "cube-gs-ep1-short.yaml", sidecar("S1xxxxxxxxx", "Short one"))
    write_p(e1 / "shorts" / "cube-gs-ep1-short-2.yaml", sidecar(title="Short two"))
    write_p(e1 / "shorts" / "short.yaml", "shorts: []\n")  # Walker's own file: never a sidecar
    e2 = home / "ep2" / "video" / "en" / R1
    write_p(e2 / "cube-gs-ep2.mp4", "v")
    write_p(e2 / "cube-gs-ep2.yaml", sidecar())
    h1 = home / "ep1" / "video" / "hi" / R1
    write_p(h1 / "cube-gs-ep1-hi.mp4", "v")
    write_p(h1 / "cube-gs-ep1-hi.yaml", sidecar("H1xxxxxxxxx"))
    save_manifest(s, Manifest(repo="myrepo", episodes={"ep1": EpisodeRecord(run_id=R1, video_id="A1xxxxxxxxx")},
                              playlist=PlaylistRecord("Cube", "d", "public", id="PL1", added=["A1xxxxxxxxx"]),
                              shorts_playlist=PlaylistRecord("Cube Shorts", "d", "public", id="PL2",
                                                             added=["S1xxxxxxxxx"])))
    save_manifest(s, Manifest(lang="hi", repo="myrepo", root=load_raw(s),
                              episodes={"ep1": EpisodeRecord(run_id=R1, video_id="H1xxxxxxxxx")}))
    configured_store.src, configured_store.e1, configured_store.e2 = s, e1, e2
    return configured_store


def load_raw(folder):
    return YAML(typ="safe").load((folder / "metatube.yaml").read_text(encoding="utf-8")) or {}


def table(db_url, name):
    with psycopg.connect(db_url, autocommit=True) as c:
        return c.execute(f"SELECT * FROM metatube.{name}").fetchall()


def videos(db_url):
    """(channel, episode, lang, run_id, short) -> (post id, the sidecar joined back without its video_id) of every
    publication not removed."""
    with psycopg.connect(db_url, autocommit=True) as c:
        rows = c.execute(
            "SELECT d.account_id, p.episode, p.lang, p.run_id, p.short_number, p.post_id, p.title, p.description, "
            "p.tags, p.platform_meta FROM metatube.publication p JOIN metatube.destination d ON d.id = p.destination_id "
            "WHERE p.status <> 'removed'").fetchall()
    return {(ch, ep, lang, run_id, n): (vid, youtube.join(Metadata(title, desc, tags, meta), None))
            for ch, ep, lang, run_id, n, vid, title, desc, tags, meta in rows}


def test_import_dry_run_writes_nothing(env, capsys):
    code, out = run(capsys, "store", "import", str(env.src))
    assert code == 0 and out["executed"] is False
    actions: dict = {}
    for i in out["items"]:
        actions.setdefault((i["table"], i["key"]), []).append(i["action"])
    assert {a for v in actions.values() for a in v} == {"insert", "unchanged"}
    # the sidecar file inserts the row; metatube.yaml's record of the same id is then unchanged
    assert actions[("yt_video", f"myrepo/cube-gs/ep1/en/{R1}")] == ["insert", "unchanged"]
    assert actions[("yt_playlist", "myrepo/cube-gs/-/en#shorts")] == ["insert"]
    assert all(i["channel"] == "UCa" for i in out["items"])
    assert not any(i["detail"].replace("\\", "/").endswith("/shorts/short.yaml") for i in out["items"])
    assert table(env.db_url, "publication") == [] and table(env.db_url, "destination") == []


def test_import_execute_then_again_is_unchanged(env, capsys):
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    assert code == 0 and out["inserted"] == 7 and out["export"].endswith("metatube.yaml")
    got = videos(env.db_url)
    assert got[("UCa", "ep1", "en", R1, None)][0] == "A1xxxxxxxxx"
    assert got[("UCa", "ep1", "en", R1, 1)][0] == "S1xxxxxxxxx" and got[("UCa", "ep1", "en", R1, 2)][0] is None
    assert got[("UCa", "ep1", "hi", R1, None)][0] == "H1xxxxxxxxx"
    assert got[("UCa", "ep2", "en", R1, None)] == (None, {"title": "Café — intro", "category_id": "28"})
    code, out = run(capsys, "store", "import", str(env.src))
    assert {i["action"] for i in out["items"]} == {"unchanged"}, out["items"]


def test_import_lints_each_sidecar(env, capsys):
    write_p(env.e2 / "cube-gs-ep2.yaml", 'category_id: "28"\n')  # no title
    before = (env.src / "metatube.yaml").read_bytes()
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    bad = [i for i in out["items"] if i["key"] == f"myrepo/cube-gs/ep2/en/{R1}"]
    assert bad[0]["action"] == "conflict" and "title" in bad[0]["detail"]
    assert "fix the file, or replace it with metatube-helper write-sidecar" in bad[0]["detail"]
    assert (code, out["executed"], out["conflicts"]) == (1, False, 1) and "export" not in out
    assert videos(env.db_url) == {} and (env.src / "metatube.yaml").read_bytes() == before


def test_import_conflict_when_file_differs_from_row(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    write_p(env.e1 / "cube-gs-ep1.yaml", sidecar("A1xxxxxxxxx", "Edited"))
    code, out = run(capsys, "store", "import", str(env.src))
    assert code == 1 and out["conflicts"] == 1  # the dry run exits 1 on a conflict too
    item = next(i for i in out["items"] if i["key"] == f"myrepo/cube-gs/ep1/en/{R1}" and "differs" in i["detail"])
    assert item["action"] == "conflict"
    assert videos(env.db_url)[("UCa", "ep1", "en", R1, None)][1]["title"] == "Café — intro"


def test_import_honours_channel_key(env, capsys, yt):
    raw = load_raw(env.src)
    raw["channel"] = "UCa"
    YAML(typ="safe").dump(raw, env.src / "metatube.yaml")
    yt["default"] = ("UCb", "B")
    out = run(capsys, "store", "import", str(env.src), "--channel", "UCb")[1]
    assert {i["channel"] for i in out["items"]} == {"UCa"}


def test_import_video_id_held_elsewhere_is_conflict(env, capsys):
    row(env.db_url, "UCa", "ep2", "en", R2, video_id="A1xxxxxxxxx")
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    assert code == 1 and out["executed"] is False
    held = [i for i in out["items"] if i["key"] == f"myrepo/cube-gs/ep1/en/{R1}"]
    assert held and all(i["action"] == "conflict" for i in held) and "A1xxxxxxxxx" in held[0]["detail"]
    assert ("UCa", "ep1", "en", R1, None) not in videos(env.db_url)


def test_import_live_run_missing_gets_unknown_run(env, capsys):
    m = load_manifest(env.src)
    m.episodes["ep2"] = EpisodeRecord(video_id="B2xxxxxxxxx")
    save_manifest(env.src, m)
    run(capsys, "store", "import", str(env.src), "--execute")
    assert videos(env.db_url)[("UCa", "ep2", "en", "", None)] == ("B2xxxxxxxxx", {})
    out = run(capsys, "walker-status", str(env.src))[1]
    ep2 = next(e for e in out["episodes"] if e["key"] == "ep2")
    assert (ep2["status"], ep2["video_id"]) == ("live_run_missing", "B2xxxxxxxxx")


def test_single_walker_maps_to_empty_episode(configured_store, tmp_path, capsys, yt):
    save_config(Config(channel_id="UCa"))
    src = tmp_path / "lazy" / ".walker"
    write_p(src / "walker.yaml", "format: walker/0.2\nproject: {walked_tag: v1}\n")
    write_p(tmp_path / "_walker" / "lazy" / "video" / "en" / R1 / "lazy-v1.mp4", "v")
    write_p(tmp_path / "_walker" / "lazy" / "video" / "en" / R1 / "lazy-v1.yaml", sidecar("L1xxxxxxxxx"))
    save_manifest(src, Manifest(repo="lazy", episodes={"video": EpisodeRecord(run_id=R1, video_id="L1xxxxxxxxx")}))
    code, out = run(capsys, "store", "import", str(src), "--execute")
    assert code == 0
    with psycopg.connect(configured_store.db_url, autocommit=True) as c:
        assert c.execute("SELECT series, episode, post_id FROM metatube.publication").fetchall() == [
            ("", "", "L1xxxxxxxxx")]
    assert load_raw(src)["episodes"]["video"]["video_id"] == "L1xxxxxxxxx"


def test_export_round_trip(env, capsys):
    before = {lang: load_manifest(env.src, lang) for lang in ("en", "hi")}
    run(capsys, "store", "import", str(env.src), "--execute")
    for lang in ("en", "hi"):
        after = load_manifest(env.src, lang)
        assert (after.episodes, after.playlist, after.shorts_playlist) == \
            (before[lang].episodes, before[lang].playlist, before[lang].shorts_playlist), lang


def test_export_keeps_shorts_ids(env, capsys, tmp_path):
    run(capsys, "store", "import", str(env.src), "--execute")
    raw = load_raw(env.src)
    assert raw["shorts"] == {"en": {"ep1": {1: "S1xxxxxxxxx"}}}
    save_manifest(env.src, load_manifest(env.src))  # file mode loads and saves: the block is kept
    assert load_raw(env.src)["shorts"] == raw["shorts"] and load_raw(env.src)["channel"] == "UCa"


def test_export_header_and_stable_bytes(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    first = (env.src / "metatube.yaml").read_bytes()
    assert first.decode("utf-8").splitlines()[0] == HEADER
    assert run(capsys, "store", "export", str(env.src))[0] == 0
    assert (env.src / "metatube.yaml").read_bytes() == first and b"\r\n" not in first


def test_export_other_channel_under_channels(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    row(env.db_url, "UCb", "ep2", "en", R1, video_id="B2xxxxxxxxx")
    run(capsys, "store", "export", str(env.src))
    raw = load_raw(env.src)
    assert raw["channel"] == "UCa" and raw["channels"]["UCb"]["episodes"]["ep2"]["video_id"] == "B2xxxxxxxxx"
    assert "ep2" not in raw["episodes"]


def test_write_sidecar_without_source_reports_skipped_export(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    draft = write_p(env.src.parent / "draft.yaml", sidecar(title="New"))
    code, out = run(capsys, "write-sidecar", str(env.e2 / "cube-gs-ep2.yaml"), "--from", str(draft))
    assert code == 0 and out["export"] == "skipped: pass --source"
    assert any(w.startswith("no --source: the sidecar file mirrors MetaTube's configured channel_id (UCa)")
               for w in out["warnings"])
    code, out = run(capsys, "set-video-id", str(env.e2 / "cube-gs-ep2.yaml"), "B2xxxxxxxxx")
    assert code == 0 and out["export"] == "skipped: pass --source" and len(out["warnings"]) == 1
    code, out = run(capsys, "walker-sync", str(env.src))
    assert code == 1 and out["store"] is True and out["consistent"] is False
    assert "manifest_stale" in {d["kind"] for d in out["differences"]}
    code, out = run(capsys, "set-video-id", str(env.e2 / "cube-gs-ep2.yaml"), "B2xxxxxxxxx", "--source", str(env.src))
    assert code == 0 and out["export"].endswith("metatube.yaml")
    assert run(capsys, "walker-sync", str(env.src)) == (0, {"store": True, "consistent": True, "differences": []})


def test_export_error_does_not_fail_the_write(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    path = env.src / "metatube.yaml"
    os.chmod(path, stat.S_IREAD)
    try:
        draft = write_p(env.src.parent / "draft.yaml", sidecar(title="New"))
        code, out = run(capsys, "write-sidecar", str(env.e2 / "cube-gs-ep2.yaml"), "--from", str(draft),
                        "--source", str(env.src))
    finally:
        os.chmod(path, stat.S_IREAD | stat.S_IWRITE)
    assert code == 0 and "export_error" in out
    assert videos(env.db_url)[("UCa", "ep2", "en", R1, None)][1]["title"] == "New"


def test_walker_sync_reports_stale_file(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    assert run(capsys, "walker-sync", str(env.src))[0] == 0
    before = (env.src / "metatube.yaml").read_bytes()
    write_p(env.e1 / "cube-gs-ep1.yaml", sidecar("A1xxxxxxxxx", "Edited"))
    write_p(env.e2 / "cube-gs-ep2.yaml", sidecar("Z9xxxxxxxxx"))
    code, out = run(capsys, "walker-sync", str(env.src))
    kinds = {d["kind"] for d in out["differences"]}
    assert code == 1 and out["consistent"] is False and kinds == {"file_differs", "file_id_differs"}
    assert (env.src / "metatube.yaml").read_bytes() == before


def test_pin_writes_pin_and_exports(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    write_p(eps_home(env.src.parents[3]) / "ep2" / "video" / "en" / R2 / "cube-gs-ep2.mp4", "v")
    out = run(capsys, "walker-status", str(env.src))[1]
    assert next(e for e in out["episodes"] if e["key"] == "ep2")["run"]["run_id"] == R2
    code, out = run(capsys, "pin", str(env.src), "ep2", R1)
    assert code == 0 and out["pin_run"] == R1 and out["export"].endswith("metatube.yaml")
    with psycopg.connect(env.db_url, autocommit=True) as c:
        assert c.execute("SELECT d.account_id, p.subject, p.series, p.episode, p.lang, p.pin_run FROM metatube.pin p "
                         "JOIN metatube.destination d ON d.id = p.destination_id").fetchall() == [
            ("UCa", "myrepo", "cube-gs", "ep2", "en", R1)]
    assert load_raw(env.src)["episodes"]["ep2"]["pin_run"] == R1
    out = run(capsys, "walker-status", str(env.src))[1]
    assert next(e for e in out["episodes"] if e["key"] == "ep2")["run"]["run_id"] == R1
    assert run(capsys, "pin", str(env.src), "ep9", R1)[0] == 1
    code, out = run(capsys, "pin", str(env.src), "ep2", "20260101-000000")
    assert code == 1 and "no run 20260101-000000" in out["error"]


# -- review C1, C2, I1 ----------------------------------------------------------------------------------------------

def test_pin_and_draft_leave_unimported_file_untouched(env, capsys):
    before = (env.src / "metatube.yaml").read_bytes()
    code, out = run(capsys, "pin", str(env.src), "ep2", R1)
    assert code == 0 and "store import" in out["export_error"] and "export" not in out
    draft = write_p(env.src.parent / "draft.yaml", 'title: "cube-gs"\ndescription: "d"\nprivacy: public\n')
    code, out = run(capsys, "playlist-draft", str(env.src), "--from", str(draft))
    assert code == 0 and "store import" in out["export_error"]
    assert (env.src / "metatube.yaml").read_bytes() == before
    code, out = run(capsys, "store", "export", str(env.src))
    assert code == 1 and "store import" in out["error"]
    assert (env.src / "metatube.yaml").read_bytes() == before


def test_import_merges_manifest_id_into_file_without_one(env, capsys):
    m = load_manifest(env.src)
    m.episodes["ep2"] = EpisodeRecord(run_id=R1, video_id="B2xxxxxxxxx")
    save_manifest(env.src, m)
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    assert code == 0, [i for i in out["items"] if i["action"] == "conflict"]
    merged = next(i for i in out["items"] if i["key"] == f"myrepo/cube-gs/ep2/en/{R1}" and i["action"] == "insert")
    assert merged["detail"].endswith("id from metatube.yaml; the file lacks it")
    vid, side = videos(env.db_url)[("UCa", "ep2", "en", R1, None)]
    assert vid == "B2xxxxxxxxx" and side == {"title": "Café — intro", "category_id": "28"}
    assert load_raw(env.src)["episodes"]["ep2"]["video_id"] == "B2xxxxxxxxx"


def test_export_lists_every_id(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    row(env.db_url, "UCa", "ep1", "en", R2, video_id="A2xxxxxxxxx", sidecar={"title": "t"})
    run(capsys, "store", "export", str(env.src))
    raw = load_raw(env.src)
    assert raw["videos"]["en"]["ep1"] == [
        {"run_id": R1, "short": None, "video_id": "A1xxxxxxxxx"},
        {"run_id": R1, "short": 1, "video_id": "S1xxxxxxxxx"},
        {"run_id": R2, "short": None, "video_id": "A2xxxxxxxxx"}]
    assert raw["videos"]["hi"]["ep1"] == [{"run_id": R1, "short": None, "video_id": "H1xxxxxxxxx"}]
    save_manifest(env.src, load_manifest(env.src))  # file mode keeps the block
    assert load_raw(env.src)["videos"] == raw["videos"]


def test_import_reads_videos_block(configured_store, tmp_path, capsys, yt):
    save_config(Config(channel_id="UCa"))
    s = source(tmp_path)
    (s / "metatube.yaml").write_text(
        "repo: myrepo\nepisodes: {ep1: {run_id: '%s', video_id: A2xxxxxxxxx}}\n"
        "shorts: {en: {ep1: {2: S2xxxxxxxxx}}}\n"
        "videos: {en: {ep1: [{run_id: '%s', short: null, video_id: A1xxxxxxxxx}, "
        "{run_id: '%s', short: null, video_id: A2xxxxxxxxx}, {run_id: '%s', short: 2, video_id: S2xxxxxxxxx}]}}\n"
        % (R2, R1, R2, R1), encoding="utf-8")
    code, out = run(capsys, "store", "import", str(s), "--execute")
    assert code == 0, out
    got = {k: v[0] for k, v in videos(configured_store.db_url).items()}
    assert got == {("UCa", "ep1", "en", R1, None): "A1xxxxxxxxx", ("UCa", "ep1", "en", R2, None): "A2xxxxxxxxx",
                   ("UCa", "ep1", "en", R1, 2): "S2xxxxxxxxx"}


def test_import_without_channel_uses_mirror_channel(env, capsys, yt):
    yt["p2"] = ("UCb", "B")
    code, out = run(capsys, "store", "import", str(env.src), "--profile", "p2")
    assert code == 0 and {i["channel"] for i in out["items"]} == {"UCa"}


def test_walker_sync_reports_unreadable_and_no_mirror(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    write_p(env.e2 / "cube-gs-ep2.yaml", "title: [unclosed\n")
    out = run(capsys, "walker-sync", str(env.src))[1]
    assert "file_unreadable" in {d["kind"] for d in out["differences"]}
    raw = load_raw(env.src)
    raw.pop("channel")
    YAML(typ="safe").dump(raw, env.src / "metatube.yaml")
    save_config(Config())
    out = run(capsys, "walker-sync", str(env.src))[1]
    assert [d["kind"] for d in out["differences"]].count("no_mirror_channel") == 1


def test_pin_needs_a_store(tmp_path, capsys):
    s = source(tmp_path)
    code, out = run(capsys, "pin", str(s), "ep1", R1, "--repo", "myrepo")
    assert code == 1 and "pin_run" in out["error"]



def test_store_commands_in_file_mode_save_nothing(tmp_path, capsys):
    s = source(tmp_path)
    save_manifest(s, Manifest(repo="old", episodes={"ep1": EpisodeRecord(run_id=R1, video_id="A1xxxxxxxxx")}))
    before = (s / "metatube.yaml").read_bytes()
    for argv in (["pin", str(s), "ep1", R1, "--repo", "X"], ["store", "import", str(s), "--repo", "X"],
                 ["store", "export", str(s), "--repo", "X"], ["analytics", "fetch", str(s), "--repo", "X"],
                 ["analytics", "report", str(s), "--repo", "X", "--channel", "UCa"]):
        code, out = run(capsys, *argv)
        assert code == 1 and "shared store" in out["error"], argv
    assert (s / "metatube.yaml").read_bytes() == before
    code, out = run(capsys, "store", "import", str(tmp_path / "myrepo"))
    assert code == 2 and "not a Walker" in out["error"]


# -- the neutral tables ---------------------------------------------------------------------------------------------

GOLDEN = Path(__file__).parent / "fixtures" / "export_golden" / "metatube.yaml"


def test_export_bytes_unchanged_by_the_cutover(walker_dir_with, pg_url, tmp_path, capsys):
    """seed_v1 through 0.7.1's SQL, cut over by migrate: the export is the golden one 0.7.1's own code made of the
    same seed (fixtures/export_golden/README.md)."""
    from conftest import migrate_walker

    seed_v1(pg_url)
    migrate_walker(pg_url)
    store = PgStore(pg_url)
    try:
        store.migrate()
    finally:
        store.close()
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    save_config(Config(channel_id="UCa"))
    episodes = [f"ep{i}" for i in range(1, 7)]
    src = tmp_path / "sub" / ".walker" / "series" / "ser"
    write_p(src / "series.yaml", f"format: walker/0.2\nseries: {{name: ser}}\nepisodes: [{', '.join(episodes)}]\n"
                                 f"project: {{walked_tag: v1}}\n")
    for ep in episodes:
        write_p(src / ep / "walker.yaml", "format: walker/0.2\n")
    code, out = run(capsys, "store", "export", str(src))
    assert code == 0, out
    assert (src / "metatube.yaml").read_bytes() == GOLDEN.read_bytes()


def test_import_into_neutral_tables(env, capsys):
    m = load_manifest(env.src)
    m.episodes["ep1"].pin_run = R1
    m.episodes["ep2"] = EpisodeRecord(blank_caption=True)
    save_manifest(env.src, m)
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    assert code == 0, [i for i in out["items"] if i["action"] == "conflict"]
    with psycopg.connect(env.db_url, autocommit=True) as c:
        assert c.execute("SELECT platform, account_id, title FROM metatube.destination").fetchall() == [
            ("youtube", "UCa", "A")]
        cut = c.execute("SELECT platform, post_id, url, status, title, platform_meta FROM metatube.publication "
                        "WHERE episode = 'ep1' AND lang = 'en' AND short_number IS NULL").fetchall()
        assert cut == [("youtube", "A1xxxxxxxxx", "https://www.youtube.com/watch?v=A1xxxxxxxxx", "live",
                        "Café — intro", {"category_id": "28"})]
        assert c.execute("SELECT status FROM metatube.publication WHERE short_number = 2").fetchall() == [("draft",)]
        assert c.execute("SELECT episode, lang, pin_run, blank_caption FROM metatube.pin ORDER BY episode").fetchall() \
            == [("ep1", "en", R1, False), ("ep2", "en", None, True)]
        assert c.execute("SELECT platform, kind, platform_id, title, platform_meta, added FROM metatube.collection "
                         "ORDER BY kind").fetchall() == [
            ("youtube", "episodes", "PL1", "Cube", {"privacy": "public"}, ["A1xxxxxxxxx"]),
            ("youtube", "shorts", "PL2", "Cube Shorts", {"privacy": "public"}, ["S1xxxxxxxxx"])]
    code, out = run(capsys, "store", "import", str(env.src))
    assert code == 0 and {i["action"] for i in out["items"]} == {"unchanged"}, out["items"]
    assert {i["table"] for i in out["items"]} == {"yt_video", "yt_pin", "yt_playlist"}  # printed names kept
    assert run(capsys, "walker-sync", str(env.src)) == (0, {"store": True, "consistent": True, "differences": []})


def test_import_pin_or_playlist_that_differs_is_conflict(env, capsys):
    m = load_manifest(env.src)
    m.episodes["ep1"].pin_run = R1
    save_manifest(env.src, m)
    run(capsys, "store", "import", str(env.src), "--execute")
    raw = load_raw(env.src)
    raw["episodes"]["ep1"]["pin_run"] = R2
    raw["playlist"]["title"] = "Other"
    raw["channels"] = {"UCb": {"shorts_playlist": {"id": "PL1", "title": "t", "description": "", "privacy": "public"}}}
    YAML(typ="safe").dump(raw, env.src / "metatube.yaml")
    code, out = run(capsys, "store", "import", str(env.src))
    bad = {(i["table"], i["channel"]): i["detail"] for i in out["items"] if i["action"] == "conflict"}
    assert code == 1 and set(bad) == {("yt_pin", "UCa"), ("yt_playlist", "UCa"), ("yt_playlist", "UCb")}
    assert bad[("yt_pin", "UCa")] == f"the store pins {R1}, the file {R2}"
    assert bad[("yt_playlist", "UCb")] == "playlist PL1 is already recorded for myrepo/cube-gs/en/episodes"


def test_import_removed_id_is_conflict(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="A1xxxxxxxxx")
    remove(env.db_url, "A1xxxxxxxxx")
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    held = [i for i in out["items"] if i["key"] == f"myrepo/cube-gs/ep1/en/{R1}"]
    assert code == 1 and out["executed"] is False
    assert held and all(i["action"] == "conflict" for i in held)
    assert "replaced by set-video-id --replace-deleted" in held[0]["detail"]


def test_walker_sync_ignores_key_order_and_null_video_id(env, capsys):
    run(capsys, "store", "import", str(env.src), "--execute")
    # the same metadata: keys in another order, and an explicit `video_id: null` the row cannot hold
    write_p(env.e2 / "cube-gs-ep2.yaml", 'category_id: "28"\ntitle: "Café — intro"\nvideo_id: null\n')
    out = run(capsys, "walker-sync", str(env.src))[1]
    assert out["differences"] == [], out
    assert {i["action"] for i in run(capsys, "store", "import", str(env.src))[1]["items"]} == {"unchanged"}


@pytest.mark.parametrize("meanwhile", ["pin", "playlist"])
def test_import_refuses_a_pin_or_playlist_written_meanwhile(env, capsys, monkeypatch, meanwhile):
    """A pin or playlist another writer records between the plan and its apply fails the whole import: nothing is
    written (0.7.1's INSERT did the same)."""
    from metatube_helper.store import transfer

    m = load_manifest(env.src)
    m.episodes["ep1"].pin_run = R1
    save_manifest(env.src, m)
    plan = transfer.plan_import

    def plan_then_write(ctx, *a, **k):
        items = plan(ctx, *a, **k)
        with psycopg.connect(env.db_url, autocommit=True) as c:
            c.execute("INSERT INTO metatube.destination (platform, account_id, title) VALUES ('youtube', 'UCa', 'A')")
            dest = c.execute("SELECT id FROM metatube.destination").fetchone()[0]
            if meanwhile == "pin":
                c.execute("INSERT INTO metatube.pin (destination_id, subject, series, episode, lang, pin_run) "
                          "VALUES (%s, 'myrepo', 'cube-gs', 'ep1', 'en', %s)", (dest, R2))
            else:
                c.execute("INSERT INTO metatube.collection (destination_id, platform, subject, series, lang, kind, "
                          "platform_id, title, description) VALUES (%s, 'youtube', 'myrepo', 'cube-gs', 'en', "
                          "'shorts', 'PLx', 'other', '')", (dest,))
        return items

    monkeypatch.setattr(transfer, "plan_import", plan_then_write)
    code, out = run(capsys, "store", "import", str(env.src), "--execute")
    assert code == 1 and "recorded meanwhile" in out["error"] and "nothing was imported" in out["error"]
    assert videos(env.db_url) == {}
    with psycopg.connect(env.db_url, autocommit=True) as c:
        assert c.execute("SELECT count(*) FROM metatube.pin").fetchone()[0] == (1 if meanwhile == "pin" else 0)
        assert c.execute("SELECT platform_id FROM metatube.collection").fetchall() == (
            [] if meanwhile == "pin" else [("PLx",)])

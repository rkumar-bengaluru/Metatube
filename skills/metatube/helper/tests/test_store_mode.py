"""Store mode for Walker sources: walker-status, quota and match from the store; file mode exactly as in 0.6.1."""

import json
import os
import subprocess
import sys
import zipfile
from datetime import UTC, datetime, timedelta, timezone
from pathlib import Path

import psycopg
import pytest

from metatube_helper import cli
from metatube_helper.config import Config, save_config
from metatube_helper.match import ChannelVideo
from store_seed import seed_blobs, seed_publication, seed_walker_run, sha

HELPER = Path(__file__).resolve().parents[1]
R1, R2 = "20261201-100000", "20261202-100000"
SIDECAR = 'title: "Café — intro"\ncategory_id: "28"\n'
SERIES = "format: walker/0.2\nseries: {name: cube-gs}\nepisodes: [ep1, ep2]\nproject: {walked_tag: v1}\n"


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def write_p(p: Path, text: str = "") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")
    return p


def source(tmp_path: Path, series: str = SERIES) -> Path:
    s = tmp_path / "myrepo" / ".walker" / "series" / "cube"
    write_p(s / "series.yaml", series)
    for ep in ("ep1", "ep2"):
        write_p(s / ep / "walker.yaml", "format: walker/0.2\n")
        write_p(s / ep / "story.md", "A story about the episode, long enough to count as a source of notes. " * 4)
    return s


def eps_home(tmp_path: Path) -> Path:
    return tmp_path / "_walker" / "myrepo" / "series" / "cube-gs"


def local_run(tmp_path, ep, lang, run_id, name=None, sidecar: str | None = None, flat=False) -> Path:
    d = eps_home(tmp_path) / ep / "video" / (run_id if flat else f"{lang}/{run_id}")
    name = name or f"cube-gs-{ep}"
    write_p(d / f"{name}.mp4", "v")
    if sidecar is not None:
        write_p(d / f"{name}.yaml", sidecar)
    return d


def row(db_url, channel, episode, lang, run_id, video_id=None, short=None, series="cube-gs", sidecar=None):
    """One publication of `myrepo` on `channel` (registered as its id without `UC`, upper-cased: UCa is A)."""
    seed_publication(db_url, channel, subject="myrepo", series=series, episode=episode, lang=lang, run_id=run_id,
                     short=short, post_id=video_id, sidecar=sidecar or {"title": "t"},
                     title=channel.removeprefix("UC").upper())


def sql(db_url, text, params=()):
    with psycopg.connect(db_url, autocommit=True) as c:
        c.execute(text, params)


@pytest.fixture
def store_src(configured_store, tmp_path):
    save_config(Config(channel_id="UCa"))
    configured_store.src = source(tmp_path)
    return configured_store


def ep(out, key="ep1", lang=None):
    states = out["languages"][lang]["episodes"] if lang else out["episodes"]
    return next(e for e in states if e["key"] == key)


# -- file mode ------------------------------------------------------------------------------------------------------

def _golden_src(tmp_path: Path) -> Path | None:
    """0.6.1's helper source, from the branch's merge base with main."""
    repo = HELPER.parents[2]
    try:
        base = subprocess.run(["git", "-C", str(repo), "merge-base", "HEAD", "origin/main"], capture_output=True,
                              text=True, check=True).stdout.strip()
        out = tmp_path / "golden.zip"
        subprocess.run(["git", "-C", str(repo), "archive", "--format=zip", "-o", str(out), base,
                        "skills/metatube/helper/src"], check=True, capture_output=True)
    except (OSError, subprocess.CalledProcessError):
        return None
    with zipfile.ZipFile(out) as z:
        z.extractall(tmp_path / "golden")
    return tmp_path / "golden" / "skills" / "metatube" / "helper" / "src"


def _main_in(src_dir: Path, argv: list[str], tmp_path: Path) -> str:
    code = (f"import sys; sys.path.insert(0, {str(src_dir)!r}); from metatube_helper import cli; "
            f"cli.main({argv!r})")
    env = {**os.environ, "WALKER_HOME": str(tmp_path / "_walker"), "METATUBE_CONFIG": os.environ["METATUBE_CONFIG"],
           "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", env=env)
    assert r.stderr == "", r.stderr
    return r.stdout


def _keys(obj) -> set[str]:
    if isinstance(obj, dict):
        return set(obj) | {k for v in obj.values() for k in _keys(v)}
    if isinstance(obj, list):
        return {k for v in obj for k in _keys(v)}
    return set()


def test_file_mode_payload_unchanged(tmp_path):
    s = source(tmp_path, SERIES.replace("{walked_tag: v1}", "{walked_tag: v1, languages: [en, hi]}"))
    d = local_run(tmp_path, "ep1", "en", R1, sidecar=SIDECAR + "video_id: abcDEF12345\n")
    write_p(d / "cube-gs-ep1.srt", "1\n00:00:00,000 --> 00:00:01,000\nhello\n")
    write_p(d / "shorts" / "cube-gs-ep1-short.mp4", "s")
    write_p(d / "shorts" / "cube-gs-ep1-short.yaml", SIDECAR + "video_id: shortID0001\n")
    local_run(tmp_path, "ep2", "en", R2, sidecar=SIDECAR)
    local_run(tmp_path, "ep1", "hi", R2, name="cube-gs-ep1-hi", sidecar=SIDECAR)
    golden = _golden_src(tmp_path)
    if golden is None:
        pytest.skip("no git history to build 0.6.1's helper from")
    for argv in (["walker-status", str(s)], ["quota", str(s), "--mode", "update"],
                 ["quota", str(s), "--mode", "upload", "--lang", "hi"]):
        now = _main_in(HELPER / "src", argv, tmp_path)
        assert now == _main_in(golden, argv, tmp_path), argv
        assert not {"store", "has_sidecar"} & _keys(json.loads(now))


def _imports_after(tmp_path, *argvs) -> list[str]:
    code = ("import sys, json; from metatube_helper import cli\n"
            f"for argv in {list(argvs)!r}: cli.main(argv)\n"
            "print('MODS', json.dumps(sorted(m for m in sys.modules if m.split('.')[0] in ('psycopg', 'azure'))))")
    env = {**os.environ, "WALKER_HOME": str(tmp_path / "_walker"), "PYTHONUTF8": "1"}
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", env=env)
    line = next(x for x in r.stdout.splitlines() if x.startswith("MODS "))
    return json.loads(line.removeprefix("MODS "))


def test_file_mode_imports_no_psycopg_or_azure(tmp_path, walker_dir_with):
    s = source(tmp_path)
    local_run(tmp_path, "ep1", "en", R1, sidecar=SIDECAR)
    plain = tmp_path / "plain"
    write_p(plain / "a.mp4")
    write_p(plain / "a.yaml", SIDECAR)
    argvs = (["walker-status", str(s)], ["quota", str(s), "--mode", "update"], ["discover", str(plain)],
             ["lint", str(plain)], ["config", "show"])
    assert _imports_after(tmp_path, *argvs) == []  # no store: at all
    walker_dir_with(config="store: {}\n", env="WALKER_STORE_URL=postgresql://x:y@127.0.0.1:1/z\n")
    assert _imports_after(tmp_path, ["discover", str(plain)], ["lint", str(plain)], ["config", "show"]) == []


def test_plain_folder_is_file_mode_even_with_store(tmp_path, walker_dir_with, capsys, monkeypatch):
    walker_dir_with(config="store: {}\n", env="WALKER_STORE_URL=postgresql://x:y@127.0.0.1:1/z\n")
    plain = tmp_path / "plain"
    write_p(plain / "a.mp4")
    write_p(plain / "a.yaml", SIDECAR + "video_id: abcDEF12345\n")
    assert run(capsys, "discover", str(plain))[0] == 0
    assert run(capsys, "lint", str(plain))[0] == 0
    assert run(capsys, "quota", str(plain), "--mode", "update")[1]["count"] == 1
    monkeypatch.setattr(cli, "run_ytstudio", lambda args, profile=None: cli.ytstudio.RunResult(["ytstudio"], 0, "", ""))
    code, out = run(capsys, "update", str(plain / "a.yaml"))
    assert code == 0 and out["argv"] == ["ytstudio"]


def test_unreachable_store_refuses_and_writes_nothing(tmp_path, walker_dir_with, capsys):
    walker_dir_with(config="store: {}\n", env="WALKER_STORE_URL=postgresql://x:SECRETPW@127.0.0.1:1/z\n"
                                              "WALKER_BLOB_CONNECTION=x\n")
    save_config(Config(channel_id="UCa"))
    s = source(tmp_path)
    write_p(s / "metatube.yaml", "repo: myrepo\nepisodes: {ep1: {video_id: abcDEF12345}}\n")
    d = local_run(tmp_path, "ep1", "en", R1, sidecar=SIDECAR)
    before = (s / "metatube.yaml").read_bytes(), (d / "cube-gs-ep1.yaml").read_bytes()
    draft = write_p(tmp_path / "draft.yaml", "title: t\ndescription: d\nprivacy: public\n")
    for argv in (["walker-status", str(s)], ["quota", str(s), "--mode", "update"], ["walker-sync", str(s)],
                 ["playlist-draft", str(s), "--from", str(draft)], ["playlist", str(s)],
                 ["playlist-adopt", str(s), "PLx", "--confirm"], ["match", str(s)]):
        code, out = run(capsys, *argv)
        assert code == 1 and "store status" in out["error"] and "SECRETPW" not in out["error"], argv
    assert ((s / "metatube.yaml").read_bytes(), (d / "cube-gs-ep1.yaml").read_bytes()) == before


@pytest.mark.docker
def test_unmigrated_walker_schema_refuses(pg_url, walker_dir_with, tmp_path, capsys):
    from metatube_helper.store.rows import PgStore

    PgStore(pg_url).migrate()
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    save_config(Config(channel_id="UCa"))
    code, out = run(capsys, "walker-status", str(source(tmp_path)))
    assert code == 1 and "walker store migrate" in out["error"] and "store status" in out["error"]


# -- store mode -----------------------------------------------------------------------------------------------------

def _stored_run(store, episode="ep1", lang="en", run_id=R1, name=None, srt=True, **kw):
    name = name or (f"cube-gs-{episode}" if lang == "en" else f"cube-gs-{episode}-{lang}")
    files = {f"video/{name}.mp4": f"video {episode} {lang} {run_id}".encode()}
    if srt:
        files[f"video/{name}.srt"] = f"1\n00:00:00,000 --> 00:00:02,000\n{episode} {lang} {run_id}\n".encode()
    files.update(kw.pop("extra", {}))
    seed_walker_run(store.db_url, "myrepo", "cube-gs", episode, lang, run_id, files, **kw)
    return files


@pytest.mark.docker
def test_status_lists_pruned_run_with_keys(store_src, capsys):
    files = _stored_run(store_src)
    code, out = run(capsys, "walker-status", str(store_src.src))
    assert code == 0 and out["store"]["channel"] == "UCa" and out["store"]["server"].startswith("127.0.0.1:55432/")
    e = ep(out)
    assert e["status"] == "ready" and e["run"]["run_id"] == R1
    info = e["run"]["store"]
    assert info["present"] is False and info["synced"] is True and info["has_row"] is False
    assert info["video_key"] == f"sha256/{sha(files['video/cube-gs-ep1.mp4'])[:2]}/{sha(files['video/cube-gs-ep1.mp4'])}"
    assert info["sidecar_path"] == str(eps_home(store_src.home.parent) / "ep1" / "video" / "en" / R1 / "cube-gs-ep1.yaml")
    assert e["run"]["sidecar"] is None and ep(out, "ep2")["status"] == "not_rendered"
    assert not (store_src.src / "metatube.yaml").exists()


@pytest.mark.docker
def test_pruned_run_with_row_counts_as_drafted(store_src, capsys):
    _stored_run(store_src)
    assert run(capsys, "quota", str(store_src.src), "--mode", "update")[1]["count"] == 0
    row(store_src.db_url, "UCa", "ep1", "en", R1)
    code, out = run(capsys, "quota", str(store_src.src), "--mode", "update")
    assert code == 0 and out["count"] == 1
    assert run(capsys, "quota", str(store_src.src), "--mode", "upload")[1]["count"] == 1


@pytest.mark.docker
def test_status_takes_video_ids_from_rows_of_its_channel(store_src, capsys, tmp_path):
    _stored_run(store_src, "ep1")
    _stored_run(store_src, "ep2")
    local_run(tmp_path, "ep1", "en", R1, sidecar=SIDECAR + "video_id: fileID00001\n")  # the file's id does not count
    row(store_src.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345")
    row(store_src.db_url, "UCb", "ep2", "en", R1, video_id="bbbDEF12345")
    out = run(capsys, "walker-status", str(store_src.src))[1]
    assert (ep(out)["status"], ep(out)["video_id"]) == ("live", "abcDEF12345")
    assert ep(out, "ep2")["status"] == "ready"
    out = run(capsys, "walker-status", str(store_src.src), "--channel", "UCb")[1]
    assert ep(out)["status"] == "ready" and (ep(out, "ep2")["status"], ep(out, "ep2")["video_id"]) == \
        ("live", "bbbDEF12345")
    assert out["store"]["channel"] == "UCb"


@pytest.mark.docker
def test_status_reads_pins_and_playlists_from_store(store_src, capsys):
    _stored_run(store_src, run_id=R1)
    _stored_run(store_src, run_id=R2)
    assert ep(run(capsys, "walker-status", str(store_src.src))[1])["run"]["run_id"] == R2
    row(store_src.db_url, "UCa", "ep1", "en", R1)  # registers UCa too
    sql(store_src.db_url, "INSERT INTO metatube.pin (destination_id, subject, series, episode, lang, pin_run) "
                          "SELECT id, 'myrepo', 'cube-gs', 'ep1', 'en', %s FROM metatube.destination "
                          "WHERE account_id = 'UCa'", (R1,))
    sql(store_src.db_url, "INSERT INTO metatube.collection (destination_id, platform, subject, series, lang, kind, "
                          "platform_id, title, description, platform_meta, added) SELECT id, 'youtube', 'myrepo', "
                          "'cube-gs', 'en', 'episodes', 'PL1', 'Cube', 'd', '{\"privacy\": \"public\"}', "
                          "'[\"abcDEF12345\"]' FROM metatube.destination WHERE account_id = 'UCa'")
    out = run(capsys, "walker-status", str(store_src.src))[1]
    assert ep(out)["run"]["run_id"] == R1
    assert out["playlist"] == {"title": "Cube", "description": "d", "privacy": "public", "id": "PL1",
                               "added": ["abcDEF12345"]}
    assert out["shorts_playlist"] is None and not (store_src.src / "metatube.yaml").exists()


@pytest.mark.docker
def test_status_latest_by_started_at_not_run_id(store_src, capsys):
    ist = timezone(timedelta(hours=5, minutes=30))
    _stored_run(store_src, run_id="20261201-230000", started_at=datetime(2026, 12, 1, 23, 0, tzinfo=ist))
    _stored_run(store_src, run_id="20261201-200000", started_at=datetime(2026, 12, 1, 19, 0, tzinfo=UTC))
    assert ep(run(capsys, "walker-status", str(store_src.src))[1])["run"]["run_id"] == "20261201-200000"


@pytest.mark.docker
def test_local_unsynced_run_is_listed_with_warning(store_src, capsys, tmp_path):
    _stored_run(store_src, run_id=R1)
    local_run(tmp_path, "ep1", "en", "20261210-100000")
    e = ep(run(capsys, "walker-status", str(store_src.src))[1])
    assert e["run"]["run_id"] == "20261210-100000" and e["run"]["store"]["synced"] is False
    assert e["run"]["store"]["present"] is True
    assert "run 20261210-100000 is only on this machine; walker sync sends it" in e["warnings"]


@pytest.mark.docker
def test_stored_and_local_copy_of_one_run_listed_once(store_src, capsys, tmp_path):
    _stored_run(store_src, run_id=R1, srt=False)
    d = local_run(tmp_path, "ep1", "en", R1, flat=True, sidecar=SIDECAR)
    row(store_src.db_url, "UCa", "ep1", "en", R1)
    e = ep(run(capsys, "walker-status", str(store_src.src))[1])
    assert e["run"]["folder"] == str(d) and e["run"]["store"]["present"] is True
    assert e["run"]["store"]["synced"] is True and e["run"]["sidecar"] == str(d / "cube-gs-ep1.yaml")
    assert e["newer_run"] is None and not e["warnings"]


@pytest.mark.docker
def test_pruned_run_srt_fetched_to_cache(store_src, capsys, tmp_path):
    files = _stored_run(store_src)
    seed_blobs(store_src.blob_connection, store_src.container, files)
    e = ep(run(capsys, "walker-status", str(store_src.src))[1])
    srt = Path(e["transcript"])
    assert srt.is_relative_to(tmp_path / "_cache") and srt.read_bytes() == files["video/cube-gs-ep1.srt"]
    assert e["has_source"] is True


@pytest.mark.docker
def test_pruned_run_srt_fetch_failure_is_a_warning(store_src, capsys):
    _stored_run(store_src)  # rows, but no blobs
    code, out = run(capsys, "walker-status", str(store_src.src))
    assert code == 0 and ep(out)["transcript"] is None
    assert any("could not be fetched" in w for w in ep(out)["warnings"])


@pytest.mark.docker
def test_hinglish_pruned_run_with_shorts(store_src, capsys, tmp_path):
    shorts = {"video/shorts/cube-gs-ep1-hi-short.mp4": b"s1", "video/shorts/cube-gs-ep1-hi-short-2.mp4": b"s2"}
    files = _stored_run(store_src, lang="hi", extra=shorts, shorts=[
        {"number": 1, "title": "One", "rel_path": "video/shorts/cube-gs-ep1-hi-short.mp4"},
        {"number": 2, "title": "Two", "hook": "h2", "rel_path": "video/shorts/cube-gs-ep1-hi-short-2.mp4"}])
    seed_blobs(store_src.blob_connection, store_src.container, files)
    out = run(capsys, "walker-status", str(store_src.src))[1]
    e = ep(out, lang="hi")
    run_dir = eps_home(tmp_path) / "ep1" / "video" / "hi" / R1
    assert e["run"]["video"] == str(run_dir / "cube-gs-ep1-hi.mp4")
    assert [(x["number"], x["title"], x["video"]) for x in e["shorts"]] == [
        (1, "One", str(run_dir / "shorts" / "cube-gs-ep1-hi-short.mp4")),
        (2, "Two", str(run_dir / "shorts" / "cube-gs-ep1-hi-short-2.mp4"))]
    s2 = e["shorts"][1]["store"]
    assert s2["present"] is False and s2["video_key"].endswith(sha(b"s2"))
    assert s2["sidecar_path"] == str(run_dir / "shorts" / "cube-gs-ep1-hi-short-2.yaml")
    assert Path(e["transcript"]).read_bytes() == files["video/cube-gs-ep1-hi.srt"]
    assert ep(out)["status"] == "not_rendered"  # English has no run


@pytest.mark.docker
def test_missing_short_kept_when_row_has_video_id(store_src, capsys):
    _stored_run(store_src, extra={"video/shorts/cube-gs-ep1-short.mp4": b"s1"}, shorts=[
        {"number": 1, "title": "One", "rel_path": "video/shorts/cube-gs-ep1-short.mp4"}, {"number": 2, "title": "Two"}])
    row(store_src.db_url, "UCa", "ep1", "en", R1, video_id="short3ID001", short=3)
    row(store_src.db_url, "UCa", "ep1", "en", R1, video_id="short1ID001", short=1)
    shorts = ep(run(capsys, "walker-status", str(store_src.src))[1])["shorts"]
    assert [(x["number"], x["missing"], x["video_id"]) for x in shorts] == [
        (1, False, "short1ID001"), (3, True, "short3ID001")]  # Short 2: neither stored, here nor on YouTube


@pytest.mark.docker
def test_match_skips_pruned_runs(store_src, capsys, monkeypatch, tmp_path):
    _stored_run(store_src, "ep1")
    row(store_src.db_url, "UCa", "ep1", "en", R1)  # drafted in the store, but pruned here
    local_run(tmp_path, "ep2", "en", R1, sidecar=SIDECAR)
    _stored_run(store_src, "ep2")
    vids = [ChannelVideo(id="abcDEF12345", title="cube-gs-ep2.mp4", privacy="public", published_at="",
                         description="", tags=[])]
    monkeypatch.setattr(cli, "list_channel_videos", lambda profile, limit=50: vids)
    code, out = run(capsys, "match", str(store_src.src))
    assert code == 0
    assert [(m["stem"], m["status"], m["video_id"]) for m in out["matches"]] == [
        ("cube-gs-ep2", "matched", "abcDEF12345")]  # ep1's run is pruned: nothing to match by file name


def _scheduled(store, episode, publish_at) -> None:
    """A scheduled post whose publish_at is `publish_at` (status set by hand, as a row scheduled earlier would be)."""
    row(store.db_url, "UCa", episode, "en", R1, video_id=f"vid{episode}xxxxx",
        sidecar={"title": "t", "privacy": "private", "publish_at": publish_at})
    sql(store.db_url, "UPDATE metatube.publication SET status = 'scheduled' WHERE episode = %s", (episode,))


def _statuses(db_url) -> tuple[dict, int]:
    with psycopg.connect(db_url, autocommit=True) as c:
        return (dict(c.execute("SELECT episode, status FROM metatube.publication").fetchall()),
                c.execute("SELECT count(*) FROM metatube.publication_revision").fetchone()[0])


@pytest.mark.docker
def test_scheduled_is_promoted_when_due(store_src, capsys):
    _scheduled(store_src, "ep1", "2026-01-01T10:00:00Z")
    _scheduled(store_src, "ep2", f"{datetime.now(UTC).year + 1}-06-01T10:00:00+00:00")
    before = _statuses(store_src.db_url)
    assert before[0] == {"ep1": "scheduled", "ep2": "scheduled"}
    assert run(capsys, "walker-status", str(store_src.src))[0] == 0
    assert _statuses(store_src.db_url) == ({"ep1": "live", "ep2": "scheduled"}, before[1])


@pytest.mark.docker
def test_promote_due_not_on_store_status(store_src, capsys):
    _scheduled(store_src, "ep1", "2026-01-01T10:00:00Z")
    assert run(capsys, "store", "status")[0] == 0
    assert run(capsys, "channel", "list")[0] == 0
    assert _statuses(store_src.db_url)[0] == {"ep1": "scheduled"}


@pytest.mark.docker
def test_promote_due_counts_what_it_promoted(store_src):
    from metatube_helper.store import publications
    from metatube_helper.store.rows import PgStore

    _scheduled(store_src, "ep1", "2026-01-01T10:00:00Z")
    store = PgStore(store_src.db_url)
    try:
        assert publications.promote_due(store) == 1 and publications.promote_due(store) == 0
    finally:
        store.close()


@pytest.mark.docker
def test_failed_promotion_is_a_warning_not_a_failure(store_src, capsys, monkeypatch, tmp_path):
    from metatube_helper.store import publications
    from metatube_helper.store.settings import StoreError

    def busy(store):
        raise StoreError("the store refused the write (lock not available)")

    monkeypatch.setattr(publications, "promote_due", busy)
    _scheduled(store_src, "ep1", "2026-01-01T10:00:00Z")
    _stored_run(store_src, "ep2")
    code, out = run(capsys, "walker-status", str(store_src.src))
    assert code == 0 and ep(out, "ep2")["status"] == "ready"
    assert out["store_warnings"] == [("scheduled videos whose time has passed were not marked live: the store refused "
                                      "the write (lock not available)")]
    draft = write_p(tmp_path / "draft.yaml", SIDECAR)  # a write still works
    target = eps_home(tmp_path) / "ep2" / "video" / "en" / R1 / "cube-gs-ep2.yaml"
    code, out = run(capsys, "write-sidecar", str(target), "--from", str(draft))
    assert code == 0 and out["written"] is True and "store_warnings" in out
    assert _statuses(store_src.db_url)[0] == {"ep1": "scheduled", "ep2": "draft"}

from datetime import UTC, datetime, timedelta, timezone

import pytest

from conftest import migrate_walker
from metatube_helper.store import blobs as blobs_mod
from metatube_helper.store.blobs import AzureBlobs, cached, download
from metatube_helper.store.keys import YtKey, key_from_path, key_from_run_folder
from metatube_helper.store.rows import PgStore
from metatube_helper.store.settings import StoreError, StoreSettings
from metatube_helper.store.walker_read import StoredFile, langs, runs, timeline
from store_seed import blob_key, seed_blobs, seed_walker_run, sha

R = "20261201-100000"


@pytest.mark.parametrize("rel,key", [
    (f"cube/series/s1/ep1/video/en/{R}/s1-ep1.yaml", YtKey("cube", "s1", "ep1", "en", R, None)),
    (f"cube/series/s1/ep1/video/{R}/s1-ep1.yaml", YtKey("cube", "s1", "ep1", "en", R, None)),
    (f"cube/series/s1/ep1/video/en/{R}/s1-ep1.mp4", YtKey("cube", "s1", "ep1", "en", R, None)),
    (f"cube/series/s1/ep1/video/hi/{R}/shorts/s1-ep1-hi-short-2.yaml", YtKey("cube", "s1", "ep1", "hi", R, 2)),
    (f"lazygit/video/en/{R}/shorts/lazygit-v0.66.2-short.yaml", YtKey("lazygit", "", "", "en", R, 1)),
    (f"lazygit/video/{R}/lazygit-v0.66.2.yaml", YtKey("lazygit", "", "", "en", R, None)),
])
def test_key_from_path(tmp_path, rel, key):
    assert key_from_path(tmp_path / rel, tmp_path) == key


@pytest.mark.parametrize("rel", [
    "cube/video/en/notarun/x.yaml", "cube/render/en/20261201-100000/x.yaml", "cube/video/en/20261201-100000/x.srt",
    "cube/video/en/20261201-100000/shorts/x.yaml", "cube/series/s1/ep1/x.yaml", "cube",
    "cube/video/en/20261201-100000/a/b/x.yaml",
])
def test_key_from_path_not_a_run_file_is_none(tmp_path, rel):
    assert key_from_path(tmp_path / rel, tmp_path) is None


def test_key_from_path_outside_home_is_none(tmp_path):
    assert key_from_path(tmp_path / "plain" / "x.yaml", tmp_path / "home") is None
    assert key_from_path(tmp_path / "home2" / f"cube/video/en/{R}/x.yaml", tmp_path / "home") is None


def test_key_from_path_resolves_dots_and_case(tmp_path):
    home = tmp_path / "home"
    assert key_from_path(home / "cube" / ".." / "cube" / f"series/s1/ep1/video/en/{R}/x.yaml", home) == \
        YtKey("cube", "s1", "ep1", "en", R, None)
    import os
    if os.name == "nt":
        assert key_from_path(str(home).upper() + f"\\cube\\video\\en\\{R}\\x.yaml", home) is not None


def test_key_from_path_uses_walker_home(tmp_path, monkeypatch):
    monkeypatch.setenv("WALKER_HOME", str(tmp_path / "wh"))
    assert key_from_path(tmp_path / "wh" / f"cube/video/en/{R}/x.yaml") == YtKey("cube", "", "", "en", R, None)


def test_key_from_run_folder(tmp_path):
    assert key_from_run_folder(tmp_path / f"cube/series/s1/ep1/video/hi/{R}", tmp_path) == \
        YtKey("cube", "s1", "ep1", "hi", R, None)
    assert key_from_run_folder(tmp_path / f"cube/video/{R}", tmp_path) == YtKey("cube", "", "", "en", R, None)
    assert key_from_run_folder(tmp_path / f"cube/video/en/{R}/x.mp4", tmp_path) is None
    assert key_from_run_folder(tmp_path / "cube/video/en", tmp_path) is None


@pytest.fixture
def wstore(pg_url):
    migrate_walker(pg_url)
    s = PgStore(pg_url)
    yield s
    s.close()


@pytest.mark.docker
def test_runs_reads_only_synced_and_orders_by_started_at(wstore, pg_url):
    # by run id 230000 is later, but it was minted at +05:30: it started 17:30Z, before 200000 (19:00Z)
    ist = timezone(timedelta(hours=5, minutes=30))
    seed_walker_run(pg_url, "cube", "s1", "ep1", "en", "20261201-230000",
                    started_at=datetime(2026, 12, 1, 23, 0, tzinfo=ist))
    seed_walker_run(pg_url, "cube", "s1", "ep1", "en", "20261201-200000",
                    started_at=datetime(2026, 12, 1, 19, 0, tzinfo=UTC))
    seed_walker_run(pg_url, "cube", "s1", "ep1", "en", "20261202-000000", synced=False)
    seed_walker_run(pg_url, "cube", "s1", "ep1", "hi", "20261203-000000")
    seed_walker_run(pg_url, "cube", "s1", "ep2", "en", "20261203-000000")
    got = runs(wstore, "cube", "s1", "ep1", "en")
    assert [r.key.run_id for r in got] == ["20261201-230000", "20261201-200000"]
    assert got[0].key == YtKey("cube", "s1", "ep1", "en", "20261201-230000", None)
    assert [r.key.lang for r in runs(wstore, "cube", "s1", "ep1", None)] == ["en", "en", "hi"]
    assert langs(wstore, "cube", "s1") == {"en", "hi"} and langs(wstore, "cube", "") == set()


@pytest.mark.docker
def test_runs_carry_files_and_shorts(wstore, pg_url):
    files = {"video/s1-ep1-hi.mp4": b"v", "video/s1-ep1-hi.srt": b"1\n", "video/shorts/s1-ep1-hi-short.mp4": b"a",
             "video/shorts/s1-ep1-hi-short-2.mp4": b"b", "render/timeline.json": b"{}"}
    seed_walker_run(pg_url, "cube", "s1", "ep1", "hi", R, files, shorts=[
        {"number": 1, "title": "One", "rel_path": "video/shorts/s1-ep1-hi-short.mp4", "from_s": 1.0, "to_s": 9.5},
        {"number": 2, "title": "Two", "hook": "h", "why": "w", "rel_path": "video/shorts/s1-ep1-hi-short-2.mp4"},
        {"number": 3, "title": "Three"},
    ], timeline={"sentences": [{"wav": "{render}/audio/1.wav"}]})
    (run,) = runs(wstore, "cube", "s1", "ep1", "hi")
    assert run.file("video").rel_path == "video/s1-ep1-hi.mp4" and run.file("srt").bytes == 2
    assert run.file("short").rel_path == "video/shorts/s1-ep1-hi-short-2.mp4"  # first by path; Shorts go by number
    assert run.file("video").blob_key == blob_key(sha(b"v"))
    assert [(s.number, s.title, s.rel_path) for s in run.shorts] == [
        (1, "One", "video/shorts/s1-ep1-hi-short.mp4"), (2, "Two", "video/shorts/s1-ep1-hi-short-2.mp4"),
        (3, "Three", None)]
    assert (run.shorts[0].start, run.shorts[0].end, run.shorts[1].hook) == (1.0, 9.5, "h")
    assert timeline(wstore, run.key) == {"sentences": [{"wav": "{render}/audio/1.wav"}]}
    assert timeline(wstore, YtKey("cube", "s1", "ep1", "en", R, None)) is None


def _settings(blob_conn):
    conn, container = blob_conn
    return StoreSettings(db_url="x", blob_url=None, blob_connection=conn, container=container)


def _stored(rel: str, data: bytes) -> StoredFile:
    d = sha(data)
    return StoredFile("srt", rel, len(data), d, blob_key(d))


@pytest.mark.docker
def test_download_checks_sha(blob_conn, tmp_path):
    seed_blobs(*blob_conn, {"a": b"hello"})
    b = AzureBlobs(_settings(blob_conn))
    good = _stored("video/x.srt", b"hello")
    assert b.head(good.blob_key) == 5 and b.head(blob_key(sha(b"nope"))) is None
    assert download(b, good, tmp_path / "out" / "x.srt").read_bytes() == b"hello"
    bad = StoredFile("srt", "video/y.srt", 5, sha(b"other"), good.blob_key)
    with pytest.raises(StoreError) as e:
        download(b, bad, tmp_path / "out" / "y.srt")
    assert "video/y.srt" in str(e.value) and "AccountKey" not in str(e.value)
    assert sorted(p.name for p in (tmp_path / "out").iterdir()) == ["x.srt"]  # no .part left behind


@pytest.mark.docker
def test_missing_blob_is_a_store_error(blob_conn, tmp_path):
    b = AzureBlobs(_settings(blob_conn))
    with pytest.raises(StoreError) as e:
        download(b, _stored("video/x.srt", b"never uploaded"), tmp_path / "x.srt")
    assert "AccountKey=Eby8" not in str(e.value) and not list(tmp_path.iterdir())


@pytest.mark.docker
def test_cached_fetch_reuses_cache(blob_conn, tmp_path):
    seed_blobs(*blob_conn, {"a": b"1\n00:00:00,000 --> 00:00:01,000\nhi\n"})
    inner = AzureBlobs(_settings(blob_conn))
    gets = []

    class Counting:
        def head(self, key):
            return inner.head(key)

        def get(self, key, dest):
            gets.append(key)
            inner.get(key, dest)

    f = _stored("video/x.srt", b"1\n00:00:00,000 --> 00:00:01,000\nhi\n")
    p1 = cached(Counting(), f, ".srt")
    p2 = cached(Counting(), f, ".srt")
    assert p1 == p2 and len(gets) == 1 and p1.name == f"{f.sha256}.srt"
    assert p1.is_relative_to(blobs_mod.cache_dir()) and p1.parent.name == f.sha256[:2]
    assert str(tmp_path) in str(p1)  # under the isolated METATUBE_CACHE
    p1.write_bytes(b"1\n00:00:00,000 --> 00:00:01,000\nHI\n")  # same size, changed: fetched again
    assert cached(Counting(), f, ".srt").read_bytes() == b"1\n00:00:00,000 --> 00:00:01,000\nhi\n" and len(gets) == 2


def test_videos_are_never_cached():
    with pytest.raises(ValueError):
        cached(None, _stored("video/x.mp4", b"v"), ".mp4")

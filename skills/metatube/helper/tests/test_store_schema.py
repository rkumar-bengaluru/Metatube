import json
import threading

import psycopg
import pytest

from conftest import migrate_walker
from metatube_helper import cli
from metatube_helper.store.rows import NEEDS, PgStore, plain_error
from metatube_helper.store.settings import StoreError

ROW = ("INSERT INTO metatube.yt_video (channel_id, video_id, subject, series, episode, lang, run_id, sidecar) "
       "VALUES (%s, %s, 'sub', 'ser', 'ep1', 'en', %s, '{}'::jsonb)")


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def store(pg_url):
    s = PgStore(pg_url)
    s.migrate()
    yield s
    s.close()


def _row(store, video_id="abc", run_id="20261201-090000", channel="UCa"):
    store.register_channel(channel, "Alpha")
    with store.transaction() as cur:
        cur.execute(ROW, (channel, video_id, run_id))


def _update(store, sql, params=()):
    with store.transaction() as cur:
        cur.execute(sql, params)


def test_needs_counts_the_migration_files():
    assert NEEDS == 1


@pytest.mark.docker
def test_migrate_creates_schema_once(pg_url):
    s = PgStore(pg_url)
    try:
        assert s.migrate() == [1] and s.migrate() == [] and s.schema("metatube") == (1, 1)
        assert s.schema("walker") is None
    finally:
        s.close()


@pytest.mark.docker
def test_two_migrates_at_once_apply_each_file_once(pg_url):
    results: dict[int, list[int]] = {}
    start = threading.Barrier(2)

    def go(i):
        s = PgStore(pg_url)
        try:
            start.wait()
            results[i] = s.migrate()
        finally:
            s.close()

    threads = [threading.Thread(target=go, args=(i,)) for i in (1, 2)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert sorted(results[1] + results[2]) == [1]


@pytest.mark.docker
def test_check_refuses_missing_walker_schema(store):
    with pytest.raises(StoreError, match="walker store migrate"):
        store.check()


@pytest.mark.docker
def test_check_refuses_missing_metatube_schema(pg_url):
    migrate_walker(pg_url)
    s = PgStore(pg_url)
    try:
        with pytest.raises(StoreError, match="metatube-helper store migrate"):
            s.check()
    finally:
        s.close()


@pytest.mark.docker
def test_check_passes_with_both_schemas(store, pg_url):
    migrate_walker(pg_url)
    store.check()


@pytest.mark.docker
def test_check_refuses_other_compat(store, pg_url):
    migrate_walker(pg_url)
    _update(store, "UPDATE metatube.schema_version SET compat = 2")
    with pytest.raises(StoreError, match="update MetaTube"):
        store.check()
    with pytest.raises(StoreError, match="update MetaTube"):
        store.migrate()


@pytest.mark.docker
def test_check_refuses_walker_of_other_compat(store, pg_url):
    migrate_walker(pg_url)
    _update(store, "UPDATE walker.schema_version SET compat = 2")
    with pytest.raises(StoreError, match="walker store migrate"):
        store.check()


@pytest.mark.docker
def test_newer_version_same_compat_is_fine(store, pg_url):
    migrate_walker(pg_url)
    _update(store, "UPDATE metatube.schema_version SET version = 99")
    _update(store, "UPDATE walker.schema_version SET version = 42")
    store.check()
    assert store.migrate() == []


@pytest.mark.docker
def test_trigger_refuses_changing_or_removing_a_video_id(store):
    _row(store)
    for sql in ("UPDATE metatube.yt_video SET video_id = 'xyz'",
                "UPDATE metatube.yt_video SET video_id = NULL",
                "DELETE FROM metatube.yt_video",
                "UPDATE metatube.yt_video SET run_id = 'other'",
                "UPDATE metatube.yt_video SET episode = 'ep2'",
                "UPDATE metatube.yt_video SET short_number = 2"):
        with pytest.raises(psycopg.errors.RaiseException):
            _update(store, sql)
    _update(store, "UPDATE metatube.yt_video SET sidecar = '{\"title\": \"t\"}'::jsonb, published_at = now()")
    with store.transaction() as cur:
        cur.execute("SELECT video_id, sidecar FROM metatube.yt_video")
        assert cur.fetchall() == [("abc", {"title": "t"})]


@pytest.mark.docker
def test_row_without_video_id_is_free(store):
    _row(store, video_id=None)
    _update(store, "UPDATE metatube.yt_video SET run_id = 'other'")
    _update(store, "DELETE FROM metatube.yt_video")
    _row(store, video_id=None)
    _update(store, "UPDATE metatube.yt_video SET video_id = 'abc'")  # a first id is set freely


@pytest.mark.docker
def test_yt_video_cannot_be_truncated(store):
    _row(store)
    with pytest.raises(psycopg.errors.RaiseException) as e:
        _update(store, "TRUNCATE metatube.yt_video")
    assert str(plain_error(e.value)) == "yt_video cannot be truncated"
    _update(store, "TRUNCATE metatube.yt_daily")  # only yt_video is guarded


@pytest.mark.docker
def test_compat_below_one_also_says_update(store, pg_url):
    migrate_walker(pg_url)
    _update(store, "UPDATE metatube.schema_version SET compat = 0")
    with pytest.raises(StoreError, match="update MetaTube"):
        store.check()


@pytest.mark.docker
def test_channel_cannot_move(store):
    _row(store)
    store.register_channel("UCb", "Beta")
    with pytest.raises(psycopg.errors.RaiseException):
        _update(store, "UPDATE metatube.yt_video SET channel_id = 'UCb'")


@pytest.mark.docker
def test_trigger_allows_replace_only_with_matching_setting(store):
    _row(store)
    with pytest.raises(psycopg.errors.RaiseException):
        with store.transaction() as cur:
            cur.execute("SELECT set_config('metatube.replace_video_id', %s, true)", ("zzz",))
            cur.execute("UPDATE metatube.yt_video SET video_id = 'xyz'")
    with store.transaction() as cur:
        cur.execute("SELECT set_config('metatube.replace_video_id', %s, true)", ("abc",))
        cur.execute("UPDATE metatube.yt_video SET video_id = 'xyz'")
    # the setting was local to that transaction: the new id is guarded again
    with pytest.raises(psycopg.errors.RaiseException):
        _update(store, "UPDATE metatube.yt_video SET video_id = 'abc'")


@pytest.mark.docker
def test_unknown_run_may_be_filled_once(store):
    _row(store, run_id="")
    _update(store, "UPDATE metatube.yt_video SET run_id = '20261201-100000'")
    with pytest.raises(psycopg.errors.RaiseException):
        _update(store, "UPDATE metatube.yt_video SET run_id = '20261202-100000'")


@pytest.mark.docker
def test_episode_rows_are_unique_despite_null_short_number(store):
    _row(store, video_id=None)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _row(store, video_id=None)


@pytest.mark.docker
def test_fk_violation_becomes_plain_message(store):
    with pytest.raises(psycopg.errors.ForeignKeyViolation) as e:
        _update(store, ROW, ("UCx", "abc", "r"))
    msg = str(plain_error(e.value, profile="work"))
    assert msg == "channel UCx is not registered; run channel register --profile work"


@pytest.mark.docker
def test_unique_video_id_and_trigger_become_plain_messages(store):
    _row(store)
    with pytest.raises(psycopg.errors.UniqueViolation) as e:
        with store.transaction() as cur:
            cur.execute(ROW.replace("'ep1'", "'ep2'"), ("UCa", "abc", "r"))
    assert str(plain_error(e.value)) == "video abc is already recorded for another video"
    with pytest.raises(psycopg.errors.RaiseException) as e:
        _update(store, "DELETE FROM metatube.yt_video")
    assert "abc" in str(plain_error(e.value)) and "deleted" in str(plain_error(e.value))
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        _update(store, "INSERT INTO metatube.yt_playlist (channel_id, subject, series, lang, kind, title, "
                       "description, privacy) VALUES ('UCa', 's', 'x', 'en', 'nope', 't', 'd', 'public')")
    assert str(plain_error(e.value)) == "the store refused the write (integrity constraint violation)"


@pytest.mark.docker
def test_register_channel_upserts_title(store):
    store.register_channel("UCa", "Alpha")
    store.register_channel("UCa", "Alpha 2")
    assert store.channels() == {"UCa": "Alpha 2"}


def test_connect_error_never_echoes_url():
    with pytest.raises(StoreError) as e:
        PgStore("postgresql://u:SECRETPW@127.0.0.1:1/x").open()
    assert "SECRETPW" not in str(e.value) and "WALKER_STORE_URL" in str(e.value)


def test_store_status_without_store(capsys):
    code, out = run(capsys, "store", "status")
    assert code == 1 and "store:" in out["error"]


def test_store_status_with_unreachable_store(walker_dir_with, capsys):
    walker_dir_with(config="store: {}\n", env="WALKER_STORE_URL=postgresql://u:SECRETPW@127.0.0.1:1/x\n"
                                              "WALKER_BLOB_URL=http://127.0.0.1:1/devstoreaccount1/c?sig=SECRETSIG\n")
    code, out = run(capsys, "store", "status")
    text = json.dumps(out)
    assert code == 1 and out["metatube"]["usable"] is False and out["container"]["reachable"] is False
    assert out["server"] == "127.0.0.1:1/x" and "SECRETPW" not in text and "SECRETSIG" not in text


@pytest.mark.docker
def test_store_status_json(configured_store, capsys):
    code, out = run(capsys, "store", "status")
    db = configured_store.db_url.rsplit("/", 1)[1]
    assert code == 0
    assert out["server"] == f"127.0.0.1:55432/{db}" and out["metatube"] == {"version": 1, "compat": 1, "usable": True}
    assert out["walker"]["usable"] is True and out["container"]["reachable"] is True
    assert out["sas_days_left"] is None and out["channels"] == []
    assert ":walker@" not in json.dumps(out) and "AccountKey" not in json.dumps(out)


@pytest.mark.docker
def test_store_status_names_missing_container(configured_store, walker_dir_with, capsys):
    walker_dir_with(env=f"WALKER_STORE_URL={configured_store.db_url}\n"
                        f'WALKER_BLOB_CONNECTION="{configured_store.blob_connection}"\nWALKER_BLOB_CONTAINER=nothere\n')
    code, out = run(capsys, "store", "status")
    assert code == 1 and out["container"]["reachable"] is False and "nothere" in out["container"]["reason"]


@pytest.mark.docker
def test_store_migrate_cli(walker_dir_with, pg_url, capsys):
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    assert run(capsys, "store", "migrate") == (0, {"applied": [1], "version": 1})
    assert run(capsys, "store", "migrate") == (0, {"applied": [], "version": 1})

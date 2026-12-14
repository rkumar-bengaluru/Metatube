import json
import threading

import psycopg
import pytest

from conftest import migrate_walker
from store_seed import apply_files

from metatube_helper import cli
from metatube_helper.platforms import youtube
from metatube_helper.store.rows import BY, NEEDS, PgStore, plain_error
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
    assert NEEDS == 2  # 3 after 0003


@pytest.mark.docker
def test_migrate_creates_schema_once(pg_url):
    s = PgStore(pg_url)
    try:
        assert s.migrate() == {"applied": [1, 2]} and s.migrate() == {"applied": []}
        assert s.schema("metatube") == (2, 1) and s.schema("walker") is None
    finally:
        s.close()


NEUTRAL = ("destination", "pin", "collection", "publication_daily", "publication_traffic", "publication_retention")


@pytest.mark.docker
def test_0002_creates_beside_yt(pg_url):
    apply_files(pg_url, [1])
    s = PgStore(pg_url)
    try:
        assert s.schema("metatube") == (1, 1)
        assert s.migrate() == {"applied": [2]} and s.schema("metatube") == (2, 1)
        with s.transaction() as cur:
            cur.execute("SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                        "WHERE n.nspname = 'metatube' AND c.relname = 'yt_video'")
            assert cur.fetchone() == ("r",)  # still a table, nothing moved
            for table in NEUTRAL:
                cur.execute(f"SELECT count(*) FROM metatube.{table}")
                assert cur.fetchone() == (0,), table
            # Walker and Studio tell the cutover by publication: at (2, 1) they see a store before it
            cur.execute("SELECT to_regclass('metatube.publication'), to_regclass('metatube.publication_revision')")
            assert cur.fetchone() == (None, None)
    finally:
        s.close()


def _metatube_problem_0_7_1(found):
    """0.7.1's check, as it was (COMPAT 1, NEEDS 1)."""
    if found is None:
        return "the metatube schema is missing", "run metatube-helper store migrate"
    version, compat = found
    if compat != 1:
        return f"compat {compat}", "update MetaTube"
    if version < 1:
        return f"version {version}", "run metatube-helper store migrate"
    return None


@pytest.mark.docker
def test_0_7_1_still_works_at_2_1(store):
    assert store.schema("metatube") == (2, 1)
    assert _metatube_problem_0_7_1(store.schema("metatube")) is None
    with store.transaction() as cur:  # 0.7.1's own SQL
        cur.execute("INSERT INTO metatube.channel (channel_id, title) VALUES (%s, %s) "
                    "ON CONFLICT (channel_id) DO UPDATE SET title = EXCLUDED.title", ("UCa", "Alpha"))
        cur.execute(ROW, ("UCa", "abc", "20261201-090000"))
        cur.execute("SELECT video_id FROM metatube.yt_video")
        assert cur.fetchall() == [("abc",)]


@pytest.mark.docker
def test_times_python_and_sql_agree(store):
    for zone in (None, "Asia/Kolkata"):
        with store.transaction() as cur:
            if zone:
                cur.execute("SELECT set_config('TimeZone', %s, true)", (zone,))
            for case in youtube.TIME_CASES:
                cur.execute("SELECT metatube.ts_or_null(%s)", (case,))
                assert cur.fetchone()[0] == youtube.offset_time(case), (zone, case)
    assert any(youtube.offset_time(c) for c in youtube.TIME_CASES)  # the cases hold times as well as non-times


@pytest.mark.docker
def test_migrate_maps_deadlock_and_lock_timeout(pg_url, monkeypatch):
    apply_files(pg_url, [1])
    for error in (psycopg.errors.DeadlockDetected, psycopg.errors.LockNotAvailable):
        def refuse(self, conn, files, lock_timeout, error=error):
            raise error()

        monkeypatch.setattr(PgStore, "_apply_pending", refuse)
        s = PgStore(pg_url)
        try:
            with pytest.raises(StoreError) as e:
                s.migrate()
            assert str(e.value) == "another MetaTube is writing to the store; try again"
        finally:
            s.close()
        with psycopg.connect(pg_url, autocommit=True) as other:
            assert other.execute("SELECT pg_try_advisory_lock(hashtext('metatube.migrate'))").fetchone() == (True,)
        s = PgStore(pg_url)
        try:
            assert s.schema("metatube") == (1, 1)
        finally:
            s.close()


@pytest.mark.docker
def test_migrate_sets_lock_timeout_for_its_transaction(pg_url, monkeypatch):
    seen = []
    real = PgStore._apply_pending

    def spy(self, conn, files, lock_timeout):
        real(self, conn, files, lock_timeout)
        seen.append(lock_timeout)

    monkeypatch.setattr(PgStore, "_apply_pending", spy)
    s = PgStore(pg_url)
    try:
        assert s.migrate(lock_timeout="5s") == {"applied": [1, 2]} and seen == ["5s"]
        assert s.open().execute("SHOW lock_timeout").fetchone()[0] in ("0", "0ms")  # LOCAL: gone after the commit
    finally:
        s.close()


@pytest.mark.docker
def test_register_destination_upserts_title(store):
    first = store.register_destination("youtube", "UCa", "Alpha")
    assert store.register_destination("youtube", "UCa", "Alpha 2") == first
    other = store.register_destination("linkedin", "UCa", "Alpha on LinkedIn")
    assert other != first
    assert store.destinations() == [("linkedin", "UCa", "Alpha on LinkedIn"), ("youtube", "UCa", "Alpha 2")]


@pytest.mark.docker
def test_channels_are_youtube_destinations(store):
    store.register_channel("UCa", "Alpha")
    store.register_destination("linkedin", "urn:li:person:1", "Me")
    assert store.channels() == {"UCa": "Alpha"}
    assert ("linkedin", "urn:li:person:1", "Me") in store.destinations()


@pytest.mark.docker
def test_destination_platform_is_checked(store):
    with pytest.raises(StoreError, match="integrity constraint violation"):
        store.register_destination("myspace", "x", "X")


@pytest.mark.docker
def test_transaction_names_its_writer(store):
    assert BY.startswith("metatube-helper ") and " on " in BY
    with store.transaction() as cur:
        cur.execute("SELECT current_setting('metatube.by', true)")
        assert cur.fetchone() == (BY,)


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
    assert sorted([results[1]["applied"], results[2]["applied"]]) == [[], [1, 2]]
    s = PgStore(pg_url)
    try:
        assert s.schema("metatube") == (2, 1)
    finally:
        s.close()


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
def test_compat_2_says_update(store, pg_url):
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
    assert store.migrate() == {"applied": []}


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
    assert out["server"] == f"127.0.0.1:55432/{db}" and out["metatube"] == {"version": 2, "compat": 1, "usable": True}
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
    assert run(capsys, "store", "migrate") == (0, {"applied": [1, 2], "version": 2})
    assert run(capsys, "store", "migrate") == (0, {"applied": [], "version": 2})


@pytest.mark.docker
def test_neutral_keys_become_plain_messages(store):
    store.register_destination("youtube", "UCa", "Alpha")
    coll = ("INSERT INTO metatube.collection (destination_id, platform, subject, series, lang, kind, platform_id, "
            "title, description) SELECT id, 'youtube', 's', %s, 'en', 'episodes', 'PL1', 't', 'd' "
            "FROM metatube.destination")
    _update(store, coll, ("x",))
    with pytest.raises(psycopg.errors.UniqueViolation) as e:
        _update(store, coll, ("y",))
    assert str(plain_error(e.value)) == "playlist PL1 is already recorded for another series"
    # publication comes with 0003: a stand-in with its post key and its named check
    with pytest.raises(psycopg.errors.UniqueViolation) as e, store.transaction() as cur:
        cur.execute("CREATE TEMP TABLE publication (platform text, post_id text, UNIQUE (platform, post_id)) "
                    "ON COMMIT DROP")
        cur.execute("INSERT INTO publication VALUES ('youtube', 'abc'), ('youtube', 'abc')")
    assert str(plain_error(e.value)) == "video abc is already recorded for another video"
    with pytest.raises(psycopg.errors.CheckViolation) as e, store.transaction() as cur:
        cur.execute("CREATE TEMP TABLE publication (post_id text, status text, CONSTRAINT "
                    "publication_draft_iff_no_post CHECK ((post_id IS NULL) = (status = 'draft'))) ON COMMIT DROP")
        cur.execute("INSERT INTO publication VALUES (NULL, 'live')")
    assert str(plain_error(e.value)) == "a publication without a post id is a draft, and one with a post id is not"
    with pytest.raises(psycopg.errors.UniqueViolation) as e:  # an analytics key holds post_id among others
        _update(store, "INSERT INTO metatube.publication_daily (platform, post_id, day) VALUES "
                       "('youtube', 'abc', '2027-01-01'), ('youtube', 'abc', '2027-01-01')")
    assert str(plain_error(e.value)) == "the store refused the write (integrity constraint violation)"

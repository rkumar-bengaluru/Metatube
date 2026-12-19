import json
import threading

import psycopg
import pytest
from conftest import migrate_walker
from store_seed import apply_files, seed_publication

from metatube_helper import cli
from metatube_helper.platforms import youtube
from metatube_helper.store.rows import (
    BY,
    MIGRATE,
    NEEDS,
    PgStore,
    metatube_problem,
    plain_error,
)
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


def _update(store, sql, params=()):
    with store.transaction() as cur:
        cur.execute(sql, params)


def test_needs_counts_the_migration_files():
    assert NEEDS == 4


@pytest.mark.docker
def test_migrate_creates_schema_once(pg_url):
    s = PgStore(pg_url)
    try:
        assert s.migrate()["applied"] == [1, 2, 3, 4] and s.migrate() == {"applied": []}
        assert s.schema("metatube") == (4, 2) and s.schema("walker") is None
    finally:
        s.close()


NEUTRAL = ("destination", "pin", "collection", "publication_daily", "publication_traffic", "publication_retention")


@pytest.mark.docker
def test_0002_creates_beside_yt(pg_url):
    apply_files(pg_url, [1, 2])  # a store migrated at Task 2's commit, or by a run of 0002 alone
    s = PgStore(pg_url)
    try:
        assert s.schema("metatube") == (2, 1)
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
def test_0_7_1_still_works_at_2_1(pg_url):
    apply_files(pg_url, [1, 2])
    s = PgStore(pg_url)
    try:
        assert s.schema("metatube") == (2, 1)
        assert _metatube_problem_0_7_1(s.schema("metatube")) is None
        with s.transaction() as cur:  # 0.7.1's own SQL
            cur.execute("INSERT INTO metatube.channel (channel_id, title) VALUES (%s, %s) "
                        "ON CONFLICT (channel_id) DO UPDATE SET title = EXCLUDED.title", ("UCa", "Alpha"))
            cur.execute(ROW, ("UCa", "abc", "20261201-090000"))
            cur.execute("SELECT video_id FROM metatube.yt_video")
            assert cur.fetchall() == [("abc",)]
    finally:
        s.close()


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
        seen.append(lock_timeout)
        return real(self, conn, files, lock_timeout)

    monkeypatch.setattr(PgStore, "_apply_pending", spy)
    s = PgStore(pg_url)
    try:
        assert s.migrate(lock_timeout="5s")["applied"] == [1, 2, 3, 4] and seen == ["5s"]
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
    assert sorted([results[1]["applied"], results[2]["applied"]]) == [[], [1, 2, 3, 4]]
    s = PgStore(pg_url)
    try:
        assert s.schema("metatube") == (4, 2)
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
def test_compat_3_says_update(store, pg_url):
    migrate_walker(pg_url)
    _update(store, "UPDATE metatube.schema_version SET compat = 3")
    with pytest.raises(StoreError, match="update MetaTube"):
        store.check()
    with pytest.raises(StoreError, match="update MetaTube"):
        store.migrate()
    with pytest.raises(StoreError, match="update MetaTube"):
        store.preview()


@pytest.mark.docker
def test_compat_1_says_migrate(pg_url):
    s = PgStore(pg_url)
    try:
        for files in ([1], [2]):  # a 0.7.1 store, then one at (2, 1)
            apply_files(pg_url, files)
            why, step = metatube_problem(s.schema("metatube"))
            assert step == MIGRATE and "cutover" in why and "compat 1" in why
    finally:
        s.close()


def test_compat_1_past_the_cutover_says_update():
    why, step = metatube_problem((3, 1))  # impossible: migrate would refuse it, so migrate is not the answer
    assert step.startswith("update MetaTube") and "compat 1" in why


@pytest.mark.docker
def test_compat_below_one_also_says_update(store, pg_url):
    migrate_walker(pg_url)
    _update(store, "UPDATE metatube.schema_version SET compat = 0")
    with pytest.raises(StoreError, match="update MetaTube"):
        store.check()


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
    assert out["server"] == f"127.0.0.1:55432/{db}" and out["metatube"] == {"version": 4, "compat": 2, "usable": True}
    assert out["walker"]["usable"] is True and out["container"]["reachable"] is True
    assert out["sas_days_left"] is None and out["channels"] == [] and out["destinations"] == []
    assert ":walker@" not in json.dumps(out) and "AccountKey" not in json.dumps(out)


@pytest.mark.docker
def test_store_status_lists_destinations(configured_store, capsys):
    PgStore(configured_store.db_url).register_destination("youtube", "UCa", "Alpha")
    code, out = run(capsys, "store", "status")
    assert code == 0 and out["destinations"] == [{"platform": "youtube", "account_id": "UCa", "title": "Alpha"}]
    assert out["channels"] == [{"channel_id": "UCa", "title": "Alpha"}]


@pytest.mark.docker
@pytest.mark.parametrize("files", [[1], [1, 2]])
def test_store_status_on_a_compat_1_store(walker_dir_with, pg_url, capsys, files):
    apply_files(pg_url, files)
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    code, out = run(capsys, "store", "status")
    assert code == 1 and out["metatube"]["usable"] is False and out["metatube"]["compat"] == 1
    assert out["metatube"]["next_step"] == "run metatube-helper store migrate"
    assert out["channels"] == [] and out["destinations"] == []


@pytest.mark.docker
def test_store_status_names_missing_container(configured_store, walker_dir_with, capsys):
    walker_dir_with(env=f"WALKER_STORE_URL={configured_store.db_url}\n"
                        f'WALKER_BLOB_CONNECTION="{configured_store.blob_connection}"\nWALKER_BLOB_CONTAINER=nothere\n')
    code, out = run(capsys, "store", "status")
    assert code == 1 and out["container"]["reachable"] is False and "nothere" in out["container"]["reason"]


@pytest.mark.docker
def test_store_migrate_cli(walker_dir_with, pg_url, capsys):
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    code, out = run(capsys, "store", "migrate")
    assert code == 0 and out["applied"] == [1, 2, 3, 4] and out["version"] == 4 and "cutover" in out
    assert run(capsys, "store", "migrate") == (0, {"applied": [], "version": 4})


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
    with pytest.raises(psycopg.errors.UniqueViolation) as e:  # an analytics key holds post_id among others
        _update(store, "INSERT INTO metatube.publication_daily (platform, post_id, day) VALUES "
                       "('youtube', 'abc', '2027-01-01'), ('youtube', 'abc', '2027-01-01')")
    assert str(plain_error(e.value)) == "the store refused the write (integrity constraint violation)"


# -- publication: the guard and the revisions (a store at (3, 2)) -------------------------------------------------

RUN = "20261201-090000"
SHA = "a" * 64


def _pub(store, post_id="abc", *, episode="ep1", run_id=RUN, channel="UCa", sidecar=None, **kw):
    return seed_publication(store.url, channel, subject="sub", series="ser", episode=episode, run_id=run_id,
                            post_id=post_id, sidecar={"title": "t"} if sidecar is None else sidecar, **kw)


def _refused(store, sql, params=(), setting=None):
    """The guard's words for a refused statement (plain_error drops the `metatube: ` prefix)."""
    with pytest.raises(psycopg.errors.RaiseException) as e, store.transaction() as cur:
        if setting:
            cur.execute("SELECT set_config('metatube.remove_post_id', %s, true)", (setting,))
        cur.execute(sql, params)
    return str(plain_error(e.value))


def _revisions(store, pid):
    with store.transaction() as cur:
        cur.execute("SELECT kind, changed, post_id, title, description, tags, platform_meta, by "
                    "FROM metatube.publication_revision WHERE publication_id = %s ORDER BY id", (pid,))
        return cur.fetchall()


def _row_values(store, pid):
    with store.transaction() as cur:
        cur.execute("SELECT post_id, title, description, tags, platform_meta FROM metatube.publication "
                    "WHERE id = %s", (pid,))
        return cur.fetchone()


INSERT_RAW = ("INSERT INTO metatube.publication (destination_id, platform, subject, lang, run_id, post_id, status, "
              "rendition_id) SELECT id, platform, 'raw', 'en', 'r', %s, %s, %s FROM metatube.destination "
              "WHERE platform = %s")


@pytest.mark.docker
def test_post_id_never_changes_or_goes(store):
    _pub(store)
    assert _refused(store, "UPDATE metatube.publication SET post_id = 'xyz'") == "post abc cannot be changed or removed"
    assert (_refused(store, "UPDATE metatube.publication SET post_id = NULL, status = 'draft'")
            == "post abc cannot be changed or removed")
    assert _refused(store, "DELETE FROM metatube.publication") == "post abc cannot be deleted"


@pytest.mark.docker
def test_draft_is_free_but_stays_a_draft(store):
    pid = _pub(store, post_id=None)
    _update(store, "UPDATE metatube.publication SET title = 'new', run_id = 'other'")
    assert (_refused(store, "UPDATE metatube.publication SET status = 'live'")
            == f"draft {pid} has no post id, so its status stays draft")
    _update(store, "DELETE FROM metatube.publication")
    with pytest.raises(psycopg.errors.CheckViolation) as e:
        _update(store, INSERT_RAW, (None, "live", None, "youtube"))
    assert str(plain_error(e.value)) == "a publication without a post id is a draft, and one with a post id is not"


@pytest.mark.docker
def test_publication_cannot_be_truncated(store):
    _pub(store)
    for sql in ("TRUNCATE metatube.publication CASCADE",
                "TRUNCATE metatube.publication, metatube.publication_revision"):
        with pytest.raises(psycopg.errors.RaiseException) as e:
            _update(store, sql)
        assert str(plain_error(e.value)) == "publication cannot be truncated"
    with store.transaction() as cur:
        cur.execute("SELECT post_id FROM metatube.publication")
        assert cur.fetchall() == [("abc",)]


@pytest.mark.docker
def test_key_cannot_move(store):
    _pub(store)
    _pub(store, post_id="def", channel="UCb")  # a second YouTube destination
    moved = "post abc cannot be moved to another destination, key or run"
    for change in ("destination_id = (SELECT id FROM metatube.destination WHERE account_id = 'UCb')",
                   "subject = 'other'", "series = 'other'", "episode = 'ep2'", "lang = 'hi'", "short_number = 1",
                   f"rendition_id = '{SHA}'", "run_id = 'other'"):
        assert _refused(store, f"UPDATE metatube.publication SET {change} WHERE post_id = 'abc'") == moved, change


@pytest.mark.docker
def test_unknown_run_may_be_filled_once(store):
    _pub(store, run_id="")
    _update(store, "UPDATE metatube.publication SET run_id = '20261201-100000'")
    assert (_refused(store, "UPDATE metatube.publication SET run_id = '20261202-100000'")
            == "post abc cannot be moved to another destination, key or run")


@pytest.mark.docker
def test_removed_only_with_setting_and_then_frozen(store):
    _pub(store)
    remove = "UPDATE metatube.publication SET status = 'removed'"
    assert _refused(store, remove) == "post abc can be removed only by replace-deleted"
    assert _refused(store, remove, setting="zzz") == "post abc can be removed only by replace-deleted"
    with store.transaction() as cur:
        cur.execute("SELECT set_config('metatube.remove_post_id', %s, true)", ("abc",))
        cur.execute(remove)
    for sql in ("UPDATE metatube.publication SET title = 'again'", "UPDATE metatube.publication SET status = 'live'",
                "DELETE FROM metatube.publication"):
        assert "abc" in _refused(store, sql, setting="abc")
    assert _refused(store, "UPDATE metatube.publication SET title = 'x'") == "post abc was removed and cannot change"


@pytest.mark.docker
def test_key_unique_among_rows_not_removed(store):
    _pub(store)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _pub(store, post_id="def")
    with pytest.raises(psycopg.errors.UniqueViolation):  # drafts too: short_number and rendition_id NULLS NOT DISTINCT
        _pub(store, post_id=None)
    with store.transaction() as cur:
        cur.execute("SELECT set_config('metatube.remove_post_id', 'abc', true)")
        cur.execute("UPDATE metatube.publication SET status = 'removed'")
    _pub(store, post_id="def")
    with store.transaction() as cur:
        cur.execute("SELECT post_id, status FROM metatube.publication ORDER BY id")
        assert cur.fetchall() == [("abc", "removed"), ("def", "live")]


@pytest.mark.docker
def test_post_id_unique_per_platform(store):
    _pub(store)
    with pytest.raises(psycopg.errors.UniqueViolation):
        _pub(store, episode="ep2")
    store.register_destination("linkedin", "urn:li:person:1", "Me")
    _update(store, INSERT_RAW, ("abc", "live", None, "linkedin"))  # the same id on another platform


@pytest.mark.docker
def test_rendition_id_must_be_a_sha256(store):
    store.register_destination("youtube", "UCa", "Alpha")
    with pytest.raises(psycopg.errors.CheckViolation):
        _update(store, INSERT_RAW, ("abc", "live", "nope", "youtube"))
    _update(store, INSERT_RAW, ("abc", "live", SHA, "youtube"))


@pytest.mark.docker
def test_revision_kinds_and_changed(store):
    pid = _pub(store, post_id=None, sidecar={"title": "t", "privacy": "private"})
    assert _revisions(store, pid) == []
    steps = [
        ("post_id = 'abc', status = 'live', title = 't2'", ("posted", [])),
        ("title = 't3'", ("edited", ["title"])),
        ("platform_meta = platform_meta || '{\"privacy\": \"public\"}'", ("edited", ["platform_meta"])),
        ("platform_meta = '{\"privacy\": \"unlisted\"}', title = 't4'", ("edited", ["title", "platform_meta"])),
        ("posted_at = now()", None),
        ("url = 'https://example.com/x'", None),
        ("metadata_updated_at = now()", None),
    ]
    for change, expect in steps:
        before = len(_revisions(store, pid))
        _update(store, f"UPDATE metatube.publication SET {change}")
        revs = _revisions(store, pid)
        if expect is None:
            assert len(revs) == before, change
            continue
        assert len(revs) == before + 1 and revs[-1][:2] == expect, change
        assert revs[-1][2:7] == _row_values(store, pid), change  # the row's values after the change


@pytest.mark.docker
def test_promotion_writes_no_revision(store):
    pid = _pub(store, sidecar={"title": "t", "publish_at": "2099-01-01T00:00:00Z"})
    with store.transaction() as cur:
        cur.execute("SELECT status FROM metatube.publication")
        assert cur.fetchone() == ("scheduled",)
    assert [r[0] for r in _revisions(store, pid)] == ["posted"]
    _update(store, "UPDATE metatube.publication SET status = 'live'")
    assert [r[0] for r in _revisions(store, pid)] == ["posted"]


@pytest.mark.docker
def test_revision_by(store):
    pid = _pub(store)
    _update(store, "UPDATE metatube.publication SET title = 'by metatube'")
    assert _revisions(store, pid)[-1][7] == BY
    conn = store.open()  # the same session: metatube.by was defined there and reads '' now
    assert conn.execute("SELECT current_setting('metatube.by', true), session_user").fetchone()[0] == ""
    conn.execute("UPDATE metatube.publication SET description = 'autocommit'")
    by = _revisions(store, pid)[-1][7]
    assert by == conn.execute("SELECT session_user").fetchone()[0] and by != ""


@pytest.mark.docker
def test_revisions_are_append_only(store):
    pid = _pub(store)
    for sql in ("UPDATE metatube.publication_revision SET title = 'x'", "DELETE FROM metatube.publication_revision",
                "TRUNCATE metatube.publication_revision"):
        with pytest.raises(psycopg.errors.RaiseException) as e:
            _update(store, sql)
        assert "revision" in str(plain_error(e.value))
    _update(store, "INSERT INTO metatube.publication_revision (publication_id, kind, post_id, platform_meta, changed, "
                   "by) VALUES (%s, 'applied', 'abc', '{}', '{title}', 'test')", (pid,))
    assert [r[0] for r in _revisions(store, pid)] == ["posted", "applied"]


@pytest.mark.docker
def test_unique_post_id_becomes_plain_message(store):
    _pub(store)
    with pytest.raises(psycopg.errors.UniqueViolation) as e:
        _pub(store, episode="ep2")
    assert str(plain_error(e.value)) == "video abc is already recorded for another video"

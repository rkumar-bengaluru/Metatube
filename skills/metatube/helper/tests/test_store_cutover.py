"""Migration 0003, the cutover: every yt_* row moves into the neutral tables in one transaction, checked by count,
with nothing lost to a concurrent 0.7.1; the read-only yt_video view for Walker 1.0.1; the lock-free dry run."""

import json
import threading
import time

import psycopg
import pytest
from store_seed import (
    V1_LIVE,
    V1_ORPHAN,
    V1_RUN,
    V1_SCHEDULED,
    apply_files,
    fingerprint,
    seed_v1,
)

from metatube_helper import cli
from metatube_helper.platforms import Metadata, youtube
from metatube_helper.store import cutover
from metatube_helper.store.publications import PROMOTE_DUE
from metatube_helper.store.rows import MIGRATIONS, PgStore
from metatube_helper.store.settings import StoreError

YT_TABLES = ("channel", "yt_video", "yt_pin", "yt_playlist", "yt_daily", "yt_traffic", "yt_retention")
# Walker 1.0.1's published() and Walker 2.0's, verbatim
WALKER_1_0_1 = ("SELECT 1 FROM metatube.yt_video WHERE subject = %s AND series = %s "
                "AND episode = %s AND lang = %s AND run_id = %s AND video_id IS NOT NULL LIMIT 1")
WALKER_2_0 = ("SELECT 1 FROM metatube.publication WHERE subject = %s AND series = %s "
              "AND episode = %s AND lang = %s AND run_id = %s "
              "AND status IN ('scheduled', 'live') LIMIT 1")


def _migrate(url, **kw):
    s = PgStore(url)
    try:
        return s.migrate(**kw)
    finally:
        s.close()


def _schema(url):
    s = PgStore(url)
    try:
        return s.schema("metatube")
    finally:
        s.close()


def _q(url, sql, params=()):
    with psycopg.connect(url, autocommit=True) as conn:
        cur = conn.execute(sql, params)
        return cur.fetchall() if cur.description else None


def _yt_rows(url) -> dict:
    """Every yt_* table's rows, in a fixed order: the store before a cutover that must leave it untouched."""
    return {t: _q(url, f"SELECT * FROM metatube.{t} ORDER BY 1, 2") for t in YT_TABLES}


def _exists(url, name) -> bool:
    return _q(url, "SELECT to_regclass(%s)", (f"metatube.{name}",))[0][0] is not None


def _cut(url) -> dict:
    seed_v1(url)
    return _migrate(url)


def _published(url, sql, episode, run_id=V1_RUN):
    return bool(_q(url, sql, ("sub", "ser", episode, "en", run_id)))


def _wait_for_lock_wait(url, timeout=10.0):
    """Block until some backend waits on a lock (the migrate behind another writer)."""
    end = time.monotonic() + timeout
    while time.monotonic() < end:
        if _q(url, "SELECT count(*) FROM pg_locks WHERE NOT granted")[0][0]:
            return
        time.sleep(0.05)
    raise AssertionError("no backend waited on a lock")


def _in_thread(fn):
    out: dict = {}

    def go():
        try:
            out["value"] = fn()
        except Exception as e:  # noqa: BLE001 - handed to the test
            out["error"] = e

    t = threading.Thread(target=go)
    t.start()
    return t, out


def test_0003_starts_with_the_lock_migrate_takes():
    text = (MIGRATIONS / "0003_cutover.sql").read_text(encoding="utf-8")
    body = [line for line in text.splitlines() if line.strip() and not line.startswith("--")]
    first = "\n".join(body)
    assert first[:first.index(";") + 1] == cutover.LOCK


@pytest.mark.docker
def test_stepwise_equals_straight_through(pg_url, pg_url_2):
    seed_v1(pg_url)
    apply_files(pg_url, [2])
    assert _schema(pg_url) == (2, 1)
    assert _migrate(pg_url)["applied"] == [3, 4]
    seed_v1(pg_url_2)
    assert _migrate(pg_url_2)["applied"] == [2, 3, 4]
    a, b = fingerprint(pg_url), fingerprint(pg_url_2)
    assert a.keys() == b.keys()
    for k in a:
        assert a[k] == b[k], k
    assert a["rows:publication"] and a["rows:publication_revision"]


@pytest.mark.docker
def test_old_tables_gone_view_left(pg_url):
    _cut(pg_url)
    for name in ("channel", "yt_pin", "yt_playlist", "yt_daily", "yt_traffic", "yt_retention"):
        assert not _exists(pg_url, name), name
    assert _q(pg_url, "SELECT relkind FROM pg_class WHERE oid = 'metatube.yt_video'::regclass") == [("v",)]
    assert _q(pg_url, "SELECT count(*) FROM pg_proc p JOIN pg_namespace n ON n.oid = p.pronamespace "
                      "WHERE n.nspname = 'metatube' AND p.proname LIKE 'yt_video%%'") == [(0,)]
    assert _schema(pg_url) == (4, 2)


@pytest.mark.docker
def test_yt_video_view_is_read_only(pg_url):
    _cut(pg_url)
    for sql in ("INSERT INTO metatube.yt_video VALUES ('s', '', '', 'en', 'r', 'v')",
                "UPDATE metatube.yt_video SET video_id = 'x'", "DELETE FROM metatube.yt_video"):
        with pytest.raises(psycopg.Error):
            _q(pg_url, sql)


@pytest.mark.docker
def test_walker_1_0_1_query_reads_the_view(pg_url):
    _cut(pg_url)
    assert _published(pg_url, WALKER_1_0_1, "ep1")  # live
    assert _published(pg_url, WALKER_1_0_1, "ep4")  # scheduled
    assert not _published(pg_url, WALKER_1_0_1, "ep2")  # a draft
    with psycopg.connect(pg_url, autocommit=True) as conn, conn.transaction():
        conn.execute("SELECT set_config('metatube.remove_post_id', 'vidD', true)")
        conn.execute("UPDATE metatube.publication SET status = 'removed' WHERE post_id = 'vidD'")
    assert not _published(pg_url, WALKER_1_0_1, "ep6")  # removed
    with psycopg.connect(pg_url, autocommit=True) as conn:
        # a store's spread of subjects, and its statistics: on nine rows of one subject the planner rightly
        # prefers the post id index, whose order saves the DISTINCT's sort
        conn.execute("INSERT INTO metatube.publication (destination_id, platform, subject, lang, run_id, post_id, "
                     "status) SELECT 1, 'youtube', 's' || g, 'en', 'r', 'p' || g, 'live' "
                     "FROM generate_series(1, 300) g")
        conn.execute("ANALYZE metatube.publication")
        conn.execute("SET enable_seqscan = off")
        plan = "\n".join(r[0] for r in conn.execute("EXPLAIN " + WALKER_1_0_1, ("sub", "ser", "ep1", "en", V1_RUN)))
    assert "publication_run" in plan


@pytest.mark.docker
def test_promote_due_uses_its_index(pg_url):
    _cut(pg_url)
    with psycopg.connect(pg_url, autocommit=True) as conn:
        conn.execute("SET enable_seqscan = off")
        plan = "\n".join(r[0] for r in conn.execute("EXPLAIN " + PROMOTE_DUE))
    assert "publication_scheduled" in plan


def _metatube_problem_0_7_1(found):
    """0.7.1's metatube_problem, copied (COMPAT 1, NEEDS 1, MIGRATE as it was)."""
    compat_, needs, migrate = 1, 1, "run metatube-helper store migrate"
    if found is None:
        return "the metatube schema is missing", migrate
    version, compat = found
    if compat != compat_:
        return (f"the metatube schema is compat {compat}, this MetaTube reads compat {compat_}",
                "update MetaTube (another, incompatible release migrated the store)")
    if version < needs:
        return f"the metatube schema is version {version}, this MetaTube needs {needs} or newer", migrate
    return None


@pytest.mark.docker
def test_0_7_1_refuses_after_cutover(pg_url):
    _cut(pg_url)
    why, step = _metatube_problem_0_7_1(_schema(pg_url))
    assert "compat 2" in why and step.startswith("update MetaTube")


@pytest.mark.docker
def test_write_in_flight_is_not_lost(pg_url):
    seed_v1(pg_url)
    with psycopg.connect(pg_url) as b:  # 0.7.1 on another machine, mid-transaction
        b.execute("UPDATE metatube.yt_video SET sidecar = jsonb_set(sidecar, '{title}', '\"Late title\"'), "
                  "sidecar_updated_at = now() WHERE video_id = 'vidA1'")
        b.execute("INSERT INTO metatube.yt_daily (video_id, day, views) VALUES ('vidA1', '2026-12-03', 5) "
                  "ON CONFLICT (video_id, day) DO UPDATE SET views = EXCLUDED.views")
        t, out = _in_thread(lambda: _migrate(pg_url))
        t.join(1.0)
        assert t.is_alive()  # the cutover waits for the write in flight
        b.commit()
    t.join(30)
    assert "error" not in out and out["value"]["applied"] == [2, 3, 4]
    assert _q(pg_url, "SELECT title FROM metatube.publication WHERE post_id = 'vidA1'") == [("Late title",)]
    assert _q(pg_url, "SELECT views FROM metatube.publication_daily WHERE post_id = 'vidA1' "
                      "AND day = '2026-12-03'") == [(5,)]
    report = out["value"]["cutover"]
    assert report["after"]["publication_daily"] == report["before"]["yt_daily"] == 4


@pytest.mark.docker
def test_lock_timeout_says_try_again(pg_url):
    seed_v1(pg_url)
    before = _yt_rows(pg_url)
    with psycopg.connect(pg_url) as b:
        b.execute("UPDATE metatube.yt_pin SET pin_run = pin_run")
        with pytest.raises(StoreError) as e:
            _migrate(pg_url, lock_timeout="1s")
        b.rollback()
    assert str(e.value) == "another MetaTube is writing to the store; try again"
    assert _schema(pg_url) == (1, 1) and not _exists(pg_url, "publication") and _yt_rows(pg_url) == before


@pytest.mark.docker
def test_reverse_order_locks_smoke(pg_url):
    expected = seed_v1(pg_url)
    before = _yt_rows(pg_url)
    with psycopg.connect(pg_url) as b:
        b.execute("SET deadlock_timeout = '100ms'")
        b.execute("LOCK TABLE metatube.yt_retention IN ROW EXCLUSIVE MODE")  # B starts at the end of the list
        t, out = _in_thread(lambda: _migrate(pg_url, lock_timeout="5s"))
        _wait_for_lock_wait(pg_url)  # the migrate holds channel ... yt_traffic and waits on yt_retention
        b_aborted = False
        try:
            for table in reversed(YT_TABLES[:-1]):
                b.execute(f"LOCK TABLE metatube.{table} IN ROW EXCLUSIVE MODE")
        except psycopg.errors.DeadlockDetected:
            b_aborted = True
        b.rollback()
        t.join(30)
    if "error" in out:  # Postgres aborted the migrate: the store is untouched
        assert not b_aborted and str(out["error"]) == "another MetaTube is writing to the store; try again"
        assert _schema(pg_url) == (1, 1) and _yt_rows(pg_url) == before
    else:  # it aborted B: the store is fully cut over, no row lost
        assert b_aborted and _schema(pg_url) == (4, 2)
        assert out["value"]["cutover"]["before"] == expected


@pytest.mark.docker
def test_every_row_accounted_for(pg_url):
    expected = seed_v1(pg_url)
    report = _migrate(pg_url)["cutover"]
    before, after = report["before"], report["after"]
    assert before == expected
    pairs = {"destination": "channel", "publication": "yt_video", "publication_revision": "yt_video_with_id",
             "pin": "yt_pin", "collection": "yt_playlist", "publication_daily": "yt_daily",
             "publication_traffic": "yt_traffic", "publication_retention": "yt_retention"}
    for new, old in pairs.items():
        assert after[new] == before[old], new
    assert sum(after[f"publication_{s}"] for s in ("draft", "scheduled", "live", "removed")) == after["publication"]


@pytest.mark.docker
def test_rows_map_column_by_column(pg_url):
    seed_v1(pg_url)
    old = _q(pg_url, "SELECT channel_id, subject, series, episode, lang, run_id, short_number, video_id, sidecar, "
                     "published_at, first_seen_at, sidecar_updated_at FROM metatube.yt_video ORDER BY id")
    _migrate(pg_url)
    new = _q(pg_url, "SELECT d.account_id, p.subject, p.series, p.episode, p.lang, p.run_id, p.short_number, "
                     "p.post_id, p.platform, p.url, p.rendition_id, p.posted_at, p.created_at, p.metadata_updated_at, "
                     "p.title, p.description, p.tags, p.platform_meta FROM metatube.publication p "
                     "JOIN metatube.destination d ON d.id = p.destination_id ORDER BY p.id")
    assert len(old) == len(new)
    for o, n in zip(old, new, strict=True):
        assert n[:8] == o[:8]  # the same key and post id, in the old order
        assert n[8:11] == ("youtube", youtube.url_of(o[7]) if o[7] else None, None)
        assert n[11:14] == (o[9], o[10], o[11])
        sidecar = {k: v for k, v in o[8].items() if not (k == "video_id" and v is None)}
        assert youtube.join(Metadata(*n[14:18]), n[7]) == sidecar


@pytest.mark.docker
def test_posted_at_falls_back_to_an_offset_uploaded_at(pg_url):
    seed_v1(pg_url)
    _q(pg_url, "UPDATE metatube.yt_video SET published_at = NULL WHERE video_id IN ('vidA1', 'vidD')")
    _migrate(pg_url)
    posted = dict(_q(pg_url, "SELECT post_id, posted_at FROM metatube.publication WHERE post_id IN ('vidA1', 'vidD')"))
    assert posted["vidA1"] == youtube.offset_time("2026-11-01T10:00:00+05:30")  # no published_at: uploaded_at
    assert posted["vidD"] is None  # a bare date is no time


@pytest.mark.docker
def test_status_from_video_id_and_publish_at(pg_url):
    _cut(pg_url)
    status = dict(_q(pg_url, "SELECT episode || ':' || coalesce(short_number::text, '') || ':' || "
                             "(SELECT account_id FROM metatube.destination d WHERE d.id = destination_id), status "
                             "FROM metatube.publication"))
    assert status["ep2::UCa"] == "draft" and status["ep4::UCa"] == "scheduled"
    rows = _q(pg_url, "SELECT post_id, status FROM metatube.publication WHERE post_id IS NOT NULL")
    assert {p for p, s in rows if s == "live"} == set(V1_LIVE)
    assert {p for p, s in rows if s == "scheduled"} == set(V1_SCHEDULED)
    assert "removed" not in status.values()


@pytest.mark.docker
def test_walker_published_query_after_cutover(pg_url):
    _cut(pg_url)
    assert _published(pg_url, WALKER_2_0, "ep1")  # live
    assert _published(pg_url, WALKER_2_0, "ep4")  # scheduled
    assert not _published(pg_url, WALKER_2_0, "ep2")  # the draft's run
    assert not _published(pg_url, WALKER_2_0, "ep3")  # the row of run '' is not this run's
    assert _q(pg_url, "SELECT count(*) FROM metatube.publication WHERE rendition_id IS NOT NULL") == [(0,)]


@pytest.mark.docker
def test_playlist_without_id_and_privacy(pg_url):
    _cut(pg_url)
    rows = _q(pg_url, "SELECT kind, platform, platform_id, platform_meta, added, title FROM metatube.collection "
                      "ORDER BY kind")
    assert rows == [("episodes", "youtube", "PLa", {"privacy": "public"}, ["vidA1", "vidU"], "Ser episodes"),
                    ("shorts", "youtube", None, {"privacy": "unlisted"}, [], "Ser shorts")]


@pytest.mark.docker
def test_orphan_analytics_kept(pg_url):
    _cut(pg_url)
    for table in ("publication_daily", "publication_traffic", "publication_retention"):
        assert _q(pg_url, f"SELECT count(*) FROM metatube.{table} WHERE platform = 'youtube' AND post_id = %s",
                  (V1_ORPHAN,)) != [(0,)], table
    assert _q(pg_url, "SELECT count(*) FROM metatube.publication WHERE post_id = %s", (V1_ORPHAN,)) == [(0,)]


@pytest.mark.docker
def test_cutover_revisions_are_the_baseline(pg_url):
    _cut(pg_url)
    revs = _q(pg_url, "SELECT r.kind, r.changed, r.by, r.at = p.metadata_updated_at, "
                      "(r.post_id, r.title, r.description, r.tags, r.platform_meta) IS NOT DISTINCT FROM "
                      "(p.post_id, p.title, p.description, p.tags, p.platform_meta) "
                      "FROM metatube.publication_revision r JOIN metatube.publication p ON p.id = r.publication_id "
                      "ORDER BY r.id")
    assert len(revs) == len(V1_LIVE) + len(V1_SCHEDULED)
    assert all(r == ("cutover", [], "metatube 0003 cutover", True, True) for r in revs)
    assert _q(pg_url, "SELECT count(DISTINCT publication_id) FROM metatube.publication_revision") == [(len(revs),)]


@pytest.mark.docker
def test_dry_run_takes_no_lock_and_changes_nothing(pg_url):
    expected = seed_v1(pg_url)
    s = PgStore(pg_url)
    try:
        with psycopg.connect(pg_url) as b:
            b.execute("UPDATE metatube.yt_video SET sidecar_updated_at = sidecar_updated_at")  # an open write
            started = time.monotonic()
            preview = s.preview()
            assert time.monotonic() - started < 5
            # the evidence of no lock is that preview returned while B's write is open; pg_locks can only show
            # that nothing is held after it returns
            pid = s.open().info.backend_pid
            assert _q(pg_url, "SELECT count(*) FROM pg_locks WHERE pid = %s AND locktype = 'relation'",
                      (pid,)) == [(0,)]
            b.rollback()
        assert preview["would_apply"] == [2, 3, 4]
        assert preview["cutover"]["before"] == expected and preview["cutover"]["notes"]
        assert _schema(pg_url) == (1, 1) and not _exists(pg_url, "publication")
        after = s.migrate()["cutover"]["after"]
    finally:
        s.close()
    would = preview["cutover"]["would_become"]
    for k in ("publication", "publication_draft", "publication_scheduled", "publication_live", "publication_removed",
              "publication_revision", "destination", "pin", "collection", "publication_daily",
              "publication_traffic", "publication_retention"):
        assert would[k] == after[k], k
    assert would["run_unknown"] == 1 and would["shorts"] == 2 and would["collections_without_id"] == 1
    assert would["orphan_analytics"] == 3


@pytest.mark.docker
def test_notes_name_the_awkward_rows(pg_url):
    seed_v1(pg_url)
    s = PgStore(pg_url)
    try:
        notes = s.preview()["cutover"]["notes"]
        assert s.migrate()["cutover"]["notes"] == notes
    finally:
        s.close()
    text = "\n".join(notes)
    for words in ("tags", "uploaded_at", "no row holds", "playlist", "run_id ''"):
        assert words in text, words
    assert "publish_at" not in text and "video_id" not in text  # only lines whose count is not zero


@pytest.mark.docker
def test_notes_name_a_sidecar_id_the_row_overrides(pg_url):
    seed_v1(pg_url)
    _q(pg_url, "UPDATE metatube.yt_video SET sidecar = sidecar || '{\"video_id\": \"other\", \"publish_at\": "
               "\"soon\"}' WHERE video_id = 'vidA1'")
    report = _migrate(pg_url)["cutover"]
    text = "\n".join(report["notes"])
    assert "video_id" in text and "publish_at" in text
    assert _q(pg_url, "SELECT post_id, platform_meta ? 'video_id' FROM metatube.publication "
                      "WHERE episode = 'ep1' AND short_number IS NULL ORDER BY destination_id") == [
        ("vidA1", False), ("vidB1", False)]


@pytest.mark.docker
def test_notes_name_a_sidecar_that_is_not_an_object(pg_url):
    seed_v1(pg_url)
    _q(pg_url, "UPDATE metatube.yt_video SET sidecar = '\"text\"' WHERE video_id = 'vidT'")
    s = PgStore(pg_url)
    try:
        preview = s.preview()["cutover"]
    finally:
        s.close()
    assert any("not a JSON object" in line for line in preview["notes"])
    assert preview["would_become"]["publication_live"] == len(V1_LIVE)


def _pin_trigger(url, when: str, body: str, each: str = "ROW"):
    _q(url, f"CREATE FUNCTION public.test_pin() RETURNS trigger LANGUAGE plpgsql AS $$ BEGIN {body} END $$")
    _q(url, f"CREATE TRIGGER test_pin {when} INSERT ON metatube.pin FOR EACH {each} "
            "EXECUTE FUNCTION public.test_pin()")


@pytest.mark.docker
@pytest.mark.parametrize("case", ["pin", "publication"])
def test_count_mismatch_rolls_back(pg_url, case):
    seed_v1(pg_url)
    apply_files(pg_url, [2])
    before = _yt_rows(pg_url)
    if case == "pin":  # the blank_caption pin never lands
        _pin_trigger(pg_url, "BEFORE", "IF NEW.blank_caption THEN RETURN NULL; END IF; RETURN NEW;")
    else:  # one more yt_video row appears after publications moved (pins move after them)
        _pin_trigger(pg_url, "AFTER", "INSERT INTO metatube.yt_video (channel_id, subject, lang, run_id, sidecar) "
                                      "VALUES ('UCa', 'extra', 'en', 'r', '{}'); RETURN NULL;", each="STATEMENT")
    with pytest.raises(StoreError) as e:
        _migrate(pg_url)
    assert str(e.value).startswith(f"metatube cutover: {case} has ")
    assert _schema(pg_url) == (2, 1) and not _exists(pg_url, "publication") and _yt_rows(pg_url) == before


@pytest.mark.docker
def test_hand_made_publication_refuses(pg_url):
    apply_files(pg_url, [1])
    _q(pg_url, "CREATE TABLE metatube.publication (x int)")
    with pytest.raises(StoreError) as e:
        _migrate(pg_url)
    assert "syntax error or access rule violation" in str(e.value)
    assert _schema(pg_url) == (1, 1)


@pytest.mark.docker
def test_two_machines_cut_over_once(pg_url):
    expected = seed_v1(pg_url)
    start = threading.Barrier(2)

    def go():
        start.wait()
        return _migrate(pg_url)

    runs = [_in_thread(go) for _ in range(2)]
    for t, _ in runs:
        t.join(60)
    results = [out["value"] for _, out in runs]
    assert sorted(r["applied"] for r in results) == [[], [2, 3, 4]]
    after = next(r["cutover"]["after"] for r in results if r["applied"])
    assert after["publication"] == expected["yt_video"] and after["destination"] == expected["channel"]
    assert _q(pg_url, "SELECT count(*) FROM metatube.publication") == [(expected["yt_video"],)]


@pytest.mark.docker
def test_second_migrate_is_a_no_op(pg_url):
    _cut(pg_url)
    assert _migrate(pg_url) == {"applied": []}


@pytest.mark.docker
def test_store_migrate_cli_dry_run(walker_dir_with, pg_url, capsys):
    expected = seed_v1(pg_url)
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    code = cli.main(["store", "migrate", "--dry-run"])
    out = json.loads(capsys.readouterr().out)
    assert code == 0 and out["would_apply"] == [2, 3, 4] and out["cutover"]["before"] == expected
    assert out["version"] == 1 and _schema(pg_url) == (1, 1)

"""Migration 0004: `publication.words`, the trigger that guards Walker's words, and the send log (`last_sent`)."""

import psycopg
import pytest
from conftest import migrate_walker
from psycopg.types.json import Jsonb
from store_seed import apply_files, seed_publication, seed_walker_run

from metatube_helper.store import publications as pubs
from metatube_helper.store import walker_read
from metatube_helper.store.keys import YtKey
from metatube_helper.store.rows import PgStore, metatube_problem, plain_error
from metatube_helper.store.settings import StoreError

RUN = "20261201-090000"
KEY = YtKey("sub", "ser", "ep1", "en", RUN, None)
WORDS_REFUSED = "post abc publishes Walker's words; change them in Walker"
LIVE = {"title": "t", "description": "d", "tags": ["a", "b"], "privacy": "public"}


@pytest.fixture
def store(pg_url):
    s = PgStore(pg_url)
    s.migrate()
    yield s
    s.close()


def _pub(store, post_id="abc", *, sidecar=None, short=None):
    return seed_publication(store.url, "UCa", subject="sub", series="ser", episode="ep1", run_id=RUN, short=short,
                            post_id=post_id, sidecar=LIVE if sidecar is None else sidecar)


def _dest(store) -> int:
    with store.transaction() as cur:
        return pubs.destination_id(cur, "UCa")


def _words(store, pid):
    with store.transaction() as cur:
        cur.execute("SELECT words FROM metatube.publication WHERE id = %s", (pid,))
        return cur.fetchone()[0]


def _revision_count(store, pid):
    with store.transaction() as cur:
        cur.execute("SELECT count(*) FROM metatube.publication_revision WHERE publication_id = %s", (pid,))
        return cur.fetchone()[0]


def _walker_row(store, post_id="abc", sidecar=None):
    pid = _pub(store, post_id, sidecar=sidecar)
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.set_words(cur, dest, KEY, "walker")
    return pid, dest


# -- the migration --------------------------------------------------------------------------------------------------

@pytest.mark.docker
def test_0004_on_2_0_0_store(pg_url):
    apply_files(pg_url, [1, 2, 3])
    pid = seed_publication(pg_url, "UCa", subject="sub", series="ser", episode="ep1", run_id=RUN, post_id="abc",
                           sidecar=LIVE)
    s = PgStore(pg_url)
    try:
        assert s.schema("metatube") == (3, 2)
        assert s.migrate()["applied"] == [4]
        assert s.schema("metatube") == (4, 2)
        assert _words(s, pid) == "metatube"
        assert s.migrate()["applied"] == []
        assert metatube_problem(s.schema("metatube")) is None
    finally:
        s.close()
    with psycopg.connect(pg_url, autocommit=True) as conn:
        assert conn.execute("SELECT count(*) FROM metatube.schema_version").fetchone()[0] == 1


@pytest.mark.docker
def test_words_change_writes_no_revision(store):
    pid = _pub(store)
    before = _revision_count(store, pid)
    with store.transaction() as cur:
        pubs.set_words(cur, _dest(store), KEY, "walker")
    assert _words(store, pid) == "walker" and _revision_count(store, pid) == before


@pytest.mark.docker
def test_set_words_on_live_row_passes_guard(store):
    pid = _pub(store)
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.set_words(cur, dest, KEY, "walker")
        assert pubs.words_of(cur, dest, KEY) == "walker"
    with store.transaction() as cur:
        assert pubs.words_of(cur, dest, YtKey("sub", "ser", "ep9", "en", RUN, None)) is None
        with pytest.raises(StoreError):
            pubs.set_words(cur, dest, YtKey("sub", "ser", "ep9", "en", RUN, None), "walker")
    assert _words(store, pid) == "walker"


@pytest.mark.docker
def test_set_words_bad_value_refused(store):
    _pub(store)
    dest = _dest(store)
    with pytest.raises(psycopg.errors.CheckViolation), store.transaction() as cur:
        pubs.set_words(cur, dest, KEY, "studio")


# -- the trigger ----------------------------------------------------------------------------------------------------

@pytest.mark.docker
def test_trigger_refuses_words_change_on_walker_row(store):
    pid, dest = _walker_row(store)
    for change in ({"title": "new"}, {"description": "new"}, {"tags": ["c"]}):
        with pytest.raises(psycopg.errors.RaiseException) as e, store.transaction() as cur:
            pubs.write_metadata(cur, dest, KEY, {**LIVE, **change}, "abc")
        assert str(plain_error(e.value)) == WORDS_REFUSED
    # a row being marked walker in the same statement is guarded too (NEW.words)
    with pytest.raises(psycopg.errors.RaiseException), store.transaction() as cur:
        cur.execute("UPDATE metatube.publication SET words = 'metatube', title = 'x' WHERE id = %s", (pid,))
    other = _pub(store, "def", short=1)
    with pytest.raises(psycopg.errors.RaiseException), store.transaction() as cur:
        cur.execute("UPDATE metatube.publication SET words = 'walker', title = 'x' WHERE id = %s", (other,))


@pytest.mark.docker
def test_trigger_message_names_a_draft(store):
    draft = _pub(store, None, short=2)
    with store.transaction() as cur:
        cur.execute("UPDATE metatube.publication SET words = 'walker' WHERE id = %s", (draft,))
    with pytest.raises(psycopg.errors.RaiseException) as e, store.transaction() as cur:
        cur.execute("UPDATE metatube.publication SET title = 'x' WHERE id = %s", (draft,))
    assert str(plain_error(e.value)) == "post (draft) publishes Walker's words; change them in Walker"


@pytest.mark.docker
def test_replace_keeps_walker_words(store):
    pid, dest = _walker_row(store)
    with store.transaction() as cur:
        pubs.replace(cur, dest, KEY, "abc", "new1", LIVE)
    with store.transaction() as cur:
        cur.execute("SELECT post_id, status, words, title, description, tags FROM metatube.publication "
                    "ORDER BY id")
        assert cur.fetchall() == [("abc", "removed", "walker", "t", "d", ["a", "b"]),
                                  ("new1", "live", "walker", "t", "d", ["a", "b"])]
        assert pubs.words_of(cur, dest, KEY) == "walker"


@pytest.mark.docker
def test_replace_keeps_metatube_words(store):
    _pub(store)
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.replace(cur, dest, KEY, "abc", "new1", LIVE)
        assert pubs.words_of(cur, dest, KEY) == "metatube"


@pytest.mark.docker
def test_trigger_allows_walker_writer(store):
    pid, dest = _walker_row(store)
    with store.transaction() as cur:
        cur.execute(pubs.WALKER_WRITER)
        pubs.write_metadata(cur, dest, KEY, {**LIVE, "title": "Walker's title", "tags": ["w"]}, "abc")
    with store.transaction() as cur:
        cur.execute("SELECT title, tags FROM metatube.publication WHERE id = %s", (pid,))
        assert cur.fetchone() == ("Walker's title", ["w"])
    # the setting is local to its transaction
    with pytest.raises(psycopg.errors.RaiseException), store.transaction() as cur:
        pubs.write_metadata(cur, dest, KEY, {**LIVE, "title": "again"}, "abc")


POST_ID_REFUSED = ("a draft of Walker's words takes video new1 only from MetaTube 2.1.0 or later, which uploads "
                   "Walker's cut")


@pytest.mark.docker
def test_trigger_refuses_post_id_on_walker_draft(store):
    """A MetaTube 2.0.0 machine (no Walker writer) cannot upload a leftover draft of Walker's words: it would send the
    plain cut."""
    draft = _pub(store, None)
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.set_words(cur, dest, KEY, "walker")
    with pytest.raises(psycopg.errors.RaiseException) as e, store.transaction() as cur:
        pubs.write_metadata(cur, dest, KEY, LIVE, "new1")  # the words unchanged: only the post id
    assert str(plain_error(e.value)) == POST_ID_REFUSED
    with store.transaction() as cur:
        cur.execute("SELECT post_id FROM metatube.publication WHERE id = %s", (draft,))
        assert cur.fetchone() == (None,)
    with store.transaction() as cur:
        cur.execute(pubs.WALKER_WRITER)
        pubs.write_metadata(cur, dest, KEY, LIVE, "new1")
    with store.transaction() as cur:
        cur.execute("SELECT post_id, words FROM metatube.publication WHERE id = %s", (draft,))
        assert cur.fetchone() == ("new1", "walker")


@pytest.mark.docker
def test_trigger_post_id_on_metatube_draft_needs_no_writer(store):
    draft = _pub(store, None)
    with store.transaction() as cur:
        pubs.write_metadata(cur, _dest(store), KEY, LIVE, "new1")
    with store.transaction() as cur:
        cur.execute("SELECT post_id, words FROM metatube.publication WHERE id = %s", (draft,))
        assert cur.fetchone() == ("new1", "metatube")


@pytest.mark.docker
def test_trigger_ignores_metatube_rows(store):
    pid = _pub(store)
    with store.transaction() as cur:
        pubs.write_metadata(cur, _dest(store), KEY, {**LIVE, "title": "MetaTube's"}, "abc")
    with store.transaction() as cur:
        cur.execute("SELECT title, words FROM metatube.publication WHERE id = %s", (pid,))
        assert cur.fetchone() == ("MetaTube's", "metatube")


@pytest.mark.docker
def test_trigger_allows_privacy_change(store):
    pid, dest = _walker_row(store)
    with store.transaction() as cur:
        pubs.write_metadata(cur, dest, KEY, {**LIVE, "privacy": "unlisted"}, "abc")
    with store.transaction() as cur:
        cur.execute("SELECT platform_meta->>'privacy', status FROM metatube.publication WHERE id = %s", (pid,))
        assert cur.fetchone() == ("unlisted", "live")


# -- last_sent ------------------------------------------------------------------------------------------------------

@pytest.mark.docker
def test_last_sent_prefers_applied(store):
    _pub(store, sidecar={**LIVE, "uploaded_at": "2026-12-01T09:00:00Z"})
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.record_applied(cur, dest, KEY, {"title": "sent 1", "description": "d1", "tags": ["x"]})
        pubs.record_applied(cur, dest, KEY, {"title": "sent 2", "description": "d2", "tags": ["y", "z"]})
    with store.transaction() as cur:
        assert pubs.last_sent(cur, dest, KEY) == {"title": "sent 2", "description": "d2", "tags": ["y", "z"]}


@pytest.mark.docker
def test_last_sent_unknown_after_partial_apply(store):
    _pub(store, sidecar={**LIVE, "uploaded_at": "2026-12-01T09:00:00Z"})
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.record_applied(cur, dest, KEY, {"title": "title only"})
        assert pubs.last_sent(cur, dest, KEY) is None


@pytest.mark.docker
def test_last_sent_posted_when_uploaded(store):
    _pub(store, sidecar={**LIVE, "uploaded_at": "2026-12-01T09:00:00Z"})
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.write_metadata(cur, dest, KEY, {**LIVE, "title": "edited after", "uploaded_at": "2026-12-01T09:00:00Z"},
                            "abc")  # an `edited` revision: not what was sent
        assert pubs.last_sent(cur, dest, KEY) == {"title": "t", "description": "d", "tags": ["a", "b"]}


@pytest.mark.docker
def test_last_sent_none_for_hand_upload(store):
    _pub(store, post_id=None)  # a draft, then an id from set-video-id: no uploaded_at
    dest = _dest(store)
    with store.transaction() as cur:
        pubs.write_metadata(cur, dest, KEY, LIVE, "abc")
        cur.execute("SELECT count(*) FROM metatube.publication_revision WHERE kind = 'posted'")
        assert cur.fetchone()[0] == 1
        assert pubs.last_sent(cur, dest, KEY) is None
        assert pubs.last_sent(cur, dest, YtKey("sub", "ser", "ep9", "en", RUN, None)) is None


@pytest.mark.docker
def test_last_sent_none_for_cutover(pg_url):
    apply_files(pg_url, [1, 2])
    with psycopg.connect(pg_url, autocommit=True) as conn:
        conn.execute("INSERT INTO metatube.channel (channel_id, title) VALUES ('UCa', 'A')")
        conn.execute("INSERT INTO metatube.yt_video (channel_id, video_id, subject, series, episode, lang, run_id, "
                     "sidecar) VALUES ('UCa', 'abc', 'sub', 'ser', 'ep1', 'en', %s, %s)",
                     (RUN, Jsonb({**LIVE, "uploaded_at": "2026-12-01T09:00:00Z"})))
    s = PgStore(pg_url)
    try:
        s.migrate()
        with s.transaction() as cur:
            cur.execute("SELECT kind FROM metatube.publication_revision")
            assert cur.fetchall() == [("cutover",)]
            assert pubs.last_sent(cur, pubs.destination_id(cur, "UCa"), KEY) is None
    finally:
        s.close()


# -- walker_read ----------------------------------------------------------------------------------------------------

@pytest.mark.docker
def test_has_publish_doc(store, pg_url):
    migrate_walker(pg_url)
    seed_walker_run(pg_url, "sub", "ser", "ep1", "en", RUN, timeline={"scenes": []})
    seed_walker_run(pg_url, "sub", "ser", "ep2", "en", RUN)
    seed_walker_run(pg_url, "sub", "ser", "ep3", "en", RUN, synced=False)
    assert walker_read.has_publish_doc(store, KEY) is False
    with psycopg.connect(pg_url, autocommit=True) as conn:
        conn.execute("INSERT INTO walker.run_doc (run_id, name, body, sha256, machine) SELECT r.id, 'publish', "
                     "'{}'::jsonb, 'x', 'm1' FROM walker.run r JOIN walker.owner o ON o.id = r.owner_id "
                     "WHERE o.episode IN ('ep1', 'ep3')")
    assert walker_read.has_publish_doc(store, KEY) is True
    assert walker_read.has_publish_doc(store, YtKey("sub", "ser", "ep2", "en", RUN, None)) is False
    assert walker_read.has_publish_doc(store, YtKey("sub", "ser", "ep3", "en", RUN, None)) is False  # not synced
    assert walker_read.has_publish_doc(store, YtKey("sub", "ser", "ep1", "hi", RUN, None)) is False

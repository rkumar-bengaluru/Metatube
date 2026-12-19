"""Every statement on `metatube.publication`, `pin` and `collection`: the store-mode commands read and write them only
here. `cur` is a cursor of an open transaction, `key` a YtKey, `dest` a destination's id. YouTube is the one platform
with an adapter, so a sidecar splits and joins through `platforms.youtube`."""

from __future__ import annotations

from datetime import UTC, datetime

from metatube_helper.platforms import Metadata, youtube
from metatube_helper.store.settings import StoreError

# A scheduled YouTube post whose time has passed goes live. Served by the partial index publication_scheduled, which
# holds only scheduled rows (usually none); writes no revision (status is not metadata).
PROMOTE_DUE = ("UPDATE metatube.publication SET status = 'live' WHERE platform = 'youtube' AND status = 'scheduled' "
               "AND metatube.ts_or_null(platform_meta->>'publish_at') <= now()")

# The row of a key: on one destination, today's upload (no rendition), not replaced.
KEY_WHERE = ("destination_id = %s AND subject = %s AND series = %s AND episode = %s AND lang = %s AND run_id = %s "
             "AND short_number IS NOT DISTINCT FROM %s AND rendition_id IS NULL AND status <> 'removed'")
_CURRENT = "rendition_id IS NULL AND status <> 'removed'"  # KEY_WHERE's filter, for reads by owner

UNREGISTERED = "channel {} is not registered; run channel register --profile {}"


def key_params(dest: int, key) -> tuple:
    return (dest, key.subject, key.series, key.episode, key.lang, key.run_id, key.short_number)


def find_destination(cur, channel: str, platform: str = youtube.NAME) -> int | None:
    """The id of the account's destination; None when it is not registered."""
    cur.execute("SELECT id FROM metatube.destination WHERE platform = %s AND account_id = %s", (platform, channel))
    found = cur.fetchone()
    return found[0] if found else None


def destination_id(cur, channel: str, platform: str = youtube.NAME, *, profile: str | None = None) -> int:
    """The id of the account's destination; a StoreError naming `channel register` when it is not registered."""
    found = find_destination(cur, channel, platform)
    if found is None:
        raise StoreError(UNREGISTERED.format(channel, profile or "<profile>"))
    return found


# -- one key --------------------------------------------------------------------------------------------------------

def get(cur, dest: int, key, *, lock: bool = False) -> tuple[dict, str | None] | None:
    """(the sidecar joined back, post id) of the key's row; None when there is none. `lock`: FOR UPDATE."""
    cur.execute("SELECT title, description, tags, platform_meta, post_id FROM metatube.publication "
                f"WHERE {KEY_WHERE}" + (" FOR UPDATE" if lock else ""), key_params(dest, key))
    found = cur.fetchone()
    if found is None:
        return None
    title, description, tags, platform_meta, post_id = found
    meta = Metadata(title, description, list(tags) if tags is not None else None, dict(platform_meta or {}))
    return youtube.join(meta, post_id), post_id


def _values(sidecar: dict, post_id: str | None) -> tuple:
    """post_id, url, status, posted_at, title, description, tags, platform_meta of a row holding `sidecar`."""
    meta = youtube.split(sidecar)
    return (post_id, youtube.url_of(post_id) if post_id else None,
            youtube.status_of(post_id, meta.platform_meta, datetime.now(UTC)), youtube.posted_at_of(meta.platform_meta),
            meta.title, meta.description, meta.tags, _jsonb(meta.platform_meta))


def _insert(cur, dest: int, key, values: tuple, words: str = "metatube") -> None:
    cur.execute("INSERT INTO metatube.publication (destination_id, platform, subject, series, episode, lang, run_id, "
                "short_number, post_id, url, status, posted_at, title, description, tags, platform_meta, words) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)",
                (dest, youtube.NAME, *key_params(dest, key)[1:], *values, words))


def write_metadata(cur, dest: int, key, sidecar: dict, post_id: str | None) -> None:
    """Insert or update the key's row from a sidecar (its `video_id` is not read: `post_id` is the id). Sets status, url
    and `metadata_updated_at`, and `posted_at` from the sidecar's `uploaded_at` when the row has none. The guard
    refuses a changed post id; the revise trigger writes the revision."""
    values = _values(sidecar, post_id)
    cur.execute("UPDATE metatube.publication SET post_id = %s, url = %s, status = %s, "
                "posted_at = coalesce(posted_at, %s), title = %s, description = %s, tags = %s, platform_meta = %s, "
                f"metadata_updated_at = now() WHERE {KEY_WHERE}", (*values, *key_params(dest, key)))
    if cur.rowcount == 0:
        _insert(cur, dest, key, values)


def insert(cur, dest: int, key, sidecar: dict, post_id: str | None) -> None:
    """Insert the key's row from a sidecar, as write_metadata would; a row already there is a unique violation, never
    overwritten (store import inserts only)."""
    _insert(cur, dest, key, _values(sidecar, post_id))


def replace(cur, dest: int, key, old: str, new: str, sidecar: dict) -> None:
    """Replace-deleted (YouTube said `old` is gone): the old row becomes `removed`, keeping its post id, revisions and
    analytics, and a new row of the same key holds `new` with the sidecar's metadata and the old row's `words` (a
    Walker video stays Walker's). Neither statement needs WALKER_WRITER: the removal changes only `status`, and the
    words trigger guards updates, not inserts."""
    cur.execute("SELECT set_config('metatube.remove_post_id', %s, true)", (old,))
    # Remove first, then insert: publication_key is unique only among rows not removed, so the key is free only once
    # the old row is 'removed'. The other way round, the insert fails with a unique violation.
    cur.execute("/* removed before the new row is inserted: publication_key is unique only among rows not removed */ "
                f"UPDATE metatube.publication SET status = 'removed' WHERE {KEY_WHERE} AND post_id = %s "
                "RETURNING words", (*key_params(dest, key), old))
    removed = cur.fetchall()
    if len(removed) != 1:
        raise StoreError(f"the store's row does not hold video {old}; nothing was replaced")
    _insert(cur, dest, key, _values(sidecar, new), removed[0][0])


def record_applied(cur, dest: int, key, sent: dict) -> None:
    """After YouTube took an update: an `applied` revision holding the values sent (`title`, and `description` and
    `tags` when sent) and the row's other values; `changed` names the columns sent."""
    cur.execute(f"SELECT id, post_id, description, tags, platform_meta FROM metatube.publication WHERE {KEY_WHERE}",
                key_params(dest, key))
    found = cur.fetchone()
    if found is None or found[1] is None:
        raise StoreError("the store's row holds no video id; the update was not recorded")
    pid, post_id, description, tags, platform_meta = found
    cur.execute("INSERT INTO metatube.publication_revision (publication_id, kind, post_id, title, description, tags, "
                "platform_meta, changed, by) VALUES (%s, 'applied', %s, %s, %s, %s, %s, %s, "
                "coalesce(nullif(current_setting('metatube.by', true), ''), session_user))",
                (pid, post_id, sent["title"], sent.get("description", description), sent.get("tags", tags),
                 _jsonb(platform_meta), [c for c in youtube.MOVED if c in sent]))


# -- Walker's words (0004) -------------------------------------------------------------------------------------------

# Run inside a write transaction (PgStore.transaction(): the setting is local to it, and gone in autocommit) before it
# writes the title, description or tags of a row whose `words` is 'walker': the trigger publication_walker_words
# refuses them otherwise. Only MetaTube's Walker path runs it.
WALKER_WRITER = "SELECT set_config('metatube.words_writer', 'walker', true)"
WORDS = ("metatube", "walker")


def words_of(cur, dest: int, key) -> str | None:
    """Whose words the key's row publishes, 'metatube' or 'walker'; None when there is no row."""
    cur.execute(f"SELECT words FROM metatube.publication WHERE {KEY_WHERE}", key_params(dest, key))
    found = cur.fetchone()
    return found[0] if found else None


def set_words(cur, dest: int, key, words: str) -> None:
    """Mark whose words the key's row publishes ('metatube' or 'walker'; the column's CHECK refuses any other). No
    revision: the marker is not metadata. A StoreError when the key has no row."""
    cur.execute(f"UPDATE metatube.publication SET words = %s WHERE {KEY_WHERE}", (words, *key_params(dest, key)))
    if cur.rowcount == 0:
        raise StoreError("the store has no row for this video; its words were not marked")


def last_sent(cur, dest: int, key) -> dict | None:
    """What YouTube was last sent for the key's row, `{"title", "description", "tags"}` (tags a list): its newest
    `applied` revision; else, when MetaTube uploaded it (`uploaded_at` in its platform_meta), its newest `posted`
    revision; else None (unknown: a hand upload, or only the cutover's baseline, which records the row, not YouTube).
    An `applied` revision that did not send all three fields (MetaTube's path may send only some; its other fields
    hold the row's values, not what YouTube has) is unknown too: the Walker path then sends all three."""
    cur.execute(f"SELECT id, platform_meta ? 'uploaded_at' FROM metatube.publication WHERE {KEY_WHERE}",
                key_params(dest, key))
    row = cur.fetchone()
    if row is None:
        return None
    pid, uploaded = row
    kinds = ["applied", "posted"] if uploaded else ["applied"]
    cur.execute("SELECT kind, changed, title, description, tags FROM metatube.publication_revision "
                "WHERE publication_id = %s AND kind = ANY(%s) ORDER BY kind = 'applied' DESC, id DESC LIMIT 1",
                (pid, kinds))
    found = cur.fetchone()
    if found is None:
        return None
    kind, changed, title, description, tags = found
    if kind == "applied" and not set(youtube.MOVED) <= set(changed):
        return None
    return {"title": title, "description": description, "tags": list(tags) if tags is not None else None}


# -- by owner -------------------------------------------------------------------------------------------------------

def ids_of(cur, dest: int, subject: str, series: str, episode: str,
           lang: str) -> dict[tuple[str, int | None], str | None]:
    """(run_id, short_number) -> post id of the destination's rows of one owner and language."""
    cur.execute("SELECT run_id, short_number, post_id FROM metatube.publication WHERE destination_id = %s AND "
                f"subject = %s AND series = %s AND episode = %s AND lang = %s AND {_CURRENT}",
                (dest, subject, series, episode, lang))
    return {(r, n): p for r, n, p in cur.fetchall()}


def episode_posts(cur, dest: int, subject: str, series: str, lang: str) -> list[tuple[str, str, str]]:
    """(episode, run_id, post id) of the destination's episode cuts that hold a post, oldest row first."""
    cur.execute("SELECT episode, run_id, post_id FROM metatube.publication WHERE destination_id = %s AND subject = %s "
                f"AND series = %s AND lang = %s AND short_number IS NULL AND post_id IS NOT NULL AND {_CURRENT} "
                "ORDER BY episode, created_at, id", (dest, subject, series, lang))
    return cur.fetchall()


def posts_of(cur, dest: int, subject: str, series: str) -> list[tuple[str, str, str, int | None, str]]:
    """(lang, episode, run_id, short_number, post id) of every post a destination holds for a series, oldest row
    first."""
    cur.execute("SELECT lang, episode, run_id, short_number, post_id FROM metatube.publication WHERE "
                f"destination_id = %s AND subject = %s AND series = %s AND post_id IS NOT NULL AND {_CURRENT} "
                "ORDER BY created_at, id", (dest, subject, series))
    return cur.fetchall()


def channels_with_row(cur, key) -> list[str]:
    """The YouTube channels that have a row for `key`."""
    cur.execute("SELECT d.account_id FROM metatube.publication p "
                "JOIN metatube.destination d ON d.id = p.destination_id "
                "WHERE p.platform = %s AND p.subject = %s AND p.series = %s AND p.episode = %s AND p.lang = %s AND "
                "p.run_id = %s AND p.short_number IS NOT DISTINCT FROM %s AND p.rendition_id IS NULL AND "
                "p.status <> 'removed' ORDER BY d.account_id",
                (youtube.NAME, key.subject, key.series, key.episode, key.lang, key.run_id, key.short_number))
    return [r[0] for r in cur.fetchall()]


def accounts_of(cur, subject: str, series: str) -> set[str]:
    """The YouTube channels with any record of a series: a row, a pin or a playlist."""
    cur.execute("SELECT d.account_id FROM metatube.destination d WHERE d.platform = %s AND (EXISTS (SELECT 1 FROM "
                "metatube.publication p WHERE p.destination_id = d.id AND p.subject = %s AND p.series = %s AND "
                "p.rendition_id IS NULL AND p.status <> 'removed') OR EXISTS (SELECT 1 FROM metatube.pin p WHERE "
                "p.destination_id = d.id AND p.subject = %s AND p.series = %s) OR EXISTS (SELECT 1 FROM "
                "metatube.collection c WHERE c.destination_id = d.id AND c.subject = %s AND c.series = %s))",
                (youtube.NAME, *(subject, series) * 3))
    return {r[0] for r in cur.fetchall()}


def langs_of(cur, dest: int, subject: str, series: str) -> set[str]:
    """The languages in which a destination has a post, a pin or a playlist of a series."""
    cur.execute("SELECT lang FROM metatube.publication WHERE destination_id = %s AND subject = %s AND series = %s "
                f"AND post_id IS NOT NULL AND {_CURRENT} UNION SELECT lang FROM metatube.pin WHERE destination_id = %s "
                "AND subject = %s AND series = %s UNION SELECT lang FROM metatube.collection WHERE destination_id = %s "
                "AND subject = %s AND series = %s", (dest, subject, series) * 3)
    return {r[0] for r in cur.fetchall()}


def claimed(cur) -> dict[str, tuple]:
    """YouTube video id -> (channel, subject, series, episode, lang, run_id, short_number, status) of every row holding
    one, removed rows included: their ids stay taken."""
    cur.execute("SELECT p.post_id, d.account_id, p.subject, p.series, p.episode, p.lang, p.run_id, p.short_number, "
                "p.status FROM metatube.publication p JOIN metatube.destination d ON d.id = p.destination_id "
                "WHERE p.platform = %s AND p.post_id IS NOT NULL", (youtube.NAME,))
    return {r[0]: tuple(r[1:]) for r in cur.fetchall()}


def posted(cur, subject: str, series: str, lang: str | None = None, channel: str | None = None,
           platform: str = youtube.NAME) -> list[tuple]:
    """(account, post id, episode, lang, run_id, short_number, the sidecar joined back, posted_at) of a series' posts
    that are scheduled or live (a draft has no post; a removed one is gone), of one language and account when given;
    by episode, language, cut before Shorts, run and post id."""
    sql = ("SELECT d.account_id, p.post_id, p.episode, p.lang, p.run_id, p.short_number, p.title, p.description, "
           "p.tags, p.platform_meta, p.posted_at FROM metatube.publication p JOIN metatube.destination d "
           "ON d.id = p.destination_id WHERE p.platform = %s AND p.subject = %s AND p.series = %s AND "
           "p.status IN ('scheduled', 'live')")
    params: list = [platform, subject, series]
    if lang:
        sql += " AND p.lang = %s"
        params.append(lang)
    if channel:
        sql += " AND d.account_id = %s"
        params.append(channel)
    cur.execute(sql + " ORDER BY p.episode, p.lang, p.short_number NULLS FIRST, p.run_id, p.post_id", params)
    out = []
    for account, post_id, episode, lg, run_id, short, title, description, tags, meta, posted_at in cur.fetchall():
        sidecar = youtube.join(Metadata(title, description, list(tags) if tags is not None else None,
                                        dict(meta or {})), post_id)
        out.append((account, post_id, episode, lg, run_id, short, sidecar, posted_at))
    return out


def set_posted_at(cur, post_id: str, when: datetime, platform: str = youtube.NAME) -> None:
    """Fill in a post's `posted_at` when it has none (a removed post is left as it is). No revision: it is not
    metadata."""
    cur.execute("UPDATE metatube.publication SET posted_at = %s WHERE platform = %s AND post_id = %s AND "
                "posted_at IS NULL AND status <> 'removed'", (when, platform, post_id))


# -- pins and playlists ---------------------------------------------------------------------------------------------

def pins(cur, dest: int, subject: str, series: str, lang: str) -> list[tuple[str, str | None, bool]]:
    """(episode, pin_run, blank_caption) of a destination's pins of a series in one language, by episode."""
    cur.execute("SELECT episode, pin_run, blank_caption FROM metatube.pin WHERE destination_id = %s AND subject = %s "
                "AND series = %s AND lang = %s ORDER BY episode", (dest, subject, series, lang))
    return cur.fetchall()


def save_pin(cur, dest: int, subject: str, series: str, episode: str, lang: str, pin_run: str | None,
             blank_caption: bool) -> None:
    """Write an episode's pin. One with neither a pin nor a blank caption makes no row (it clears one there is)."""
    cur.execute("SELECT 1 FROM metatube.pin WHERE destination_id = %s AND subject = %s AND series = %s AND "
                "episode = %s AND lang = %s", (dest, subject, series, episode, lang))
    if cur.fetchone() is None and not pin_run and not blank_caption:
        return
    cur.execute("INSERT INTO metatube.pin (destination_id, subject, series, episode, lang, pin_run, blank_caption) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT (destination_id, subject, series, episode, lang) "
                "DO UPDATE SET pin_run = EXCLUDED.pin_run, blank_caption = EXCLUDED.blank_caption",
                (dest, subject, series, episode, lang, pin_run, bool(blank_caption)))


def collections(cur, dest: int, subject: str, series: str, lang: str) -> list[tuple]:
    """(kind, playlist id, title, description, privacy, added) of a destination's playlists of a series in one
    language."""
    cur.execute("SELECT kind, platform_id, title, description, platform_meta->>'privacy', added "
                "FROM metatube.collection WHERE destination_id = %s AND subject = %s AND series = %s AND lang = %s "
                "ORDER BY kind", (dest, subject, series, lang))
    return cur.fetchall()


def save_collection(cur, dest: int, subject: str, series: str, lang: str, kind: str, platform_id: str | None,
                    title: str, description: str, privacy: str | None, added: list[str]) -> None:
    """Write a playlist (insert or update). Its privacy is kept in `platform_meta`, beside any other key there."""
    cur.execute("INSERT INTO metatube.collection (destination_id, platform, subject, series, lang, kind, platform_id, "
                "title, description, platform_meta, added) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT (destination_id, subject, series, lang, kind) DO UPDATE SET "
                "platform_id = EXCLUDED.platform_id, title = EXCLUDED.title, description = EXCLUDED.description, "
                "platform_meta = metatube.collection.platform_meta || EXCLUDED.platform_meta, added = EXCLUDED.added",
                (dest, youtube.NAME, subject, series, lang, kind, platform_id, title, description,
                 _jsonb({"privacy": privacy}), _jsonb(list(added))))


def collection_holding(cur, platform_id: str, platform: str = youtube.NAME) -> tuple[str, str, str, str, str] | None:
    """(account, subject, series, lang, kind) of the collection that holds a playlist id; None when none does."""
    cur.execute("SELECT d.account_id, c.subject, c.series, c.lang, c.kind FROM metatube.collection c "
                "JOIN metatube.destination d ON d.id = c.destination_id WHERE c.platform = %s AND c.platform_id = %s",
                (platform, platform_id))
    return cur.fetchone()


def insert_pin(cur, dest: int, subject: str, series: str, episode: str, lang: str, pin_run: str | None,
               blank_caption: bool) -> None:
    """Insert an episode's pin (store import inserts only): one already there refuses, never overwritten."""
    cur.execute("INSERT INTO metatube.pin (destination_id, subject, series, episode, lang, pin_run, blank_caption) "
                "VALUES (%s, %s, %s, %s, %s, %s, %s) ON CONFLICT DO NOTHING",
                (dest, subject, series, episode, lang, pin_run, bool(blank_caption)))
    if cur.rowcount == 0:
        raise StoreError(f"a pin of {subject}/{series or '-'}/{episode or '-'}/{lang} was recorded meanwhile; "
                         f"nothing was imported; run store import again")


def insert_collection(cur, dest: int, subject: str, series: str, lang: str, kind: str, platform_id: str | None,
                      title: str, description: str, privacy: str | None, added: list[str]) -> None:
    """Insert a playlist (store import inserts only): one already there, of this key or this playlist id, refuses."""
    cur.execute("INSERT INTO metatube.collection (destination_id, platform, subject, series, lang, kind, platform_id, "
                "title, description, platform_meta, added) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                "ON CONFLICT DO NOTHING",
                (dest, youtube.NAME, subject, series, lang, kind, platform_id, title, description,
                 _jsonb({"privacy": privacy}), _jsonb(list(added))))
    if cur.rowcount == 0:
        raise StoreError(f"a {kind} playlist of {subject}/{series or '-'}/{lang} (or playlist {platform_id}) was "
                         f"recorded meanwhile; nothing was imported; run store import again")


# -- promotion ------------------------------------------------------------------------------------------------------

def promote_due(store) -> int:
    """Decision 5: the scheduled YouTube posts whose time has passed go live, in one statement. Returns how many."""
    import psycopg

    from metatube_helper.store.rows import plain_error

    try:
        with store.transaction() as cur:
            cur.execute(PROMOTE_DUE)
            return cur.rowcount
    except psycopg.Error as e:
        raise plain_error(e) from None


def _jsonb(value):
    from psycopg.types.json import Jsonb

    return Jsonb(value)

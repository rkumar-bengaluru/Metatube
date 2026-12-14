"""Seed Walker's tables and the container as Walker's sync leaves them (store-schema.md), MetaTube's own migration
files and publications, for the store tests."""

import hashlib
from datetime import UTC, datetime

import psycopg
from psycopg.types.json import Jsonb

from metatube_helper.platforms import youtube
from metatube_helper.store.rows import migration_files


def apply_files(url: str, numbers) -> None:
    """Execute the named migration files verbatim, in one transaction, as Studio's fixtures do (no runner: each
    file sets its own version). `apply_files(url, [1])` is a 0.7.1 store."""
    files = dict(migration_files())
    with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
        for n in numbers:
            conn.execute(files[n].read_text(encoding="utf-8"))


V1_RUN = "20261201-090000"
V1_TIME = "2026-12-01 09:00:00+00"  # every seeded time, so two seeds are equal row for row
V1_LIVE = ("vidA1", "vidS1", "vidS2", "vidB1", "vidU", "vidT", "vidD")
V1_SCHEDULED = ("vidP",)
V1_ORPHAN = "vidGone"  # analytics of a video no row holds


def seed_v1(url: str) -> dict[str, int]:
    """A 0.7.1 store (file 1) written through 0.7.1's own SQL: two channels; on channel A an episode cut and its
    Shorts 1 and 2 of one run; the same run's cut on channel B; a draft whose sidecar says `video_id: null`; a row of
    run ''; a scheduled row (publish_at next year); a row whose tags is a string; a row whose uploaded_at is a bare
    date; pins, one with blank_caption; an episodes playlist with an id and a shorts playlist without; daily, traffic
    and retention rows of two ids, one held by no row. Times are pinned afterwards. Returns the expected counts."""
    apply_files(url, [1])
    next_year = datetime.now(UTC).year + 1
    base = {"description": "d", "tags": ["a", "b"], "privacy": "public", "category_id": "28",
            "uploaded_at": "2026-11-01T10:00:00+05:30"}
    rows = [  # channel, episode, run_id, short_number, video_id, sidecar
        ("UCa", "ep1", V1_RUN, None, "vidA1", {**base, "title": "Episode one"}),
        ("UCa", "ep1", V1_RUN, 1, "vidS1", {**base, "title": "Short one"}),
        ("UCa", "ep1", V1_RUN, 2, "vidS2", {**base, "title": "Short two"}),
        ("UCb", "ep1", V1_RUN, None, "vidB1", {**base, "title": "Episode one on B"}),
        ("UCa", "ep2", V1_RUN, None, None, {"title": "A draft", "video_id": None, "privacy": "private"}),
        ("UCa", "ep3", "", None, "vidU", {**base, "title": "Run unknown"}),
        ("UCa", "ep4", V1_RUN, None, "vidP", {**base, "title": "Scheduled", "privacy": "private",
                                              "publish_at": f"{next_year}-06-01T10:00:00Z"}),
        ("UCa", "ep5", V1_RUN, None, "vidT", {**base, "title": "String tags", "tags": "a, b"}),
        ("UCa", "ep6", V1_RUN, None, "vidD", {**base, "title": "Bare date", "uploaded_at": "2026-11-02"}),
    ]
    with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
        cur = conn.cursor()
        for cid, title in (("UCa", "Alpha"), ("UCb", "Beta")):
            cur.execute("INSERT INTO metatube.channel (channel_id, title) VALUES (%s, %s) "
                        "ON CONFLICT (channel_id) DO UPDATE SET title = EXCLUDED.title", (cid, title))
        for cid, episode, run_id, short, vid, sidecar in rows:
            cur.execute("INSERT INTO metatube.yt_video (channel_id, subject, series, episode, lang, run_id, "
                        "short_number, sidecar, video_id) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s)",
                        (cid, "sub", "ser", episode, "en", run_id, short,
                         Jsonb({**sidecar, "video_id": vid} if vid else sidecar), vid))
        for episode, pin_run, blank in (("ep1", V1_RUN, False), ("ep2", None, True)):
            cur.execute("INSERT INTO metatube.yt_pin (channel_id, subject, series, episode, lang, pin_run, "
                        "blank_caption) VALUES (%s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (channel_id, subject, series, episode, lang) DO UPDATE SET "
                        "pin_run = EXCLUDED.pin_run, blank_caption = EXCLUDED.blank_caption",
                        ("UCa", "sub", "ser", episode, "en", pin_run, blank))
        for kind, pid, privacy, added in (("episodes", "PLa", "public", ["vidA1", "vidU"]),
                                          ("shorts", None, "unlisted", [])):
            cur.execute("INSERT INTO metatube.yt_playlist (channel_id, subject, series, lang, kind, "
                        "playlist_id, title, description, privacy, added) "
                        "VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                        "ON CONFLICT (channel_id, subject, series, lang, kind) DO UPDATE SET "
                        "playlist_id = EXCLUDED.playlist_id, title = EXCLUDED.title, "
                        "description = EXCLUDED.description, privacy = EXCLUDED.privacy, added = EXCLUDED.added",
                        ("UCa", "sub", "ser", "en", kind, pid, f"Ser {kind}", "about", privacy, Jsonb(added)))
        for vid, days in (("vidA1", ("2026-12-01", "2026-12-02")), (V1_ORPHAN, ("2026-11-20",))):
            for day in days:
                cur.execute("INSERT INTO metatube.yt_daily (video_id, day, views, engaged_views, minutes, avd_s, avp, "
                            "likes, shares, comments, subs_gained) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, "
                            "%s) ON CONFLICT (video_id, day) DO UPDATE SET views = EXCLUDED.views",
                            (vid, day, 10, 8, 1.5, 9.0, 40.0, 1, 0, 0, 0))
            cur.execute("INSERT INTO metatube.yt_traffic (video_id, source, views, start_day, end_day) "
                        "VALUES (%s, %s, %s, %s, %s)", (vid, "SHORTS", 7, "2026-11-01", "2026-12-02"))
            cur.execute("INSERT INTO metatube.yt_retention (video_id, views_at_fetch, points) VALUES "
                        "(%s, (SELECT sum(views) FROM metatube.yt_daily WHERE video_id = %s), %s)",
                        (vid, vid, Jsonb([[0.0, 1.0], [1.0, 0.4]])))
        for sql in ("UPDATE metatube.channel SET added_at = %s",
                    ("UPDATE metatube.yt_video SET sidecar_updated_at = %s, first_seen_at = %s, "
                     "published_at = CASE WHEN video_id IS NULL THEN NULL ELSE %s::timestamptz END"),
                    "UPDATE metatube.yt_daily SET fetched_at = %s", "UPDATE metatube.yt_traffic SET fetched_at = %s",
                    "UPDATE metatube.yt_retention SET fetched_at = %s"):
            cur.execute(sql, (V1_TIME,) * sql.count("%s"))
    return {"channel": 2, "yt_video": len(rows), "yt_video_with_id": sum(1 for r in rows if r[4]), "yt_pin": 2,
            "yt_playlist": 2, "yt_daily": 3, "yt_traffic": 2, "yt_retention": 2}


def fingerprint(url: str) -> dict:
    """The `metatube` schema as it stands: columns, constraints, indexes, triggers, functions, views and every
    table's rows ordered by primary key (`schema_version.applied_at` left out)."""
    q = {
        "columns": "SELECT table_name, column_name, data_type, is_nullable, column_default, is_identity "
                   "FROM information_schema.columns WHERE table_schema = 'metatube' "
                   "ORDER BY table_name, ordinal_position",
        "constraints": "SELECT c.relname, k.conname, pg_get_constraintdef(k.oid) FROM pg_constraint k "
                       "JOIN pg_class c ON c.oid = k.conrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                       "WHERE n.nspname = 'metatube' ORDER BY 1, 2",
        "indexes": "SELECT indexname, indexdef FROM pg_indexes WHERE schemaname = 'metatube' ORDER BY 1",
        "triggers": "SELECT c.relname, t.tgname, pg_get_triggerdef(t.oid) FROM pg_trigger t "
                    "JOIN pg_class c ON c.oid = t.tgrelid JOIN pg_namespace n ON n.oid = c.relnamespace "
                    "WHERE n.nspname = 'metatube' AND NOT t.tgisinternal ORDER BY 1, 2",
        "functions": "SELECT p.proname, pg_get_functiondef(p.oid) FROM pg_proc p "
                     "JOIN pg_namespace n ON n.oid = p.pronamespace WHERE n.nspname = 'metatube' ORDER BY 1",
        "views": "SELECT c.relname, pg_get_viewdef(c.oid) FROM pg_class c "
                 "JOIN pg_namespace n ON n.oid = c.relnamespace WHERE n.nspname = 'metatube' AND c.relkind = 'v' "
                 "ORDER BY 1",
    }
    out: dict = {}
    with psycopg.connect(url, autocommit=True) as conn:
        for name, sql in q.items():
            out[name] = conn.execute(sql).fetchall()
        tables = [r[0] for r in conn.execute(
            "SELECT c.relname FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
            "WHERE n.nspname = 'metatube' AND c.relkind = 'r' ORDER BY 1").fetchall()]
        for table in tables:
            pk = [r[0] for r in conn.execute(
                "SELECT a.attname FROM pg_index i JOIN pg_attribute a ON a.attrelid = i.indrelid "
                "AND a.attnum = ANY (i.indkey) WHERE i.indrelid = %s::regclass AND i.indisprimary "
                "ORDER BY array_position(i.indkey::int2[], a.attnum)", (f"metatube.{table}",)).fetchall()]
            if table == "schema_version":
                out["rows:schema_version"] = conn.execute(
                    "SELECT version, compat FROM metatube.schema_version ORDER BY 1, 2").fetchall()
                continue
            order = ", ".join(pk) if pk else "1"
            out[f"rows:{table}"] = conn.execute(f"SELECT * FROM metatube.{table} ORDER BY {order}").fetchall()
    return out


def seed_publication(url: str, channel: str, *, subject: str, series: str = "", episode: str = "", lang: str = "en",
                     run_id: str, short: int | None = None, post_id: str | None = None,
                     sidecar: dict | None = None, title: str | None = None) -> int:
    """One YouTube publication (the store cut over, 0003), its channel's destination made when missing (titled
    `title`, else the channel id); the sidecar split by the adapter, status and posted_at by its rules. Returns the
    publication's id."""
    meta = youtube.split(sidecar or {})
    status = youtube.status_of(post_id, meta.platform_meta, datetime.now(UTC))
    with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
        cur = conn.cursor()
        cur.execute("INSERT INTO metatube.destination (platform, account_id, title) VALUES (%s, %s, %s) "
                    "ON CONFLICT (platform, account_id) DO NOTHING", (youtube.NAME, channel, title or channel))
        cur.execute("SELECT id FROM metatube.destination WHERE platform = %s AND account_id = %s",
                    (youtube.NAME, channel))
        dest = cur.fetchone()[0]
        cur.execute("INSERT INTO metatube.publication (destination_id, platform, subject, series, episode, lang, "
                    "run_id, short_number, post_id, url, status, posted_at, title, description, tags, "
                    "platform_meta) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                    "RETURNING id",
                    (dest, youtube.NAME, subject, series, episode, lang, run_id, short, post_id,
                     youtube.url_of(post_id) if post_id else None, status,
                     youtube.posted_at_of(meta.platform_meta), meta.title, meta.description, meta.tags,
                     Jsonb(meta.platform_meta)))
        return cur.fetchone()[0]


def remove_publication(url: str, post_id: str) -> None:
    """Mark a publication removed, as replace-deleted does."""
    with psycopg.connect(url, autocommit=True) as conn, conn.transaction():
        conn.execute("SELECT set_config('metatube.remove_post_id', %s, true)", (post_id,))
        conn.execute("UPDATE metatube.publication SET status = 'removed' WHERE post_id = %s", (post_id,))


def role_of(rel: str) -> str:
    if rel.startswith("video/shorts/"):
        return "short" if rel.endswith(".mp4") else "short_srt"
    if rel.startswith("video/cinematic/"):
        return "cinematic" if rel.endswith(".mp4") else "cinematic_srt"
    if rel.startswith("video/") and rel.count("/") == 1:
        return "video" if rel.endswith(".mp4") else "srt" if rel.endswith(".srt") else "file"
    return "file"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob_key(digest: str) -> str:
    return f"sha256/{digest[:2]}/{digest}"


def started(run_id: str) -> datetime:
    return datetime.strptime(run_id, "%Y%m%d-%H%M%S").replace(tzinfo=UTC)


def seed_walker_run(conn, subject: str, series: str, episode: str, lang: str, run_id: str,
                    files: dict[str, bytes] | None = None, shorts=(), timeline=None, started_at=None,
                    synced: bool = True) -> dict[str, str]:
    """One run with its files (rel_path -> bytes), Shorts (dicts: number, title, hook, why, from_s, to_s, rel_path)
    and timeline document. `conn` is a URL or a connection. Returns rel_path -> sha256."""
    files = files or {}
    own = isinstance(conn, str)
    c = psycopg.connect(conn, autocommit=True) if own else conn
    try:
        with c.transaction():
            cur = c.cursor()
            cur.execute("INSERT INTO walker.subject (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (subject,))
            cur.execute("SELECT id FROM walker.subject WHERE name = %s", (subject,))
            sid = cur.fetchone()[0]
            cur.execute("INSERT INTO walker.owner (subject_id, series, episode) VALUES (%s, %s, %s) "
                        "ON CONFLICT DO NOTHING", (sid, series, episode))
            cur.execute("SELECT id FROM walker.owner WHERE subject_id = %s AND series = %s AND episode = %s",
                        (sid, series, episode))
            oid = cur.fetchone()[0]
            cur.execute("INSERT INTO walker.run (owner_id, lang, run_id, machine, walker_version, started_at, "
                        "synced_at) VALUES (%s, %s, %s, 'm1', '1.0.0', %s, %s) RETURNING id",
                        (oid, lang, run_id, started_at or started(run_id), datetime.now(UTC) if synced else None))
            rid = cur.fetchone()[0]
            shas, ids = {}, {}
            for rel, data in files.items():
                d = sha(data)
                shas[rel] = d
                cur.execute("INSERT INTO walker.stored_file (run_id, role, rel_path, bytes, sha256, blob_key, machine) "
                            "VALUES (%s, %s, %s, %s, %s, %s, 'm1') RETURNING id",
                            (rid, role_of(rel), rel, len(data), d, blob_key(d)))
                ids[rel] = cur.fetchone()[0]
            for s in shorts:
                cur.execute("INSERT INTO walker.short (run_id, number, title, hook, why, from_s, to_s, file_id) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                            (rid, s["number"], s.get("title", ""), s.get("hook", ""), s.get("why", ""),
                             s.get("from_s"), s.get("to_s"), ids.get(s.get("rel_path"))))
            if timeline is not None:
                cur.execute("INSERT INTO walker.run_doc (run_id, name, body, sha256, machine) "
                            "VALUES (%s, 'timeline', %s, 'x', 'm1')", (rid, psycopg.types.json.Jsonb(timeline)))
    finally:
        if own:
            c.close()
    return shas


def seed_blobs(conn_str: str, container: str, files: dict[str, bytes]) -> None:
    """Upload each file's bytes under its content key, with Walker's metadata."""
    from azure.storage.blob import ContainerClient

    client = ContainerClient.from_connection_string(conn_str, container)
    for data in files.values():
        d = sha(data)
        client.get_blob_client(blob_key(d)).upload_blob(data, overwrite=True,
                                                        metadata={"sha256": d, "bytes": str(len(data))})

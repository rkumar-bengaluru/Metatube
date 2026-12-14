"""The cutover's report: row counts before and after it, a preview of what each `yt_*` row would become, and notes
on the awkward rows. Plain SELECTs on a cursor the caller holds; the statuses and times are read in Python by the
YouTube adapter, so nothing here needs an SQL function that may not exist yet (0002's `ts_or_null`)."""

from __future__ import annotations

from datetime import datetime

from metatube_helper.platforms import youtube

# 0003's first statement, which PgStore.migrate also runs before it counts: the counts then see every write in flight
LOCK = ("LOCK TABLE metatube.channel, metatube.yt_video, metatube.yt_pin, metatube.yt_playlist, metatube.yt_daily,\n"
        "  metatube.yt_traffic, metatube.yt_retention IN EXCLUSIVE MODE;")

_ANALYTICS = ("daily", "traffic", "retention")
BEFORE = {"channel": "metatube.channel", "yt_video": "metatube.yt_video",
          "yt_video_with_id": "metatube.yt_video WHERE video_id IS NOT NULL", "yt_pin": "metatube.yt_pin",
          "yt_playlist": "metatube.yt_playlist", **{f"yt_{a}": f"metatube.yt_{a}" for a in _ANALYTICS}}
STATUSES = ("draft", "scheduled", "live", "removed")
AFTER = {"destination": "metatube.destination", "publication": "metatube.publication",
         **{f"publication_{s}": f"metatube.publication WHERE status = '{s}'" for s in STATUSES},
         "publication_revision": "metatube.publication_revision", "pin": "metatube.pin",
         "collection": "metatube.collection", **{f"publication_{a}": f"metatube.publication_{a}" for a in _ANALYTICS}}


def _table(cur, name: str) -> bool:
    """True when `metatube.<name>` is a table (after the cutover `yt_video` is a view)."""
    cur.execute("SELECT c.relkind FROM pg_class c JOIN pg_namespace n ON n.oid = c.relnamespace "
                "WHERE n.nspname = 'metatube' AND c.relname = %s", (name,))
    row = cur.fetchone()
    return row is not None and row[0] == "r"


def before_cutover(cur) -> bool:
    """True while the old tables are there (`channel` goes with the cutover)."""
    return _table(cur, "channel")


def counts(cur) -> dict[str, int]:
    """Row counts: of `channel` and the `yt_*` tables before the cutover, of the neutral tables after it (per status
    for publications). A table that is missing is left out."""
    names = BEFORE if before_cutover(cur) else AFTER
    out = {}
    for name, source in names.items():
        if _table(cur, source.split()[0].removeprefix("metatube.")):
            cur.execute(f"SELECT count(*) FROM {source}")
            out[name] = cur.fetchone()[0]
    return out


def _videos(cur) -> list[tuple]:
    cur.execute("SELECT video_id, run_id, short_number, sidecar FROM metatube.yt_video ORDER BY id")
    return cur.fetchall()


def _meta(sidecar) -> dict:
    """A sidecar as a dict; one that is not a JSON object (never written by MetaTube) reads as empty, and notes
    says how many there are."""
    return sidecar if isinstance(sidecar, dict) else {}


def _orphan_analytics(cur) -> int:
    total = 0
    for a in _ANALYTICS:
        cur.execute(f"SELECT count(*) FROM metatube.yt_{a} x WHERE NOT EXISTS "
                    f"(SELECT 1 FROM metatube.yt_video v WHERE v.video_id = x.video_id)")
        total += cur.fetchone()[0]
    return total


def _count(cur, sql: str) -> int:
    cur.execute(sql)
    return cur.fetchone()[0]


def preview(cur, now: datetime) -> dict:
    """What 0003 would do to the store as it stands: `before` (the counts now), `would_become` (the counts after it,
    each publication's status by the adapter's rule at `now`, plus the rows of run '', Shorts, playlists with no id
    and analytics rows of a video no row holds) and `notes`."""
    before = counts(cur)
    videos, orphans = _videos(cur), _orphan_analytics(cur)
    statuses = {s: 0 for s in STATUSES}
    for video_id, _run, _short, sidecar in videos:
        statuses[youtube.status_of(video_id, {"publish_at": _meta(sidecar).get("publish_at")}, now)] += 1
    would = {"destination": before["channel"], "publication": before["yt_video"],
             **{f"publication_{s}": n for s, n in statuses.items()},
             "publication_revision": before["yt_video_with_id"], "pin": before["yt_pin"],
             "collection": before["yt_playlist"], **{f"publication_{a}": before[f"yt_{a}"] for a in _ANALYTICS},
             "run_unknown": sum(1 for v in videos if v[1] == ""),
             "shorts": sum(1 for v in videos if v[2] is not None),
             "collections_without_id": _count(cur, "SELECT count(*) FROM metatube.yt_playlist "
                                                   "WHERE playlist_id IS NULL"),
             "orphan_analytics": orphans}
    return {"before": before, "would_become": would, "notes": notes(cur, videos, orphans)}


def _plural(n: int, one: str, many: str) -> str:
    return f"{n} {one if n == 1 else many}"


def notes(cur, videos: list[tuple] | None = None, orphans: int | None = None) -> list[str]:
    """The awkward rows the cutover keeps, one line each, and only those whose count is not zero. `videos` and
    `orphans` are `preview`'s own reads, passed on so the rows are scanned once."""
    videos = _videos(cur) if videos is None else videos
    orphans = _orphan_analytics(cur) if orphans is None else orphans
    unknown = sum(1 for v in videos if v[1] == "")
    not_object = sum(1 for *_, sc in videos if not isinstance(sc, dict))
    videos = [(vid, run, short, sc) for vid, run, short, sc in videos if isinstance(sc, dict)]
    other_id = sum(1 for vid, _r, _s, sc in videos if sc.get("video_id") is not None and sc["video_id"] != vid)
    bad_publish = sum(1 for *_, sc in videos if "publish_at" in sc and youtube.offset_time(sc["publish_at"]) is None)
    bad_upload = sum(1 for *_, sc in videos if "uploaded_at" in sc and youtube.offset_time(sc["uploaded_at"]) is None)
    wrong_type = sum(1 for *_, sc in videos for k in youtube.MOVED
                     if k in sc and getattr(youtube.split({k: sc[k]}), k) is None)
    no_id = _count(cur, "SELECT count(*) FROM metatube.yt_playlist WHERE playlist_id IS NULL")
    lines = [
        (not_object, _plural(not_object, "sidecar is", "sidecars are") + " not a JSON object, which the cutover cannot "
                    "split; fix it before store migrate"),
        (other_id, _plural(other_id, "sidecar names", "sidecars name") + " a video_id other than its row's; the row's "
                   "id is kept"),
        (bad_publish, _plural(bad_publish, "publish_at is", "publish_at values are") + " not a time with an offset; "
                      "kept as written, read as no schedule"),
        (bad_upload, _plural(bad_upload, "uploaded_at is", "uploaded_at values are") + " not a time with an offset; "
                     "kept as written, posted_at comes from YouTube's published_at alone"),
        (wrong_type, _plural(wrong_type, "title, description or tags field is", "title, description or tags fields "
                     "are") + " of another type; kept in platform_meta"),
        (no_id, _plural(no_id, "playlist has", "playlists have") + " no id yet; kept with platform_id NULL"),
        (orphans, _plural(orphans, "analytics row is", "analytics rows are") + " of a video no row holds; kept by "
                  "post id"),
        (unknown, _plural(unknown, "row has", "rows have") + " run_id '' (run unknown); it may be filled once"),
    ]
    return [text for n, text in lines if n]

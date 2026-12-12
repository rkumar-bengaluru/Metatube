"""YouTube analytics of a Walker source's videos: `fetch` (from YouTube into `yt_daily`, `yt_traffic` and
`yt_retention`) and `report` (Markdown from those tables, read-only, with the sentence on screen at each drop of the
retention curve).

Daily numbers and traffic sources come from `ytstudio analytics query -o json --raw` (a JSON list of records keyed by
column name); the retention curve from `yt_analytics.py` under ytstudio's Python (its dimension is not in ytstudio's
list)."""

from __future__ import annotations

import json
import re
from dataclasses import dataclass
from datetime import date, datetime, timedelta

from metatube_helper.store import walker_read
from metatube_helper.store.keys import YtKey
from metatube_helper.store.settings import StoreError
from metatube_helper.walker import WalkerSource

DAILY_METRICS = ("views,engagedViews,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,shares,"
                 "comments,subscribersGained")
SCOPE = re.compile(r"insufficient|ACCESS_TOKEN_SCOPE|scope", re.IGNORECASE)
NO_CURVE = "no curve yet"


@dataclass
class DailyRow:
    day: date
    views: int | None
    engaged_views: int | None
    minutes: float | None
    avd_s: float | None
    avp: float | None
    likes: int | None
    shares: int | None
    comments: int | None
    subs_gained: int | None


def _query(metrics: str, dimension: str, video_id: str, start: date, end: date) -> list[str]:
    # the id rides inside `video==<id>`, so one that starts with "-" is never read as an option
    return ["analytics", "query", "-m", metrics, "-d", dimension, "-f", f"video=={video_id}", "-s", start.isoformat(),
            "-e", end.isoformat(), "-o", "json", "--raw"]


def daily_argv(video_id: str, start: date, end: date) -> list[str]:
    return _query(DAILY_METRICS, "day", video_id, start, end)


def traffic_argv(video_id: str, start: date, end: date) -> list[str]:
    return _query("views", "insightTrafficSourceType", video_id, start, end)


def _records(stdout: str) -> list[dict]:
    from metatube_helper.ytstudio import _json_of

    try:
        data = _json_of(stdout)
    except ValueError:
        raise ValueError(f"no JSON in ytstudio's output: {stdout.strip()[:200]!r}") from None
    if not isinstance(data, list) or not all(isinstance(r, dict) for r in data):
        raise ValueError("ytstudio's output is not a list of records")
    return data


def _int(v) -> int | None:
    return None if v is None else int(round(float(v)))


def _float(v) -> float | None:
    return None if v is None else float(v)


def parse_daily(stdout: str) -> list[DailyRow]:
    return [DailyRow(date.fromisoformat(str(r["day"])), _int(r.get("views")), _int(r.get("engagedViews")),
                     _float(r.get("estimatedMinutesWatched")), _float(r.get("averageViewDuration")),
                     _float(r.get("averageViewPercentage")), _int(r.get("likes")), _int(r.get("shares")),
                     _int(r.get("comments")), _int(r.get("subscribersGained")))
            for r in _records(stdout)]


def parse_traffic(stdout: str) -> list[tuple[str, int]]:
    return [(str(r["insightTrafficSourceType"]), _int(r.get("views")) or 0) for r in _records(stdout)]


def daily_start(last_day: date | None, published: date | None, today: date, days: int) -> date:
    """Where a daily fetch starts: two days before the last day stored (YouTube revises the last days), else the
    later of the publish day and `days` ago."""
    if last_day is not None:
        return last_day - timedelta(days=2)
    window = today - timedelta(days=days)
    return max(published, window) if published else window


# -- fetch ----------------------------------------------------------------------------------------------------------

def _owner(src: WalkerSource) -> tuple[str, str]:
    return str(src.repo_name), (str(src.series_name) if src.kind == "series" else "")


def video_rows(ctx, src: WalkerSource, lang: str | None, channel: str | None = None) -> list[dict]:
    """The source's `yt_video` rows that hold a video id (of one language and channel when given)."""
    subject, series = _owner(src)
    sql = ("SELECT channel_id, video_id, episode, lang, run_id, short_number, sidecar, published_at "
           "FROM metatube.yt_video WHERE subject = %s AND series = %s AND video_id IS NOT NULL")
    params: list = [subject, series]
    if lang:
        sql += " AND lang = %s"
        params.append(lang)
    if channel:
        sql += " AND channel_id = %s"
        params.append(channel)
    with ctx.store.snapshot() as cur:
        cur.execute(sql + " ORDER BY episode, lang, short_number NULLS FIRST, run_id, video_id", params)
        names = [d.name for d in cur.description]
        return [dict(zip(names, r)) for r in cur.fetchall()]


def _day(value) -> date | None:
    if isinstance(value, datetime):
        return value.date()
    if isinstance(value, date):
        return value
    if isinstance(value, str) and value:
        try:
            return datetime.fromisoformat(value.replace("Z", "+00:00")).date()
        except ValueError:
            return None
    return None


def _published(ctx, row: dict, run, profile) -> date | None:
    """The row's publish day; filled in from the sidecar's `uploaded_at`, else from YouTube, when the row has none."""
    if row["published_at"] is not None:
        return _day(row["published_at"])
    found = (row["sidecar"] or {}).get("uploaded_at")
    when = found if _day(found) else None
    if when is None:
        from metatube_helper.ytstudio import _json_of

        r = run(["videos", "show", "-o", "json", "--", row["video_id"]], profile)
        if r.returncode == 0:
            try:
                when = _json_of(r.stdout).get("published_at")
            except ValueError:
                when = None
    if not _day(when):
        return None
    import psycopg

    from metatube_helper.store.rows import plain_error

    try:
        with ctx.store.transaction() as cur:
            cur.execute("UPDATE metatube.yt_video SET published_at = %s::timestamptz WHERE video_id = %s AND "
                        "published_at IS NULL", (str(when), row["video_id"]))
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None
    return _day(when)


class _Failed(Exception):
    def __init__(self, detail: str, scope: bool = False):
        super().__init__(detail)
        self.scope = scope


def _ran(r, what: str) -> str:
    if r.returncode != 0:
        text = (r.stdout + r.stderr).strip()
        raise _Failed(f"{what} failed: {text[:300] or f'exit {r.returncode}'}", bool(SCOPE.search(text)))
    return r.stdout


def fetch_one(ctx, row: dict, days: int, today: date, run, run_py, profile) -> dict:
    import psycopg
    from psycopg.types.json import Jsonb

    from metatube_helper.store.rows import plain_error

    vid = row["video_id"]
    published = _published(ctx, row, run, profile)
    with ctx.store.snapshot() as cur:
        cur.execute("SELECT max(day) FROM metatube.yt_daily WHERE video_id = %s", (vid,))
        last = cur.fetchone()[0]
    start = daily_start(last, published, today, days)
    window = daily_start(None, published, today, days)
    daily = parse_daily(_ran(run(daily_argv(vid, start, today), profile), "the daily query"))
    traffic = parse_traffic(_ran(run(traffic_argv(vid, window, today), profile), "the traffic query"))
    r = run_py("yt_analytics.py", ["retention", "--start", (published or window).isoformat(), "--end",
                                   today.isoformat(), "--", vid], profile)
    try:
        out = json.loads(r.stdout.strip().splitlines()[-1]) if r.stdout.strip() else {}
    except ValueError:
        out = {}
    if r.returncode != 0 or "points" not in out:
        detail = out.get("error") or (r.stdout + r.stderr).strip()[:300] or f"exit {r.returncode}"
        raise _Failed(f"the retention query failed: {detail}", bool(out.get("scope")))
    points = out["points"]
    try:
        with ctx.store.transaction() as cur:
            for d in daily:
                cur.execute("INSERT INTO metatube.yt_daily (video_id, day, views, engaged_views, minutes, avd_s, avp, "
                            "likes, shares, comments, subs_gained) VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s) "
                            "ON CONFLICT (video_id, day) DO UPDATE SET views = EXCLUDED.views, engaged_views = "
                            "EXCLUDED.engaged_views, minutes = EXCLUDED.minutes, avd_s = EXCLUDED.avd_s, avp = "
                            "EXCLUDED.avp, likes = EXCLUDED.likes, shares = EXCLUDED.shares, comments = "
                            "EXCLUDED.comments, subs_gained = EXCLUDED.subs_gained, fetched_at = now()",
                            (vid, d.day, d.views, d.engaged_views, d.minutes, d.avd_s, d.avp, d.likes, d.shares,
                             d.comments, d.subs_gained))
            cur.execute("DELETE FROM metatube.yt_traffic WHERE video_id = %s", (vid,))
            for source, views in traffic:
                cur.execute("INSERT INTO metatube.yt_traffic (video_id, source, views, start_day, end_day) "
                            "VALUES (%s, %s, %s, %s, %s)", (vid, source, views, window, today))
            if points:
                cur.execute("INSERT INTO metatube.yt_retention (video_id, views_at_fetch, points) VALUES "
                            "(%s, (SELECT sum(views) FROM metatube.yt_daily WHERE video_id = %s), %s)",
                            (vid, vid, Jsonb(points)))
    except psycopg.Error as e:
        raise plain_error(e, profile) from None
    return {"days": len(daily), "traffic_sources": len(traffic),
            "retention": "stored" if points else NO_CURVE, "from": start.isoformat(), "to": today.isoformat()}


def fetch(ctx, src: WalkerSource, lang: str | None, days: int, today: date, run, run_py) -> tuple[list[dict], bool]:
    """Fetch every video of the source on the profile's live channel; (results, a scope error was seen). Videos of
    other channels are skipped: their analytics need a profile logged in to them."""
    from metatube_helper.channel import live_channel

    live = live_channel(ctx.profile)
    out, scope = [], False
    for row in video_rows(ctx, src, lang):
        base = {"video_id": row["video_id"], "channel": row["channel_id"], "episode": row["episode"] or None,
                "lang": row["lang"], "short_number": row["short_number"]}
        if row["channel_id"] != live.channel_id:
            title = ctx.titles.get(row["channel_id"], row["channel_id"])
            out.append({**base, "status": "skipped",
                        "detail": f"channel {title} ({row['channel_id']}); log a profile in to it"})
            continue
        try:
            out.append({**base, "status": "ok", **fetch_one(ctx, row, days, today, run, run_py, ctx.profile)})
        except _Failed as e:
            scope = scope or e.scope
            out.append({**base, "status": "failed", "detail": str(e)})
        except (StoreError, ValueError, KeyError) as e:
            out.append({**base, "status": "failed", "detail": str(e) or type(e).__name__})
    return out, scope


# -- report ---------------------------------------------------------------------------------------------------------

def drops(points: list[list[float]], n: int = 3) -> list[tuple[float, float]]:
    """The `n` largest falls of audience_watch_ratio between consecutive points, as (ratio where it fell, fall):
    largest first, ties by the earlier ratio."""
    falls = [(float(b[0]), float(a[1]) - float(b[1])) for a, b in zip(points, points[1:])]
    falls = [f for f in falls if f[1] > 0]
    return sorted(falls, key=lambda f: (-round(f[1], 12), f[0]))[:n]


def _sentences(timeline) -> list[dict] | None:
    try:
        found = [s for scene in timeline["scenes"] for s in scene["sentences"]]
        for s in found:
            float(s["start"]), float(s["duration"]), str(s["text"])
        return found
    except (KeyError, TypeError, ValueError):
        return None


def sentence_at(timeline: dict, seconds: float) -> str | None:
    """The sentence on screen at `seconds`: its [start, start + duration) holds it. None for another shape."""
    found = _sentences(timeline)
    if found is None:
        return None
    for s in found:
        start = float(s["start"])
        if start <= seconds < start + float(s["duration"]):
            return str(s["text"])
    return None


def cut_length(timeline: dict) -> float | None:
    """The cut's length: the timeline's `total` when it has one, else the end of its last sentence (a CTA card or a
    tail after it is then not counted, hence "approx.")."""
    total = timeline.get("total") if isinstance(timeline, dict) else None
    if isinstance(total, (int, float)) and not isinstance(total, bool) and total > 0:
        return float(total)
    found = _sentences(timeline)
    return max((float(s["start"]) + float(s["duration"]) for s in found), default=None) if found else None


def mmss(seconds: float) -> str:
    total = int(round(seconds))
    return f"{total // 60}:{total % 60:02d}"


def _video_report(ctx, src: WalkerSource, row: dict) -> list[str]:
    vid = row["video_id"]
    title = (row["sidecar"] or {}).get("title") or vid
    with ctx.store.snapshot() as cur:
        cur.execute("SELECT sum(views), sum(minutes), min(day) FROM metatube.yt_daily WHERE video_id = %s", (vid,))
        views, minutes, first = cur.fetchone()
        cur.execute("SELECT source, views FROM metatube.yt_traffic WHERE video_id = %s ORDER BY views DESC, source",
                    (vid,))
        traffic = cur.fetchall()
        cur.execute("SELECT points FROM metatube.yt_retention WHERE video_id = %s ORDER BY fetched_at DESC, id DESC "
                    "LIMIT 1", (vid,))
        curve = cur.fetchone()
    lines = [f"## {title} ({vid})", ""]
    views = int(views) if views is not None else None  # sum(bigint) is numeric
    if views is None:
        return lines + ["No analytics fetched yet: run metatube-helper analytics fetch.", ""]
    avd = f"{mmss(float(minutes) * 60 / views)}" if views and minutes is not None else "unknown"
    lines += [f"- Views (since {first.isoformat()}): {views}", f"- Average view duration: {avd}"]
    if traffic:
        lines.append("- Traffic sources: " + ", ".join(f"{s} {v}" for s, v in traffic))
    if curve is None:
        return lines + ["- Retention: " + NO_CURVE, ""]
    key = YtKey(*_owner(src), row["episode"], row["lang"], row["run_id"], None)
    timeline = walker_read.timeline(ctx.store, key) if row["run_id"] else None
    span = None
    if row["short_number"] is not None and row["run_id"]:
        run = next((r for r in walker_read.runs(ctx.store, key.subject, key.series, key.episode, key.lang)
                    if r.key.run_id == key.run_id), None)
        short = next((s for s in (run.shorts if run else []) if s.number == row["short_number"]), None)
        if short and short.start is not None and short.end is not None:
            span = (float(short.start), float(short.end) - float(short.start))
    length = cut_length(timeline) if timeline is not None and row["short_number"] is None else None
    lines.append("- Largest drops:")
    for ratio, fall in drops(curve[0]):
        at = span[0] + ratio * span[1] if span else (ratio * length if length else None)
        said = sentence_at(timeline, at) if (timeline is not None and at is not None) else None
        where = f"at approx. {mmss(at)}" if at is not None else f"at {ratio:.0%} of the video"
        lines.append(f"  - {where} (-{round(fall * 100)}%): " + (f'"{said}"' if said else "sentence unknown"))
    return lines + [""]


def report(ctx, src: WalkerSource, channel: str, lang: str | None) -> str:
    subject, series = _owner(src)
    title = ctx.titles.get(channel, channel)
    lines = [f"# Analytics: {subject}{'/' + series if series else ''} on {title} ({channel})", ""]
    rows = video_rows(ctx, src, lang, channel)
    if not rows:
        return "\n".join(lines + ["No videos with an id on this channel.", ""])
    for row in rows:
        lines += _video_report(ctx, src, row)
    return "\n".join(lines)

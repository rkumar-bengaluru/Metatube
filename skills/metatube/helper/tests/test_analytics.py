"""analytics fetch: daily numbers, traffic sources and the retention curve into the store; no network."""

import json
from datetime import UTC, date, datetime

import psycopg
import pytest

from metatube_helper import cli, ytstudio
from metatube_helper.config import Config, save_config
from metatube_helper.store.analytics import DAILY_METRICS, daily_argv, daily_start, parse_daily, parse_traffic
from metatube_helper.ytstudio import RunResult
from store_seed import seed_publication
from test_store_mode import R1, R2, row, source


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


def test_daily_argv_exact():
    argv = daily_argv("-abc", date(2026, 12, 1), date(2026, 12, 11))
    assert argv[:6] == ["analytics", "query", "-m", DAILY_METRICS, "-d", "day"]
    assert argv[6:] == ["-f", "video==-abc", "-s", "2026-12-01", "-e", "2026-12-11", "-o", "json", "--raw"]


def test_daily_start_refetches_last_three_days():
    assert daily_start(date(2026, 12, 10), None, date(2026, 12, 11), 28) == date(2026, 12, 8)
    assert daily_start(None, date(2026, 12, 5), date(2026, 12, 11), 28) == date(2026, 12, 5)
    assert daily_start(None, date(2026, 1, 5), date(2026, 12, 11), 28) == date(2026, 11, 13)
    assert daily_start(None, None, date(2026, 12, 11), 7) == date(2026, 12, 4)


def test_parse_daily_ignores_update_notice():
    out = json.dumps([{"day": "2026-12-01", "views": 10, "engagedViews": 8, "estimatedMinutesWatched": 12.5,
                       "averageViewDuration": 75, "averageViewPercentage": 41.2, "likes": 1, "shares": 0,
                       "comments": 0, "subscribersGained": 2}]) + "\nUpdate available: 1.2.3 -> 1.3.0\n"
    [d] = parse_daily(out)
    assert (d.day, d.views, d.minutes, d.avd_s, d.subs_gained) == (date(2026, 12, 1), 10, 12.5, 75.0, 2)
    assert parse_traffic('[{"insightTrafficSourceType": "YT_SEARCH", "views": 7}]') == [("YT_SEARCH", 7)]


class FakeYouTube:
    """Answers the helper's ytstudio calls: daily, traffic, `videos show`; and its scripts: channel, retention."""

    def __init__(self):
        self.calls, self.views, self.points, self.fail = [], 10, [[0.01 * i, 1 - 0.005 * i, 0.5] for i in
                                                                  range(1, 101)], None
        self.channel = ("UCa", "A")

    def __call__(self, args, profile=None):
        self.calls.append(list(args))
        if self.fail:
            return RunResult(["ytstudio", *args], 1, "", self.fail)
        if args[:2] == ["videos", "show"]:
            return RunResult(["ytstudio", *args], 0, json.dumps({"published_at": "2026-12-01T09:00:00Z"}), "")
        if "day" in args:
            recs = [{"day": f"2026-12-{d:02d}", "views": self.views, "estimatedMinutesWatched": 1.5} for d in (9, 10)]
            return RunResult(["ytstudio", *args], 0, json.dumps(recs), "")
        recs = [{"insightTrafficSourceType": "YT_SEARCH", "views": self.views},
                {"insightTrafficSourceType": "SUGGESTED", "views": 3}]
        return RunResult(["ytstudio", *args], 0, json.dumps(recs), "")

    def python(self, script, args, profile=None):
        self.calls.append([script, *args])
        if script == "yt_channel.py":
            return RunResult([script], 0, json.dumps({"channel_id": self.channel[0], "title": self.channel[1]}), "")
        if self.fail:
            return RunResult([script], 1, json.dumps({"error": "HttpError 403", "scope": True}), "")
        return RunResult([script], 0, json.dumps({"points": self.points}), "")


@pytest.fixture
def yt(monkeypatch):
    f = FakeYouTube()
    monkeypatch.setattr(cli, "run_ytstudio", f)
    monkeypatch.setattr(ytstudio, "run_ytstudio_python", f.python)
    monkeypatch.setattr(cli, "_today", lambda: date(2026, 12, 11))
    return f


def test_analytics_bare_source_means_fetch(monkeypatch, capsys, tmp_path):
    seen = []
    monkeypatch.setattr(cli, "cmd_analytics_fetch", lambda a: seen.append((a.action, a.profile, a.source)) or 0)
    p = cli._parser()  # the parser binds fn at build time: rebuild it after the patch
    monkeypatch.setattr(cli, "_parser", lambda: p)
    s = str(tmp_path)
    assert cli.main(["analytics", s]) == 0 and cli.main(["analytics", "--profile", "p", s]) == 0
    assert cli.main(["analytics", "fetch", "--days", "7", s]) == 0
    assert seen == [("fetch", None, s), ("fetch", "p", s), ("fetch", None, s)]
    assert cli._analytics_default(["analytics", "--channel", s]) == ["analytics", "fetch", "--channel", s]


@pytest.fixture
def env(configured_store, tmp_path, yt):
    save_config(Config(channel_id="UCa"))
    configured_store.src = source(tmp_path)
    configured_store.yt = yt
    return configured_store


def table(db_url, sql):
    with psycopg.connect(db_url, autocommit=True) as c:
        return c.execute(sql).fetchall()


@pytest.mark.docker
def test_fetch_upserts_daily_and_replaces_traffic(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    code, out = run(capsys, "analytics", str(env.src))
    assert code == 0 and out["videos"][0]["status"] == "ok" and out["videos"][0]["retention"] == "stored"
    env.yt.views = 20
    code, out = run(capsys, "analytics", "fetch", str(env.src))
    assert code == 0
    assert table(env.db_url, "SELECT day, views FROM metatube.publication_daily ORDER BY day") == [
        (date(2026, 12, 9), 20), (date(2026, 12, 10), 20)]
    assert sorted(table(env.db_url, "SELECT source, views FROM metatube.publication_traffic")) == [
        ("SUGGESTED", 3), ("YT_SEARCH", 20)]
    ret = table(env.db_url, "SELECT views_at_fetch, jsonb_array_length(points) FROM metatube.publication_retention "
                            "ORDER BY id")
    assert ret == [(20, 100), (40, 100)]
    assert table(env.db_url, "SELECT posted_at FROM metatube.publication") == [
        (datetime(2026, 12, 1, 9, tzinfo=UTC),)]
    shows = [c for c in env.yt.calls if c[:2] == ["videos", "show"]]
    assert shows == [["videos", "show", "-o", "json", "--", "abcDEF12345"]]  # filled once, then the row has it
    daily = [c for c in env.yt.calls if "day" in c]
    assert daily[0][daily[0].index("-s") + 1] == "2026-12-01" and daily[1][daily[1].index("-s") + 1] == "2026-12-08"


@pytest.mark.docker
def test_fetch_uses_uploaded_at_before_youtube(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345",
        sidecar={"title": "t", "uploaded_at": "2026-12-03T10:00:00+00:00"})
    run(capsys, "analytics", str(env.src))
    assert not [c for c in env.yt.calls if c[:2] == ["videos", "show"]]
    assert table(env.db_url, "SELECT posted_at::date FROM metatube.publication") == [(date(2026, 12, 3),)]


@pytest.mark.docker
def test_fetch_skips_other_channel_rows(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    row(env.db_url, "UCb", "ep1", "en", R1, video_id="bbbDEF12345", sidecar={"title": "t"})
    code, out = run(capsys, "analytics", str(env.src))
    by_id = {v["video_id"]: v for v in out["videos"]}
    assert code == 0 and by_id["bbbDEF12345"]["status"] == "skipped"
    assert by_id["bbbDEF12345"]["detail"] == "channel B (UCb); log a profile in to it"
    assert not [c for c in env.yt.calls if any("bbbDEF12345" in x for x in c)]


@pytest.mark.docker
def test_no_curve_yet(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    env.yt.points = []
    code, out = run(capsys, "analytics", str(env.src))
    assert code == 0 and out["videos"][0]["retention"] == "no curve yet"
    assert table(env.db_url, "SELECT count(*) FROM metatube.publication_retention") == [(0,)]


@pytest.mark.docker
def test_scope_error_says_log_in_again(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    env.yt.fail = "HttpError 403: Request had insufficient authentication scopes."
    code, out = run(capsys, "analytics", str(env.src))
    assert code == 1 and out["videos"][0]["status"] == "failed" and "ytstudio login" in out["scope_error"]
    assert table(env.db_url, "SELECT count(*) FROM metatube.publication_daily") == [(0,)]


@pytest.mark.docker
def test_retention_passes_dash_id_after_double_dash(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="-bcDEF12345", sidecar={"title": "t"})
    assert run(capsys, "analytics", str(env.src))[0] == 0
    ret = next(c for c in env.yt.calls if c[0] == "yt_analytics.py")
    assert ret[-2:] == ["--", "-bcDEF12345"]


@pytest.mark.docker
def test_published_update_refused_is_a_plain_error(env, capsys, monkeypatch):
    from contextlib import contextmanager

    from metatube_helper.store.rows import PgStore

    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})

    class FailingCursor:
        def execute(self, sql, *a, **k):
            raise psycopg.errors.InsufficientPrivilege("permission denied for table publication")

    @contextmanager
    def failing(self):
        yield FailingCursor()

    monkeypatch.setattr(PgStore, "transaction", failing)
    code, out = run(capsys, "analytics", str(env.src))
    [v] = out["videos"]
    assert code == 1 and v["status"] == "failed" and v["detail"]
    assert "permission denied" not in v["detail"]  # plain_error names the class, never the server's message


def remove(db_url, post_id):
    """Mark a publication removed, as replace-deleted does."""
    with psycopg.connect(db_url, autocommit=True) as c, c.transaction():
        c.execute("SELECT set_config('metatube.remove_post_id', %s, true)", (post_id,))
        c.execute("UPDATE metatube.publication SET status = 'removed' WHERE post_id = %s", (post_id,))


@pytest.mark.docker
def test_analytics_keyed_by_post(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    assert run(capsys, "analytics", str(env.src))[0] == 0
    assert table(env.db_url, "SELECT DISTINCT platform, post_id FROM metatube.publication_daily") == [
        ("youtube", "abcDEF12345")]
    assert table(env.db_url, "SELECT DISTINCT platform, post_id FROM metatube.publication_traffic") == [
        ("youtube", "abcDEF12345")]
    assert table(env.db_url, "SELECT platform, post_id, views_at_fetch FROM metatube.publication_retention") == [
        ("youtube", "abcDEF12345", 20)]


@pytest.mark.docker
def test_analytics_sums_only_its_platform(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    with psycopg.connect(env.db_url, autocommit=True) as c:  # the same id on another platform is another post
        c.execute("INSERT INTO metatube.publication_daily (platform, post_id, day, views) VALUES "
                  "('x', 'abcDEF12345', '2026-12-20', 1000)")
    assert run(capsys, "analytics", str(env.src))[0] == 0
    daily = [c for c in env.yt.calls if "day" in c]
    assert daily[0][daily[0].index("-s") + 1] == "2026-12-01"  # not two days before the other platform's last day
    assert table(env.db_url, "SELECT views_at_fetch FROM metatube.publication_retention") == [(20,)]


@pytest.mark.docker
def test_removed_post_not_fetched(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="oldDEF12345", sidecar={"title": "t"})
    remove(env.db_url, "oldDEF12345")
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="newDEF12345", sidecar={"title": "t"})
    row(env.db_url, "UCa", "ep2", "en", R2, sidecar={"title": "a draft"})
    code, out = run(capsys, "analytics", str(env.src))
    assert code == 0 and [v["video_id"] for v in out["videos"]] == ["newDEF12345"]
    assert not [c for c in env.yt.calls if any("oldDEF12345" in x for x in c)]
    assert table(env.db_url, "SELECT post_id, posted_at IS NULL FROM metatube.publication ORDER BY id") == [
        ("oldDEF12345", True), ("newDEF12345", False), (None, True)]


@pytest.mark.docker
def test_scheduled_post_fetched(env, capsys):
    seed_publication(env.db_url, "UCa", subject="myrepo", series="cube-gs", episode="ep1", run_id=R1,
                     post_id="schDEF12345", title="A",
                     sidecar={"title": "t", "publish_at": f"{datetime.now(UTC).year + 1}-01-01T00:00:00Z"})
    code, out = run(capsys, "analytics", str(env.src))
    assert code == 0 and [v["video_id"] for v in out["videos"]] == ["schDEF12345"]
    assert table(env.db_url, "SELECT status FROM metatube.publication") == [("scheduled",)]


@pytest.mark.docker
def test_bare_date_uploaded_at_is_not_stored(env, capsys):
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t", "uploaded_at": "2026-12-03"})
    assert run(capsys, "analytics", str(env.src))[0] == 0
    assert not [c for c in env.yt.calls if c[:2] == ["videos", "show"]]
    daily = [c for c in env.yt.calls if "day" in c]
    assert daily[0][daily[0].index("-s") + 1] == "2026-12-03"  # the day is used
    assert table(env.db_url, "SELECT posted_at FROM metatube.publication") == [(None,)]  # no time to store

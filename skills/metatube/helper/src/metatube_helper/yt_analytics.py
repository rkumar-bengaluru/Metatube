"""Print one video's audience-retention curve. Run by ytstudio's own Python, never imported by the helper.

`ytstudio analytics query` cannot ask for `elapsedVideoTimeRatio` (its dimension list lacks it), so the curve comes
from the YouTube Analytics API through ytstudio.services, as `yt_channel.py` gets the channel: MetaTube never opens
ytstudio's token or client-secret files. The profile comes from the YTSTUDIO_PROFILE env var, which ytstudio honours.

    yt_analytics.py retention VIDEO_ID --start YYYY-MM-DD --end YYYY-MM-DD

prints `{"points": [[elapsed_ratio, audience_watch_ratio, relative_retention], ...]}` (100 points; `[]` when YouTube
has no curve yet), or `{"error": ..., "scope": true}` when the login lacks the analytics scope.
"""

import argparse
import contextlib
import json
import sys


def retention(video_id: str, start: str, end: str) -> list[list[float]]:
    from ytstudio.services import get_analytics_service

    # ytstudio prints its own messages to stdout; keep stdout for our single JSON object.
    with contextlib.redirect_stdout(sys.stderr):
        resp = get_analytics_service().reports().query(
            ids="channel==MINE", metrics="audienceWatchRatio,relativeRetentionPerformance",
            dimensions="elapsedVideoTimeRatio", filters=f"video=={video_id}", startDate=start, endDate=end,
        ).execute()
    return [[float(x) for x in row[:3]] for row in resp.get("rows") or []]


def _scope_error(e: BaseException) -> bool:
    status = getattr(getattr(e, "resp", None), "status", None)
    text = str(e).lower()
    return status == 403 and ("insufficient" in text or "scope" in text)


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="yt_analytics.py")
    sub = p.add_subparsers(dest="command", required=True)
    r = sub.add_parser("retention")
    r.add_argument("video_id"); r.add_argument("--start", required=True); r.add_argument("--end", required=True)
    a = p.parse_args(argv)
    try:
        out = {"points": retention(a.video_id, a.start, a.end)}
    except BaseException as e:  # typer.Exit and HttpError both end here; never print credentials
        err = {"error": f"{type(e).__name__}: {e}"}
        if _scope_error(e):
            err["scope"] = True
        print(json.dumps(err))
        return 1
    print(json.dumps(out))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))

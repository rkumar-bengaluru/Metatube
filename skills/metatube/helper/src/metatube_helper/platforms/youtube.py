"""The YouTube adapter: sidecar split and join, times, status, url. Pure apart from account and post_gone."""
from __future__ import annotations

import re
from datetime import datetime

from . import Metadata

NAME = "youtube"
MOVED = ("title", "description", "tags")

# A time counts only with an explicit offset. Unanchored: use with fullmatch (never `$`, which matches before
# a trailing newline). Task 2's SQL copies it between ^ and $.
PUBLISH_AT_RE = re.compile(r"\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})", re.ASCII)

TIME_CASES = ["2027-01-01T00:00:00", "2027-01-01T00:00:00Z", "2027-01-01T00:00:00+05:30", "2027-01-01 00:00+0530",
              "2027-01-01T00:00:00+00:00\n", "2027-02-30T00:00:00+00:00", "tomorrow", "now", "infinity", "soon",
              "2027-01-01", ""]


def offset_time(text) -> datetime | None:
    if not isinstance(text, str) or not PUBLISH_AT_RE.fullmatch(text):
        return None
    try:
        return datetime.fromisoformat(text[:-1] + "+00:00" if text.endswith("Z") else text)
    except ValueError:
        return None


def posted_at_of(platform_meta: dict) -> datetime | None:
    return offset_time(platform_meta.get("uploaded_at"))


def _is_text(v) -> bool:
    return isinstance(v, str)


def _is_tags(v) -> bool:
    return isinstance(v, list) and all(isinstance(t, str) for t in v)


def split(sidecar: dict) -> Metadata:
    fits = {"title": _is_text, "description": _is_text, "tags": _is_tags}
    cols = {k: sidecar[k] for k in MOVED if k in sidecar and fits[k](sidecar[k])}
    rest = {k: v for k, v in sidecar.items() if k != "video_id" and k not in cols}
    return Metadata(cols.get("title"), cols.get("description"), cols.get("tags"), rest)


def join(meta: Metadata, post_id: str | None) -> dict:
    out = dict(meta.platform_meta)
    for k in MOVED:
        value = getattr(meta, k)
        if value is not None:
            out[k] = value
    if post_id is not None:
        out["video_id"] = post_id
    return out


def same_metadata(a: dict, b: dict) -> bool:
    return split(a) == split(b)


def status_of(post_id: str | None, platform_meta: dict, now: datetime) -> str:
    if post_id is None:
        return "draft"
    due = offset_time(platform_meta.get("publish_at"))
    return "scheduled" if due is not None and due > now else "live"


def url_of(post_id: str) -> str:
    return f"https://www.youtube.com/watch?v={post_id}"


def account(profile: str) -> tuple[str, str]:
    from .. import channel
    found = channel.live_channel(profile)
    return found.channel_id, found.title


def post_gone(post_id: str, profile: str) -> bool | None:
    from .. import ytstudio
    exists = ytstudio.video_exists(post_id, profile)
    return None if exists is None else not exists

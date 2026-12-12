"""Which YouTube channel a ytstudio profile is logged in to, and the checks that keep a write on its row's channel.

The channel comes from `yt_channel.py` run under ytstudio's own Python (through `ytstudio.services`), asked once per
profile per process; MetaTube never reads ytstudio's files."""

from __future__ import annotations

import json
from dataclasses import dataclass

from metatube_helper import ytstudio
from metatube_helper.config import load_config
from metatube_helper.store.settings import StoreError


@dataclass(frozen=True)
class Channel:
    channel_id: str
    title: str


_LIVE: dict[str, Channel] = {}


def forget() -> None:
    """Drop the per-process answers (tests; a new process starts empty)."""
    _LIVE.clear()


def _parse(stdout: str) -> dict:
    text = stdout.strip()
    try:
        return json.loads(text.splitlines()[-1]) if text else {}
    except (json.JSONDecodeError, IndexError):
        return {}


def live_channel(profile: str) -> Channel:
    """The channel `profile` is logged in to, asked of YouTube once per profile per process. RuntimeError with
    ytstudio's message when it cannot tell."""
    if profile in _LIVE:
        return _LIVE[profile]
    r = ytstudio.run_ytstudio_python("yt_channel.py", [], profile)
    out = _parse(r.stdout)
    if r.returncode != 0 or not out.get("channel_id"):
        why = out.get("error") or (r.stderr or r.stdout).strip()[-500:] or f"exit {r.returncode}"
        raise RuntimeError(f"cannot tell which channel profile {profile} is logged in to ({why}); "
                           f"check it with ytstudio login (YTSTUDIO_PROFILE={profile})")
    found = Channel(str(out["channel_id"]), str(out.get("title") or ""))
    _LIVE[profile] = found
    return found


class ChannelMismatch(Exception):
    """A write for one channel's row through a profile logged in to another."""

    def __init__(self, row_channel: str, row_title: str, live: Channel, profile: str):
        self.row_channel, self.row_title, self.live, self.profile = row_channel, row_title, live, profile
        super().__init__(f"this is channel {row_title} ({row_channel}); "
                         f"profile {profile} is logged in to {live.title} ({live.channel_id})")


def require_channel(row_channel: str, profile: str, titles: dict[str, str]) -> Channel:
    """The profile's live channel when it is the row's; ChannelMismatch otherwise. Call it before any YouTube write
    for the row."""
    live = live_channel(profile)
    if live.channel_id != row_channel:
        raise ChannelMismatch(row_channel, titles.get(row_channel, row_channel), live, profile)
    return live


def default_channel(profile: str, explicit: str | None) -> str:
    """The channel a command works on: the explicit value; else MetaTube's configured channel when `profile` is the
    configured profile; else the profile's live channel."""
    if explicit:
        return explicit
    cfg = load_config()
    if cfg.channel_id and profile == cfg.ytstudio_profile:
        return cfg.channel_id
    return live_channel(profile).channel_id


def ensure_registered(store, channel_id: str, profile: str) -> None:
    """A row's channel must be registered: registered now from the live lookup when `profile` is on it; otherwise a
    StoreError naming `channel register`."""
    if channel_id in store.channels():
        return
    live = live_channel(profile)
    if live.channel_id == channel_id:
        store.register_channel(live.channel_id, live.title)
        return
    raise StoreError(f"channel {channel_id} is not registered, and profile {profile} is logged in to {live.title} "
                     f"({live.channel_id}); run channel register --profile <a profile logged in to {channel_id}>")

"""A Walker series' playlists: one holding its live episodes in series order, and its Shorts playlist holding its
live Shorts (episode order, then Walker's number). Pure logic, no I/O."""

from metatube_helper.episodes import EpisodeState
from metatube_helper.manifest import PlaylistRecord
from metatube_helper.ytstudio import PlaylistItem

PRIVACY = ("public", "private", "unlisted")
TITLE_MAX = 150
DESCRIPTION_MAX = 5000
# Episodes that are on YouTube with an agreed video id. `disagreement` is left out: its id is in doubt.
LIVE = ("live", "live_run_missing")


def lint_playlist(title: str, description: str, privacy: str) -> list[str]:
    errors = []
    if not title.strip():
        errors.append("playlist title is empty")
    if len(title) > TITLE_MAX:
        errors.append(f"playlist title is {len(title)} characters; YouTube allows {TITLE_MAX}")
    if len(description) > DESCRIPTION_MAX:
        errors.append(f"playlist description is {len(description)} characters; YouTube allows {DESCRIPTION_MAX}")
    for name, text in (("title", title), ("description", description)):
        if "<" in text or ">" in text:
            errors.append(f"playlist {name} contains < or >, which YouTube rejects")
    if privacy not in PRIVACY:
        errors.append(f"playlist privacy must be one of {', '.join(PRIVACY)}, not {privacy!r}")
    return errors


def insert_position(order: list[str], episode_video: str, items: list[PlaylistItem]) -> int:
    """Where `episode_video` goes in `items` (playlist order) so the series' episodes stay in `order`.

    Right before the first later episode already in the playlist; with none, right after the last
    earlier episode; with neither, at the top.
    """
    i = order.index(episode_video)
    earlier, later = set(order[:i]), set(order[i + 1:])
    for pos, item in enumerate(items):
        if item.video_id in later:
            return pos
    last = max((pos for pos, item in enumerate(items) if item.video_id in earlier), default=-1)
    return last + 1


def episode_videos(states: list[EpisodeState]) -> list[tuple[str, str]]:
    """(episode, video_id) of the live episodes, in series order: what the series playlist holds."""
    return [(s.key, s.video_id) for s in states if s.status in LIVE and s.video_id]


def live_shorts(states: list[EpisodeState]) -> list[tuple[str, int, str]]:
    """(key, number, video_id) of every live Short: a sidecar and a video id (a `missing` one too: its file is gone,
    the video is live), in episode order, then Walker's number. Keys are `<episode>#short<number>`."""
    out = []
    for s in states:
        for x in sorted(s.shorts, key=lambda x: x.number):
            if x.sidecar and x.video_id:
                out.append((f"{s.key}#short{x.number}", x.number, x.video_id))
    return out


def pending(videos: list[tuple[str, str]], added: list[str]) -> list[tuple[str, str]]:
    """The videos not yet added, in order."""
    done = set(added)
    return [(k, v) for k, v in videos if v not in done]


def plan_adds(videos: list[tuple[str, str]], done: set[str], items: list[PlaylistItem]) -> list[tuple[str, str, int]]:
    """(key, video_id, position) for `videos` (in playlist order) not yet in the playlist, in order.

    Each position counts the adds planned before it. `done` holds what this playlist's record says MetaTube already
    added: those are not added again even if they are gone from the playlist (the owner removed them in Studio).
    """
    order = [v for _, v in videos]
    done = {item.video_id for item in items} | set(done)
    current = list(items)
    plan = []
    for key, video_id in videos:
        if video_id in done:
            continue
        pos = insert_position(order, video_id, current)
        current.insert(pos, PlaylistItem(video_id, "", pos))
        done.add(video_id)
        plan.append((key, video_id, pos))
    return plan


SHORTS_SUFFIX = " · Shorts"


def shorts_text(series: PlaylistRecord) -> tuple[str, str, str]:
    """The Shorts playlist's title, description and privacy, derived from the series playlist."""
    base = series.title.strip()
    room = TITLE_MAX - len(SHORTS_SUFFIX)
    if len(base) > room:
        cut = base[: room - 1].rsplit(" ", 1)[0].rstrip() or base[: room - 1]
        base = cut + "…"
    title = base + SHORTS_SUFFIX
    name = series.title.strip()
    description = f'Short clips from {name}. The full episodes are in the playlist "{name}".'
    if series.description.strip():
        description += "\n\n" + series.description.strip()
    return title, description[:DESCRIPTION_MAX], series.privacy


def same_title(a: str, b: str) -> bool:
    return a.strip().casefold() == b.strip().casefold()


def flag_items(items: list[PlaylistItem], known_ids: set[str], series_title: str | None) -> list[PlaylistItem]:
    """Items to show the owner: not one of the series' video ids, or not carrying the series title (no title test
    when `series_title` is None: a Short's title need not carry it)."""
    if series_title is None:
        return [i for i in items if i.video_id not in known_ids]
    wanted = series_title.casefold()
    return [i for i in items if i.video_id not in known_ids or wanted not in i.title.casefold()]

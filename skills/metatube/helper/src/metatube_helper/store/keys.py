"""A video's key in the store, read from where Walker keeps it under its home.

`<home>/<subject>/[series/<series>/<episode>/]video/[<lang>/]<run_id>/[shorts/]<name>.(yaml|mp4)`; a flat run (from
before Walker had languages) is English. A single walker is `series = episode = ''`."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path

from metatube_helper.walker import LANG, RUN_ID, walker_home

_SHORT = re.compile(r"-short(?:-(?P<n>\d+))?$")
_SUFFIXES = (".yaml", ".mp4")


@dataclass(frozen=True)
class YtKey:
    subject: str
    series: str
    episode: str
    lang: str
    run_id: str
    short_number: int | None


def _relative(path: Path, home: Path | None) -> tuple[str, ...] | None:
    """`path`'s parts under the home, both resolved first (`..`, and the case of a Windows path); None outside it."""
    home = Path(home or walker_home()).resolve()
    path = Path(path).resolve()
    h, p = os.path.normcase(str(home)), os.path.normcase(str(path))
    if not p.startswith(h.rstrip(os.sep) + os.sep):
        return None
    return path.parts[len(home.parts):]


def _owner(parts: tuple[str, ...]) -> tuple[str, str, str, tuple[str, ...]] | None:
    """(subject, series, episode, the parts after `video/`)."""
    if len(parts) < 2:
        return None
    subject, rest = parts[0], parts[1:]
    if rest[0] == "series":
        if len(rest) < 4 or rest[3] != "video":
            return None
        return subject, rest[1], rest[2], rest[4:]
    if rest[0] == "video":
        return subject, "", "", rest[1:]
    return None


def _run(rest: tuple[str, ...], tail: int) -> tuple[str, str, tuple[str, ...]] | None:
    """(lang, run_id, the parts after the run folder), when `rest` is `[<lang>/]<run>/` plus `tail` or more parts."""
    if len(rest) >= tail + 2 and LANG.match(rest[0]) and RUN_ID.match(rest[1]):
        return rest[0], rest[1], rest[2:]
    if len(rest) >= tail + 1 and RUN_ID.match(rest[0]):
        return "en", rest[0], rest[1:]
    return None


def key_from_path(path: Path, home: Path | None = None) -> YtKey | None:
    """The key of a sidecar or video under Walker's home; None for anything else."""
    owner = _owner(_relative(path, home) or ())
    if owner is None:
        return None
    subject, series, episode, rest = owner
    run = _run(rest, 1)
    if run is None:
        return None
    lang, run_id, after = run
    if len(after) == 1:
        name, number = after[0], None
    elif len(after) == 2 and after[0] == "shorts":
        name = after[1]
        m = _SHORT.search(Path(name).stem)
        if m is None:
            return None
        number = int(m.group("n")) if m.group("n") else 1
    else:
        return None
    if Path(name).suffix.lower() not in _SUFFIXES:
        return None
    return YtKey(subject, series, episode, lang, run_id, number)


def key_from_run_folder(path: Path, home: Path | None = None) -> YtKey | None:
    """The key of a run folder (`.../video/[<lang>/]<run_id>`), Short None; None for anything else."""
    owner = _owner(_relative(path, home) or ())
    if owner is None:
        return None
    subject, series, episode, rest = owner
    run = _run(rest, 0)
    if run is None or run[2]:
        return None
    return YtKey(subject, series, episode, run[0], run[1], None)

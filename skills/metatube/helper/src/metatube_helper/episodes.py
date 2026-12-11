"""Decide, per episode of a Walker source, which rendered run is used and whether it is live on YouTube."""

from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

from metatube_helper.discover import VideoEntry, discover, is_thin
from metatube_helper.manifest import SINGLE_KEY, EpisodeRecord, Manifest
from metatube_helper.walker import (
    RunVideo,
    ShortVideo,
    WalkerSource,
    choose_run,
    expected_stem,
    find_runs,
    find_shorts,
    odd_run_ids,
    run_video,
    video_root,
)

Status = Literal["ready", "live", "not_rendered", "explainer_only", "live_run_missing", "disagreement"]


@dataclass
class EpisodeState:
    key: str
    position: int
    status: Status
    run: RunVideo | None
    newer_run: str | None
    video_id: str | None
    notes: list[Path]
    transcript: Path | None
    thin_sources: list[Path]
    message: str = ""
    warnings: list[str] = field(default_factory=list)
    shorts: list[ShortVideo] = field(default_factory=list)  # its YouTube Shorts, in Walker's order; each has
    # its own sidecar and video id, and none goes in the playlist

    @property
    def has_source(self) -> bool:
        usable = [p for p in self.notes + ([self.transcript] if self.transcript else []) if p not in self.thin_sources]
        return bool(usable)


def _note_files(src: WalkerSource, key: str, lang: str = "en") -> list[Path]:
    base = src.folder / key if src.kind == "series" else src.folder
    # Walker keeps a language's words in `<lang>/<episode>/` (`<lang>/` for a single video); English may stay put
    words = src.folder / lang / key if src.kind == "series" else src.folder / lang
    play = words / "screenplay.md"
    if lang == "en" and not play.is_file():
        play = base / "screenplay.md"
    names = [base / "story.md", play]
    if src.kind == "series":
        names.append(src.folder / "story.md")
    if lang != "en":
        names.append(src.folder / lang / "titles.yaml")
    return [p for p in names if p.is_file()]


def _decide(
    cands: list[RunVideo], explainers: list[Path], rec: EpisodeRecord
) -> tuple[Status, RunVideo | None, str | None, str | None, str]:
    """Returns (status, run, newer_run, video_id, message)."""
    live = [c for c in cands if c.video_id]
    ids = {c.video_id for c in live}
    if len(ids) > 1:
        return "disagreement", None, None, None, f"runs carry different video ids: {', '.join(sorted(str(i) for i in ids))}"
    if live:
        run = choose_run(live)
        assert run is not None
        newest = choose_run(cands)
        newer = newest.run_id if newest and newest.run_id != run.run_id else None
        if rec.video_id and rec.video_id != run.video_id:
            return "disagreement", run, newer, run.video_id, (
                f"metatube.yaml has video id {rec.video_id} but the run's sidecar has {run.video_id}"
            )
        return "live", run, newer, run.video_id, ""
    if rec.video_id:
        return "live_run_missing", None, None, rec.video_id, (
            f"metatube.yaml has video id {rec.video_id} but no rendered run carries it"
        )
    run = None
    if rec.pin_run:
        run = next((c for c in cands if c.run_id == rec.pin_run), None)
    run = run or choose_run(cands)
    if run:
        return "ready", run, None, None, ""
    if explainers:
        return "explainer_only", None, None, None, (
            "only explainer.mp4 was rendered; re-render the episode or give the video id"
        )
    return "not_rendered", None, None, None, ""


def resolve(src: WalkerSource, m: Manifest, lang: str = "en", provider=None) -> list[EpisodeState]:
    """Every episode's state in one language (`m` is that language's record).

    `provider(episode, lang) -> (candidates, shorts, warnings)` replaces the scan of Walker's folders (store mode);
    when it also has `transcript(run) -> (path, warnings)`, that gives the picked run's transcript when it has no
    local `.srt`."""
    keys = list(src.episodes) if src.kind == "series" else [SINGLE_KEY]
    states: list[EpisodeState] = []
    for position, key in enumerate(keys, start=1):
        rec = m.episodes.get(key) or EpisodeRecord()
        episode = key if src.kind == "series" else None
        root, stem = video_root(src, episode), expected_stem(src, episode)
        provided: list[str] = []
        if provider is None:
            cands, explainers = find_runs(root, stem, lang)
        else:
            cands, provided_shorts, provided = provider(episode, lang)
            explainers = []
        pinned = next((f for f in explainers if rec.pin_run and f.name == rec.pin_run), None)
        if pinned:
            cands = cands + [run_video(pinned, "explainer")]
        status, run, newer, video_id, message = _decide(cands, explainers, rec)
        notes = _note_files(src, key, lang)
        if run and run.srt is None and provider is not None and hasattr(provider, "transcript"):
            run.srt, more = provider.transcript(run)
            provided = provided + more
        transcript = run.srt if run else None
        thin = [p for p in notes + ([transcript] if transcript else []) if is_thin(p)]
        warnings = []
        odd = odd_run_ids(cands)
        if odd:
            warnings.append(
                f"run ids not in Walker's YYYYMMDD-HHMMSS form: {', '.join(odd)}; chose by file time (best effort)"
            )
        if provider is None:
            shorts, short_warnings = find_shorts(root, stem, lang)
        else:
            shorts, short_warnings = provided_shorts, provided
        states.append(
            EpisodeState(key, position, status, run, newer, video_id, notes, transcript, thin, message,
                         warnings + short_warnings, shorts)
        )
    return states


def walker_entries(states: list[EpisodeState]) -> list[VideoEntry]:
    entries = []
    for s in states:
        for rv in ([s.run] if s.run else []) + [x for x in s.shorts if not x.missing]:
            if rv.store is not None and not rv.store.present:
                continue  # a pruned run: nothing here to match by file name
            entries.extend(e for e in discover(rv.folder).videos if e.path == rv.video)
    return entries

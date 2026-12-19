"""A Walker source in store mode: its runs from the store and this machine, its manifest and sidecars from the
publications, pins and playlists of one channel (their SQL is in `publications`).

Runs: the store's synced runs of the owner, plus local run folders the store lacks (not yet synced); one run stored
and here is listed once (the store gives its keys, the disk whether it is present). Video ids come from the rows of
the channel, never from sidecar files."""

from __future__ import annotations

from datetime import date, datetime
from pathlib import Path

from ruamel.yaml import YAML, YAMLError

from metatube_helper.config import load_config
from metatube_helper.manifest import MANIFEST_NAME, SINGLE_KEY, EpisodeRecord, Manifest, PlaylistRecord
from metatube_helper.sidecars import LiveSidecarError, load_sidecar, replace_video_id, set_video_id, write_sidecar
from metatube_helper.schema import Sidecar
from metatube_helper.store import publications, walker_read
from metatube_helper.store.rows import plain_error
from metatube_helper.store.settings import StoreError
from metatube_helper.walker import (
    RUN_ID,
    RunStoreInfo,
    RunVideo,
    ShortVideo,
    WalkerSource,
    _run_shorts,
    expected_stem,
    pick_shorts,
    run_folders,
    run_stem,
    run_video,
    short_name,
    video_root,
)

UNSYNCED = "run {} is only on this machine; walker sync sends it"


def owner_of(src: WalkerSource, episode: str | None) -> tuple[str, str, str]:
    """(subject, series, episode) as the store names them: a single walker is series = episode = ''."""
    if src.kind == "series":
        return str(src.repo_name), str(src.series_name), str(episode)
    return str(src.repo_name), "", ""


def episode_key(src: WalkerSource, episode: str) -> str:
    """The manifest's key for a store episode: the folder, or SINGLE_KEY for a single walker's ''."""
    return SINGLE_KEY if src.kind == "single" or episode == "" else episode


def video_rows(ctx, subject: str, series: str, episode: str, lang: str) -> dict[tuple[str, int | None], str | None]:
    """(run_id, short_number) -> video_id of the channel's publications of one owner and language."""
    with ctx.store.snapshot() as cur:
        dest = publications.find_destination(cur, ctx.channel)
        return {} if dest is None else publications.ids_of(cur, dest, subject, series, episode, lang)


def _local_started(run_id: str, mtime: float) -> datetime:
    """A local run's start as Walker's sync reads it: the run id in this machine's zone."""
    if RUN_ID.match(run_id):
        return datetime.strptime(run_id, "%Y%m%d-%H%M%S").astimezone()
    return datetime.fromtimestamp(mtime).astimezone()


class StoreProvider:
    """`episodes.resolve`'s provider in store mode; also fetches a pruned run's transcript into the cache."""

    def __init__(self, ctx, src: WalkerSource):
        self.ctx, self.src = ctx, src
        self._srt: dict[Path, walker_read.StoredFile] = {}

    def __call__(self, episode: str | None, lang: str):
        return self.candidates(episode, lang)

    def candidates(self, episode: str | None, lang: str) -> tuple[list[RunVideo], list[ShortVideo], list[str]]:
        subject, series, ep = owner_of(self.src, episode)
        root, stem = video_root(self.src, episode), expected_stem(self.src, episode)
        rows = video_rows(self.ctx, subject, series, ep, lang)
        local = {p.name: p for p in run_folders(root, lang)}
        cands: list[RunVideo] = []
        by_run: list[list[ShortVideo]] = []
        warnings: list[str] = []
        stored_ids: set[str] = set()
        for wr in walker_read.runs(self.ctx.store, subject, series, ep, lang):
            rid = wr.key.run_id
            stored_ids.add(rid)
            folder = local.get(rid) or root / lang / rid
            vf = wr.file("video")
            name = Path(vf.rel_path).stem if vf else run_stem(folder, stem, lang)
            video, srt, sidecar = (folder / f"{name}{x}" for x in (".mp4", ".srt", ".yaml"))
            srt_file = wr.file_at(f"video/{name}.srt") or wr.file("srt")
            info = RunStoreInfo(wr.started_at, True, video.is_file(), (rid, None) in rows, sidecar,
                                vf.blob_key if vf else None, srt_file.blob_key if srt_file else None)
            if srt_file:
                self._srt[video] = srt_file
            cands.append(RunVideo(rid, folder, video, srt if srt.is_file() else None,
                                  sidecar if sidecar.is_file() else None, rows.get((rid, None)),
                                  video.stat().st_mtime if video.is_file() else 0.0, store=info))
            if shorts := self._stored_shorts(wr, folder, name, rows):
                by_run.append(shorts)
        for rid, folder in local.items():
            if rid in stored_ids:
                continue
            name = run_stem(folder, stem, lang)
            if not (folder / f"{name}.mp4").is_file():
                continue
            rv = run_video(folder, name)
            started = _local_started(rid, rv.mtime)
            rv.video_id = rows.get((rid, None))
            rv.store = RunStoreInfo(started, False, True, (rid, None) in rows, folder / f"{name}.yaml", None, None)
            cands.append(rv)
            warnings.append(UNSYNCED.format(rid))
            if shorts := self._local_shorts(folder, name, rid, started, rows):
                by_run.append(shorts)
        picked, short_warnings = pick_shorts(by_run)
        return cands, picked, warnings + short_warnings

    def _short(self, rid, folder: Path, mp4: Path, number: int, meta, started, synced: bool, rows,
               video_key=None, srt_key=None, missing=False) -> ShortVideo:
        srt, sidecar = mp4.with_suffix(".srt"), mp4.with_suffix(".yaml")
        info = RunStoreInfo(started, synced, mp4.is_file(), (rid, number) in rows, sidecar, video_key, srt_key)
        title, hook, why = meta
        return ShortVideo(rid, folder / "shorts", mp4, srt if srt.is_file() else None,
                          sidecar if sidecar.is_file() else None, rows.get((rid, number)),
                          mp4.stat().st_mtime if mp4.is_file() else 0.0, number, title, hook, why,
                          missing=missing, store=info)

    def _missing_from_rows(self, rid, folder, name, have: set[int], started, synced, rows) -> list[ShortVideo]:
        """Shorts on YouTube (a row with a video id) whose file is neither stored nor here."""
        out = []
        for (r, n), vid in rows.items():
            if r == rid and n is not None and vid and n not in have:
                mp4 = folder / "shorts" / f"{short_name(name, n)}.mp4"
                out.append(self._short(rid, folder, mp4, n, (None, None, None), started, synced, rows, missing=True))
        return out

    def _stored_shorts(self, wr, folder: Path, name: str, rows) -> list[ShortVideo]:
        rid, out, have = wr.key.run_id, [], set()
        for s in wr.shorts:
            mp4 = folder / "shorts" / (Path(s.rel_path).name if s.rel_path else f"{short_name(name, s.number)}.mp4")
            stored = wr.file_at(s.rel_path) if s.rel_path else None
            if stored is None and not mp4.is_file():
                if rows.get((rid, s.number)):
                    out.append(self._short(rid, folder, mp4, s.number, (s.title or None, s.hook or None,
                                                                        s.why or None),
                                           wr.started_at, True, rows, missing=True))
                    have.add(s.number)
                continue
            srt = wr.file_at(f"video/shorts/{mp4.stem}.srt")
            out.append(self._short(rid, folder, mp4, s.number, (s.title or None, s.hook or None, s.why or None),
                                   wr.started_at, True, rows, stored.blob_key if stored else None,
                                   srt.blob_key if srt else None))
            have.add(s.number)
        out += self._missing_from_rows(rid, folder, name, have, wr.started_at, True, rows)
        return sorted(out, key=lambda x: x.number)

    def _local_shorts(self, folder: Path, name: str, rid: str, started, rows) -> list[ShortVideo]:
        out, have = [], set()
        for x in _run_shorts(folder, name):
            if x.missing:  # the file's own record does not count in store mode: the rows do
                continue
            out.append(self._short(rid, folder, x.video, x.number, (x.title, x.hook, x.why), started, False, rows))
            have.add(x.number)
        out += self._missing_from_rows(rid, folder, name, have, started, False, rows)
        return sorted(out, key=lambda x: x.number)

    def transcript(self, run: RunVideo) -> tuple[Path | None, list[str]]:
        """A pruned run's `.srt` from the cache (fetched and checked when absent)."""
        f = self._srt.get(run.video)
        if f is None:
            return None, []
        from metatube_helper.store.blobs import cached

        try:
            return cached(self.ctx.blobs, f, ".srt"), []
        except (StoreError, OSError) as e:
            why = str(e) if isinstance(e, StoreError) else f"{type(e).__name__}: {e}"
            return None, [f"the transcript of run {run.run_id} could not be fetched: {why}"]


def candidates(ctx, src: WalkerSource, episode: str | None, lang: str):
    return StoreProvider(ctx, src).candidates(episode, lang)


def load_manifest_store(ctx, src: WalkerSource, lang: str, channel: str) -> Manifest:
    """The manifest of one language on one channel, from its pins, its episode cuts that hold a video id and its
    playlists; `metatube.yaml` is not read."""
    subject = str(src.repo_name)
    series = str(src.series_name) if src.kind == "series" else ""
    m = Manifest(repo=subject, lang=lang)
    with ctx.store.snapshot() as cur:
        dest = publications.find_destination(cur, channel)
        if dest is None:
            return m
        for episode, pin_run, blank in publications.pins(cur, dest, subject, series, lang):
            m.episodes[episode_key(src, episode)] = EpisodeRecord(pin_run=pin_run, blank_caption=blank)
        for episode, run_id, video_id in publications.episode_posts(cur, dest, subject, series, lang):
            rec = m.episodes.setdefault(episode_key(src, episode), EpisodeRecord())
            if rec.video_id is None:
                rec.run_id, rec.video_id = run_id, video_id
        for kind, pid, title, description, privacy, added in publications.collections(cur, dest, subject, series,
                                                                                      lang):
            record = PlaylistRecord(title, description, privacy, id=pid, added=list(added or []))
            if kind == "episodes":
                m.playlist = record
            elif kind == "shorts":
                m.shorts_playlist = record
    return m


def Jsonb(value):  # noqa: N802 - psycopg's adapter, imported only when a write is made
    from psycopg.types.json import Jsonb as _Jsonb

    return _Jsonb(value)


# -- sidecars and video ids in publications (store mode) --------------------------------------------------------

_FILE_ORDER = list(Sidecar.model_fields)


def file_order(sidecar: dict) -> dict:
    """A sidecar from the store in the order of a file MetaTube writes: the schema's keys in its order, then any
    other key. (A row keeps no order: its columns and `platform_meta` come back in another.)"""
    rank = {k: i for i, k in enumerate(_FILE_ORDER)}
    return {k: sidecar[k] for k in sorted(sidecar, key=lambda k: (rank.get(k, len(rank)), str(k)))}


def sidecar_json(data) -> dict:
    """A sidecar (ruamel's CommentedMap) as plain JSON types, key order kept; a date or time as ISO text."""
    def plain(v):
        if isinstance(v, dict):
            return {str(k): plain(x) for k, x in v.items()}
        if isinstance(v, (list, tuple)):
            return [plain(x) for x in v]
        if isinstance(v, (datetime, date)):
            return v.isoformat()
        if isinstance(v, bool) or v is None:
            return v
        if isinstance(v, int):
            return int(v)
        if isinstance(v, float):
            return float(v)
        return str(v)

    return plain(data)


def mirror_channel(source: Path | None) -> str | None:
    """The one channel the sidecar file beside a video mirrors: the `channel:` of the source's exported
    `metatube.yaml` (when given and it has one), else MetaTube's configured `channel_id`."""
    if source is not None:
        path = Path(source) / MANIFEST_NAME
        if path.is_file():
            try:
                raw = YAML(typ="safe").load(path.read_text(encoding="utf-8")) or {}
            except (OSError, YAMLError):
                raw = {}
            if isinstance(raw, dict) and raw.get("channel"):
                return str(raw["channel"])
    return load_config().channel_id


def get_sidecar(ctx, key, channel: str) -> tuple[dict, str | None] | None:
    """(sidecar, video_id) of the channel's row for `key`; None when there is none."""
    with ctx.store.snapshot() as cur:
        dest = publications.find_destination(cur, channel)
        return None if dest is None else publications.get(cur, dest, key)


def file_video_id(file: Path | None) -> str | None:
    if file is None or not file.is_file():
        return None
    vid = load_sidecar(file).get("video_id")
    return str(vid) if vid else None


def put_sidecar(ctx, key, channel: str, data, file: Path | None) -> None:
    """Write the channel's row for `key` and, after it commits, the sidecar file (`file`: only the mirror channel's,
    only when the run folder is here), as `data` is: its keys in its order. A `video_id` that differs from the row's,
    or a file that holds another id than the row, refuses before anything is written. A row whose metadata is already
    `data`'s is left as it is."""
    import psycopg

    from metatube_helper.platforms import youtube

    body = sidecar_json(data)
    new_id = body.get("video_id")
    try:
        with ctx.store.transaction() as cur:
            dest = publications.destination_id(cur, channel, profile=ctx.profile)
            found = publications.get(cur, dest, key, lock=True)
            row_id = found[1] if found else None
            if row_id and new_id != row_id:
                raise LiveSidecarError(f"video_id {row_id} is live and cannot be changed or removed")
            final = row_id or new_id
            fid = file_video_id(file)
            if fid and fid != final:
                raise LiveSidecarError(f"{file.name} holds video_id {fid}, the store's row "
                                       f"{'has ' + final if final else 'has none'}; nothing was written")
            if found is None or final != row_id or not youtube.same_metadata(found[0], body):
                publications.write_metadata(cur, dest, key, body, final)
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None
    if file is not None:
        write_sidecar(file, data)


def set_row_video_id(ctx, key, channel: str, video_id: str, replace_old: str | None = None,
                     file: Path | None = None, sidecar: dict | None = None, *, walker: bool = False,
                     walker_words: dict | None = None) -> bool:
    """Record the video id in the channel's row (which must exist). With `replace_old` (the caller checked the
    channel, and YouTube said the old video is gone), the old row is marked removed and a new row of the same key
    holds the new id, without `uploaded_at`. The file (the mirror channel's, when the run folder is here) is updated
    after the rows commit; a missing one is written in the schema's key order.

    `walker`: MetaTube's Walker path, whose transaction names the Walker writer (the trigger refuses a post id on a row
    of Walker's words otherwise). `walker_words` (a hand upload's sidecar of Walker's words; implies `walker`): in the
    same transaction, before the id, a row with no post id (or none at all) is written from them and marked
    `words = 'walker'`, so a refused id leaves the draft as it was; the file, when there is one, is then rewritten
    whole from the row. Returns whether Walker's words were written (False when the row was live already)."""
    import psycopg

    from metatube_helper.platforms import youtube

    wrote = False
    try:
        with ctx.store.transaction() as cur:
            if walker or walker_words is not None:
                cur.execute(publications.WALKER_WRITER)
            dest = publications.find_destination(cur, channel)
            if dest is None and walker_words is not None:
                dest = publications.destination_id(cur, channel, profile=ctx.profile)
            found = None if dest is None else publications.get(cur, dest, key, lock=True)
            if walker_words is not None and (found is None or not found[1]):
                words_body = sidecar_json(walker_words)
                if found is None or not youtube.same_metadata(found[0], words_body):
                    publications.write_metadata(cur, dest, key, words_body, None)
                publications.set_words(cur, dest, key, "walker")
                found, wrote = publications.get(cur, dest, key, lock=True), True
            if found is None:
                raise StoreError(f"no sidecar for this video on channel {channel}; "
                                 f"write-sidecar --channel {channel} first")
            body, row_id = dict(sidecar if sidecar is not None else found[0]), found[1]
            if replace_old:
                if row_id != replace_old:
                    raise LiveSidecarError(f"the store's row has video_id {row_id}, not {replace_old}")
                body.pop("uploaded_at", None)
            elif row_id and row_id != video_id:
                raise LiveSidecarError(f"already has video_id {row_id}")
            body["video_id"] = video_id
            fid = file_video_id(file)
            if fid and fid not in (row_id, video_id):
                raise LiveSidecarError(f"{file.name} holds video_id {fid}, the store's row "
                                       f"{'has ' + row_id if row_id else 'has none'}; nothing was written")
            if replace_old:
                publications.replace(cur, dest, key, replace_old, video_id, body)
            elif row_id != video_id or sidecar is not None:  # the same id again: the file is repaired
                publications.write_metadata(cur, dest, key, body, video_id)
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None
    if file is None:
        return wrote
    if not file.is_file() or wrote:
        write_sidecar(file, file_order(body))
    elif replace_old and file_video_id(file) == replace_old:
        replace_video_id(file, video_id, expected_old=replace_old)
    else:
        set_video_id(file, video_id)
    return wrote


def save_manifest_store(ctx, src: WalkerSource, m: Manifest, channel: str) -> None:
    """Write a language's pins and playlists for one channel. Never a video id: those change only through
    `put_sidecar` and `set_row_video_id`. The channel must be registered."""
    import psycopg

    subject = str(src.repo_name)
    series = str(src.series_name) if src.kind == "series" else ""
    try:
        with ctx.store.transaction() as cur:
            dest = publications.destination_id(cur, channel, profile=ctx.profile)
            for key, rec in m.episodes.items():
                episode = "" if src.kind == "single" else key
                publications.save_pin(cur, dest, subject, series, episode, m.lang, rec.pin_run,
                                      bool(rec.blank_caption))
            if src.kind == "series":
                for kind, record in (("episodes", m.playlist), ("shorts", m.shorts_playlist)):
                    if record is not None:
                        publications.save_collection(cur, dest, subject, series, m.lang, kind, record.id,
                                                     record.title, record.description, record.privacy,
                                                     list(record.added))
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None


def record_applied(ctx, key, channel: str, sent: dict) -> None:
    """Record an update YouTube took (`sent`: what it was sent) as the channel's row's `applied` revision."""
    import psycopg

    try:
        with ctx.store.transaction() as cur:
            publications.record_applied(cur, publications.destination_id(cur, channel, profile=ctx.profile), key,
                                        sent)
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None


def channels_with_row(ctx, key) -> list[str]:
    """The channels that have a row for `key`."""
    with ctx.store.snapshot() as cur:
        return publications.channels_with_row(cur, key)


def run_video_file(ctx, key, folder: Path) -> tuple[str, walker_read.StoredFile | None]:
    """(stem, stored video file) of a run: the store's cut when the run is stored, else the `.mp4` here."""
    stored = next((r for r in walker_read.runs(ctx.store, key.subject, key.series, key.episode, key.lang)
                   if r.key.run_id == key.run_id), None)
    vf = stored.file("video") if stored else None
    if vf is not None:
        return Path(vf.rel_path).stem, vf
    here = sorted(p for p in Path(folder).glob("*.mp4") if p.name != "explainer.mp4") if Path(folder).is_dir() else []
    if here:
        return here[0].stem, None
    raise StoreError(f"run {key.run_id} has no video here or in the store")


class CutMismatch(StoreError):
    """The cut to upload is not the file Walker recorded (its sha256 differs, or it is neither here nor stored)."""


def stored_file_at(ctx, key, rel: str) -> walker_read.StoredFile | None:
    """The stored file of `key`'s synced run at `rel` (a `rel_path` such as `video/presenter/x.mp4`); None when the
    run or the file is not in the store."""
    run = next((r for r in walker_read.runs(ctx.store, key.subject, key.series, key.episode, key.lang)
                if r.key.run_id == key.run_id), None)
    return run.file_at(rel) if run else None


def _sha256_of(path: Path) -> str:
    import hashlib

    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def stage_upload(ctx, key, video: Path, stored, sidecar: dict, into: Path, *,
                 thumbs_from: Path | None = None, sha256: str | None = None) -> Path:
    """Put a run's video and its sidecar (from the row) in `into` for an upload that must not touch the run folder:
    the video copied when it is here, else downloaded from the store (never through the cache); the thumbnails of
    `thumbs_from` (default: the video itself), when they are here, copied beside it under its name. With `sha256` (the
    cut Walker recorded) a stored file must have been recorded with it before anything is downloaded, and a copy is
    hashed after copying; a mismatch leaves no copy and raises `CutMismatch`. Returns the staged video."""
    import shutil

    from metatube_helper.store.blobs import download

    into = Path(into)
    dest = into / video.name
    if video.is_file():
        shutil.copy2(video, dest)
        if sha256 is not None and _sha256_of(dest) != sha256:
            dest.unlink(missing_ok=True)
            raise CutMismatch(f"{video} is not the cut Walker recorded (sha256 differs)")
    elif stored is not None:
        if sha256 is not None and stored.sha256 != sha256:
            raise CutMismatch(f"the store's {stored.rel_path} is not the cut Walker recorded (sha256 differs)")
        download(ctx.blobs, stored, dest)
    elif sha256 is not None:
        raise CutMismatch(f"the cut of run {key.run_id} is neither here nor in the store")
    else:
        raise StoreError(f"the video of run {key.run_id} is neither here nor in the store")
    source = Path(thumbs_from) if thumbs_from is not None else video
    for ext in (".jpg", ".png"):
        thumb = source.with_suffix(ext)
        if thumb.is_file():
            shutil.copy2(thumb, into / f"{dest.stem}{ext}")
    write_sidecar(dest.with_suffix(".yaml"), file_order(sidecar))
    return dest


def row_words(ctx, key, channel: str) -> str | None:
    """Whose words the channel's row for `key` publishes ('metatube' or 'walker'); None when there is no row."""
    with ctx.store.snapshot() as cur:
        dest = publications.find_destination(cur, channel)
        return None if dest is None else publications.words_of(cur, dest, key)


def put_walker_row(ctx, key, channel: str, sidecar: dict) -> str | None:
    """Write Walker's words (`sidecar`, as built for an upload) into the channel's row for `key` and mark it
    `words = 'walker'`, in one transaction that names the Walker writer. A row that already holds a post id is left
    as it is and its id returned (another process uploaded it); else None."""
    import psycopg

    from metatube_helper.platforms import youtube

    body = sidecar_json(sidecar)
    try:
        with ctx.store.transaction() as cur:
            cur.execute(publications.WALKER_WRITER)
            dest = publications.destination_id(cur, channel, profile=ctx.profile)
            found = publications.get(cur, dest, key, lock=True)
            if found is not None and found[1]:
                return found[1]
            if found is None or not youtube.same_metadata(found[0], body):
                publications.write_metadata(cur, dest, key, body, None)
            publications.set_words(cur, dest, key, "walker")
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None
    return None


def apply_walker_update(ctx, key, channel: str, video_id: str, words: dict, sent: dict) -> None:
    """After YouTube took Walker's `words` ({title, description, tags}) for `video_id`: one transaction that names the
    Walker writer and, in this order, writes them into the channel's row (its other fields kept; an `edited`
    revision), marks it `words = 'walker'` and records the `applied` revision of `sent`. A row that no longer holds
    `video_id` refuses, writing nothing."""
    import psycopg

    try:
        with ctx.store.transaction() as cur:
            cur.execute(publications.WALKER_WRITER)
            dest = publications.destination_id(cur, channel, profile=ctx.profile)
            found = publications.get(cur, dest, key, lock=True)
            if found is None or found[1] != video_id:
                raise StoreError(f"the store's row no longer holds video {video_id}; the update was not recorded")
            publications.write_metadata(cur, dest, key, {**found[0], **words}, video_id)
            publications.set_words(cur, dest, key, "walker")
            publications.record_applied(cur, dest, key, sent)
    except psycopg.Error as e:
        raise plain_error(e, ctx.profile) from None


def recover(staged_yaml: Path, original: bytes | None = None) -> Path | None:
    """Keep the sidecar ytstudio may have written to in `<cache>/recovered/` when it changed from what was staged
    (`original`) or cannot be read: a new id is never lost, even half-written."""
    import shutil

    from metatube_helper.store.blobs import cache_dir

    path = Path(staged_yaml)
    if not path.is_file():
        return None
    data = path.read_bytes()
    try:
        load_sidecar(path)
        readable = True
    except (OSError, ValueError, YAMLError):
        readable = False
    if readable and data == original and not file_video_id(path):
        return None
    dest = cache_dir() / "recovered" / path.name
    dest.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(path, dest)
    return dest

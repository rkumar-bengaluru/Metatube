"""metatube-helper: JSON subcommands the MetaTube skill calls. One JSON object per run on stdout."""

import argparse
import json
import os
import re
import sys
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

from ruamel.yaml import YAML, YAMLError

from metatube_helper import ytstudio
from metatube_helper.channel import ChannelMismatch, live_channel
from metatube_helper.config import config_path, default_mode, load_config, save_config, set_value
from metatube_helper.discover import discover, to_jsonable
from metatube_helper.episodes import EpisodeState, resolve, walker_entries
from metatube_helper.manifest import SINGLE_KEY, Manifest, PlaylistRecord, load_manifest, save_manifest, sync_ids
from metatube_helper.match import match_videos, parse_video_ref
from metatube_helper.playlists import (
    episode_videos,
    flag_items,
    lint_playlist,
    live_shorts,
    plan_adds,
    same_title,
    shorts_text,
)
from metatube_helper.schema import lint
from metatube_helper.store.rows import WalkerWordsError
from metatube_helper.store.settings import StoreError, auth_label, load_settings, sas_days_left, server_label, walker_dir
from metatube_helper.sidecars import (
    LiveSidecarError,
    load_sidecar,
    replace_video_id,
    set_video_id,
    write_sidecar,
)
from metatube_helper.walker import (
    LANG,
    RUN_ID,
    WalkerSource,
    detect,
    languages,
    load_source,
    video_root,
    youtube_language,
)
from metatube_helper.ytstudio import (
    PINNED_VERSION,
    SAFE_UPLOADS_PER_DAY,
    add_argv,
    auth_check,
    create_playlist_argv,
    estimate_quota,
    installed_version,
    list_channel_videos,
    list_playlists,
    parse_created_id,
    plan_upload,
    playlist_items,
    run_ytstudio,
    update_argv,
    update_fields,
    video_exists,
)

CLIENT_SECRETS = Path.home() / ".config" / "ytstudio-cli" / "client_secrets.json"


def _emit(payload: Any, code: int = 0) -> int:
    contexts = {id(c): c for c in _CTX.values() if c is not None}.values()
    held = [w for ctx in contexts for w in getattr(ctx, "warnings", [])]
    if held and isinstance(payload, dict):  # the store's own warnings (a promotion that failed), once per command
        payload = {**payload, "store_warnings": held}
    sys.stdout.reconfigure(encoding="utf-8")
    print(json.dumps(to_jsonable(payload), ensure_ascii=False, indent=2))
    return code


def _error(message: str, code: int = 1) -> int:
    return _emit({"error": message}, code)


_PROFILE: str | None = None  # the leaf's --profile, set by main for this process
_CHANNEL: str | None = None  # the leaf's --channel (store mode), set by main
_CTX: dict = {}  # store mode, decided once per command: resolved source folder -> StoreContext | None


def _profile() -> str:
    return _PROFILE or load_config().ytstudio_profile


def cmd_discover(a: argparse.Namespace) -> int:
    folder = Path(a.folder)
    if not folder.is_dir():
        return _error(f"not a folder: {folder}", 2)
    d = discover(folder)
    return _emit(d)


def cmd_lint(a: argparse.Namespace) -> int:
    path = Path(a.path)
    files = sorted(path.glob("*.yaml")) if path.is_dir() else [path]
    results = {}
    for f in files:
        try:
            r = lint(load_sidecar(f))
            results[str(f)] = {"errors": r.errors, "warnings": r.warnings}
        except Exception as exc:
            results[str(f)] = {"errors": [f"cannot parse: {exc}"], "warnings": []}
    ok = all(not r["errors"] for r in results.values())
    return _emit({"results": results, "ok": ok}, 0 if ok else 1)


def cmd_auth_check(a: argparse.Namespace) -> int:
    r = auth_check(_profile())
    payload = {"status": r.status, "detail": r.detail,
               "installed_version": installed_version(), "pinned_version": PINNED_VERSION}
    if r.status == "ok":
        try:
            live = live_channel(_profile())
            payload.update(channel_id=live.channel_id, channel_title=live.title)
        except RuntimeError as exc:
            payload.update(channel_id=None, channel_title=None, channel_error=str(exc))
    return _emit(payload, 0 if r.status == "ok" else 1)


def cmd_match(a: argparse.Namespace) -> int:
    try:
        walker = _walker_states(Path(a.folder), a.lang, a.repo)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    videos = walker_entries(walker[2]) if walker else discover(Path(a.folder)).videos
    try:
        channel = list_channel_videos(_profile(), limit=a.limit)
    except RuntimeError as exc:
        return _error(str(exc))
    return _emit({"matches": match_videos(videos, channel)})


def _source_holders(folder: Path, sidecar: Path, video_id: str, repo: str | None = None) -> list[str]:
    """Episodes of a Walker source, other than the one owning `sidecar`, that already hold `video_id`."""
    walker = _walker_states(folder, repo=repo)
    if walker is None:
        raise _SourceError(f"not a Walker series or single-video folder: {folder}", 2)
    src = walker[0]
    holders = []
    for lang in languages(src):  # one video id belongs to one cut: never to an episode's English and Hinglish both
        m = load_manifest(folder, lang)
        tag = "" if lang == "en" else f" [{lang}]"
        for st in resolve(src, m, lang):
            rec = m.episodes.get(st.key)
            for rv, name in [(st.run, st.key)] + [(x, f"{st.key} (Short {x.number})") for x in st.shorts]:
                if rv and rv.video.with_suffix(".yaml") == sidecar:
                    continue
                if (rv and rv.video_id == video_id) or (rv is st.run and rec and rec.video_id == video_id):
                    holders.append(name + tag)
    return holders


def _sidecar_ctx(path: Path, run_folder: bool = False):
    """(key, StoreContext) for a sidecar path (or, with `run_folder`, a run folder) in store mode: a store is
    configured and the path is a Walker run's under its home. (None, None) in file mode. Raises _SourceError when
    the store cannot be used."""
    from metatube_helper.store.keys import key_from_path, key_from_run_folder
    from metatube_helper.store.settings import configured

    key = key_from_run_folder(path) if run_folder else key_from_path(path)
    if key is None:  # not a Walker run's: file mode, whatever Walker's config says
        return None, None
    try:
        if not configured():
            return None, None
    except StoreError as exc:
        raise _SourceError(STORE_REFUSAL.format(exc), 1) from None
    if "sidecar" not in _CTX:
        from metatube_helper.store.mode import open_context

        try:
            _CTX["sidecar"] = open_context(_profile(), _CHANNEL)
        except StoreError as exc:
            raise _SourceError(STORE_REFUSAL.format(exc), 1) from None
        except RuntimeError as exc:
            raise _SourceError(str(exc), 1) from None
    return key, _CTX["sidecar"]


def _mirror_file(a: argparse.Namespace, target: Path, channel: str) -> Path | None:
    """The sidecar file to keep in step: only the mirror channel's, and only when the run folder is here."""
    from metatube_helper.store.source import mirror_channel

    mirror = mirror_channel(Path(a.source) if getattr(a, "source", None) else None)
    return target if channel == mirror and target.parent.is_dir() else None


def _mirror_warnings(a: argparse.Namespace) -> list[str]:
    """Store mode without --source: the file beside the video mirrors MetaTube's configured channel."""
    if getattr(a, "source", None):
        return []
    return [f"no --source: the sidecar file mirrors MetaTube's configured channel_id ({load_config().channel_id}), "
            "not the channel: of the source's metatube.yaml; pass --source SOURCE"]


def _export_after(ctx, source: Path | None, src: WalkerSource | None = None, repo: str | None = None, **kw) -> dict:
    """After a change in store mode: export the source's metatube.yaml when the source is known (its repo from the
    path, else `repo`). A failed export is reported, never fatal: the store holds the change (a file export did not
    write is left untouched)."""
    if source is None:
        return {"export": "skipped: pass --source"}
    from metatube_helper.store.transfer import export

    try:
        if src is None:
            src = load_source(Path(source))
            src.repo_name = src.repo_name or repo
            if src.repo_name is None:
                raise StoreError(f"repo name unknown for {source}; pass --repo <name Walker uses under ~/.walker>")
        return {"export": str(export(ctx, Path(source), src, **kw))}
    except (StoreError, OSError) as exc:
        return {"export_error": str(exc) if isinstance(exc, StoreError) else f"{type(exc).__name__}: {exc}"}


def _export_source(ctx, a: argparse.Namespace) -> dict:
    """`_export_after` for a command's --source and --repo."""
    return _export_after(ctx, _source_arg(a), repo=getattr(a, "repo", None))


def _source_arg(a: argparse.Namespace) -> Path | None:
    return Path(a.source) if getattr(a, "source", None) else None


def _set_video_id_store(a: argparse.Namespace, sidecar: Path, key, ctx) -> int:
    from metatube_helper.channel import ChannelMismatch, require_channel
    from metatube_helper.store.source import get_sidecar, set_row_video_id

    profile = _profile()
    try:
        video_id = parse_video_ref(a.ref)
        if a.replace_deleted:  # the row of the command's channel; refused unless the profile is on it
            got = get_sidecar(ctx, key, ctx.channel)
            old = got[1] if got else None
            if old and old != video_id:
                require_channel(ctx.channel, profile, ctx.titles)
                exists = video_exists(old, profile)
                if exists is not False:
                    state = "still exists" if exists else "could not be checked"
                    return _error(f"current video {old} {state}; refusing to replace it")
                set_row_video_id(ctx, key, ctx.channel, video_id, replace_old=old,
                                 file=_mirror_file(a, sidecar, ctx.channel))
                return _emit({"sidecar": a.sidecar, "video_id": video_id, "channel": ctx.channel,
                              "warnings": _mirror_warnings(a), **_export_source(ctx, a)})
        channel = live_channel(profile).channel_id  # a new id goes to the row of the channel it was uploaded to
        walker = _hand_upload_row(a, key, ctx, channel)
        if isinstance(walker, int):
            return walker
        words, pre = walker.pop("_walker_words", None), walker.pop("_prefix", "")
        try:
            wrote = set_row_video_id(ctx, key, channel, video_id, file=_mirror_file(a, sidecar, channel),
                                     walker_words=words)
        except StoreError as exc:
            if words is None:
                raise
            return _walker_refused(_WalkerRefusal(pre + str(exc), walker["walker"]))
        if words is not None and not wrote:
            walker = {}  # it went live meanwhile, its ids agreeing: the row is left as it was
    except ChannelMismatch as exc:
        return _error(str(exc))
    except (StoreError, ValueError, LiveSidecarError, RuntimeError) as exc:
        return _error(str(exc))
    warnings = _mirror_warnings(a) + walker.pop("_warnings", [])
    return _emit({"sidecar": a.sidecar, "video_id": video_id, "channel": channel, **walker, "warnings": warnings,
                  **_export_source(ctx, a)})


def _hand_upload_row(a: argparse.Namespace, key, ctx, channel: str) -> dict | int:
    """Before set-video-id records a hand upload's id (spec 9): when the key has no row or only a draft, and Walker
    has words for the item, the row is written from them (`words = 'walker'`). When Walker has the run's words but
    none for the item (a Short it reports a problem for), refused: never recorded on MetaTube's draft. Approval is not
    checked (recording an id sends nothing): a warning says what the next update would refuse. A live row is left as
    it is. Returns the
    payload's additions (`_warnings` for its warnings), or an exit code when refused."""
    from metatube_helper import walker_publish as wp
    from metatube_helper.store import source

    got = source.get_sidecar(ctx, key, channel)
    if got is not None and got[1]:
        return {}
    try:
        located, w, path = _walker_for(a, key, ctx)
    except _WalkerRefusal as exc:
        return _walker_refused(exc)
    item, pre, block = _item(key), _walker_prefix(key), _walker_block(located, w)
    words = wp.item_words(w, item) if path == "walker" else None
    if words is None and path == "walker":  # Walker owns the run's words and has none for this item: never MetaTube's
        why = wp.refusal(w, item, store_mode=True) or f"Walker has no words for {item}"
        return _walker_refused(_WalkerRefusal(pre + why, block))
    if words is None:
        if got is not None and source.row_words(ctx, key, channel) == "walker":
            why = _walker_none(located, w, path, item)
            return _walker_refused(_WalkerRefusal(pre + f"this video is published with Walker's words; Walker gave "
                                                  f"none ({why})", block))
        return {"walker": block}
    sidecar = wp.build_sidecar(words, lang=key.lang, row=got[0] if got else None, defaults=load_config().defaults)
    checked = lint(sidecar)
    if not checked.ok:
        fixes = [f"{e}: {_fix_in_walker(item)}" for e in checked.errors]
        return _walker_refused(_WalkerRefusal(pre + (f"MetaTube's lint: {fixes[0]}" if len(fixes) == 1 else
                                                     "failed MetaTube's lint:\n" + "\n".join(fixes)), block))
    warnings = list(checked.warnings)
    why = wp.refusal(w, item, store_mode=True)
    if why:
        warnings.append(f"Walker's words are recorded, not sent; the next update refuses: {why}")
    # written by set_row_video_id with the id, in one transaction: a refused id leaves the draft as it was
    return {"words_from": "walker", "walker": block, "_warnings": warnings, "_walker_words": sidecar,
            "_prefix": pre}


def cmd_set_video_id(a: argparse.Namespace) -> int:
    sidecar = Path(a.sidecar)
    try:
        key, ctx = _sidecar_ctx(sidecar)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    if ctx is not None:
        return _set_video_id_store(a, sidecar, key, ctx)
    if not sidecar.is_file():
        return _error(f"no sidecar at {sidecar}; write it with write-sidecar first")
    try:
        video_id = parse_video_ref(a.ref)
        holders = [v.stem for v in discover(sidecar.parent).videos
                   if v.video_id == video_id and v.sidecar != sidecar]
        if a.source:
            holders += _source_holders(Path(a.source), sidecar, video_id, a.repo)
        if holders:
            return _error(f"video {video_id} is already assigned to {', '.join(holders)}")
        old = load_sidecar(sidecar).get("video_id")
        if a.replace_deleted and old and old != video_id:
            exists = video_exists(old, _profile())
            if exists is not False:
                state = "still exists" if exists else "could not be checked"
                return _error(f"current video {old} {state}; refusing to replace it")
            replace_video_id(sidecar, video_id, expected_old=old)
        else:
            set_video_id(sidecar, video_id)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    except (ValueError, LiveSidecarError) as exc:
        return _error(str(exc))
    return _emit({"sidecar": a.sidecar, "video_id": video_id})


def _write_sidecar_store(a: argparse.Namespace, target: Path, key, ctx) -> int:
    from metatube_helper.channel import ensure_registered
    from metatube_helper.store.source import file_video_id, get_sidecar, put_sidecar

    channel = ctx.channel
    try:
        data = load_sidecar(Path(a.draft))
        got = get_sidecar(ctx, key, channel)
        if got and got[1] and "video_id" not in data:
            data["video_id"] = got[1]  # a revision of a live video keeps its id: the row's, not the file's
        result = lint(data)
        if not result.ok:
            return _emit({"errors": result.errors, "warnings": result.warnings}, 1)
        file = _mirror_file(a, target, channel)
        # The file's id is checked here, before the channel is registered (a refused write registers nothing), and
        # again under the row's lock in put_sidecar; registering must come first, as the row's channel is a key.
        fid = file_video_id(file)
        if fid and fid != (got[1] if got and got[1] else data.get("video_id")):
            raise LiveSidecarError(f"{file.name} holds video_id {fid}, the store's row "
                                   f"{'has ' + got[1] if got and got[1] else 'has none'}; nothing was written")
        ensure_registered(ctx.store, channel, _profile())
        put_sidecar(ctx, key, channel, data, file)
    except WalkerWordsError:  # the trigger publication_walker_words
        return _error("this video publishes Walker's words; change them in Walker's publish.yaml")
    except (StoreError, ValueError, LiveSidecarError, RuntimeError) as exc:
        return _error(str(exc))
    return _emit({"sidecar": str(target), "written": True,
                  "warnings": result.warnings + _lang_warnings(target, data) + _mirror_warnings(a),
                  "channel": channel, "file_written": file is not None, **_export_source(ctx, a)})


def cmd_write_sidecar(a: argparse.Namespace) -> int:
    target = Path(a.sidecar)
    try:
        key, ctx = _sidecar_ctx(target)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    if ctx is not None:
        return _write_sidecar_store(a, target, key, ctx)
    try:
        data = load_sidecar(Path(a.draft))
        existing_id = load_sidecar(target).get("video_id") if target.exists() else None
        if existing_id and "video_id" not in data:
            data["video_id"] = existing_id  # a revision of a live video keeps its id
        result = lint(data)
        if not result.ok:
            return _emit({"errors": result.errors, "warnings": result.warnings}, 1)
        write_sidecar(target, data)
    except (ValueError, LiveSidecarError) as exc:
        return _error(str(exc))
    return _emit({"sidecar": str(target), "written": True, "warnings": result.warnings + _lang_warnings(target, data)})


def _lang_warnings(target: Path, data: dict) -> list[str]:
    """A sidecar in a Walker run of another language (`video/<lang>/<run>/`) whose languages are not that one."""
    lang = next((p.name for p in target.resolve().parents if p.parent.name == "video" and LANG.match(p.name)), None)
    if lang in (None, "en"):
        return []
    want = youtube_language(lang)
    return [f"{k} is {data.get(k)!r} but this is a {lang!r} render; set it to {want!r}"
            for k in ("default_language", "default_audio_language") if data.get(k) != want]


def _no_row(channel: str) -> str:
    return f"no sidecar for this video on channel {channel}; write-sidecar --channel {channel} first"


def _channel_row(ctx, key, profile: str, *, missing_ok: bool = False):
    """(channel, sidecar, video_id) of the row of the profile's live channel. ChannelMismatch when only other
    channels have rows for this video; when none has, StoreError, or with `missing_ok` (channel, None, None)."""
    from metatube_helper.channel import ChannelMismatch
    from metatube_helper.store.source import channels_with_row, get_sidecar

    live = live_channel(profile)
    got = get_sidecar(ctx, key, live.channel_id)
    if got is None:
        others = channels_with_row(ctx, key)
        if others:
            raise ChannelMismatch(others[0], ctx.titles.get(others[0], others[0]), live, profile)
        if missing_ok:
            return live.channel_id, None, None
        raise StoreError(_no_row(live.channel_id))
    return live.channel_id, got[0], got[1]


def _item(key) -> str | int:
    """The item of Walker's answer a key names: "video" (the episode's cut) or a Short's number."""
    return "video" if key.short_number is None else key.short_number


def _walker_none(located, w, path: str, item) -> str:
    """Why Walker gave no words for `item`: not usable, its answer took today's path, or it has none for the item."""
    from metatube_helper import walker_publish as wp

    if w is None:
        return located.note or "walker is not usable"
    if path != "walker":
        return "; ".join(w.problems) or f"words: {w.words}"
    return wp.refusal(w, item, store_mode=True) or f"Walker has no words for {item}"


def _update_store(a: argparse.Namespace, key, ctx) -> int:
    """Update a live video through the store (spec 7): a row with Walker's words takes Walker's (`_update_walker`),
    never MetaTube's; a row with MetaTube's words keeps today's path unless `--adopt-walker-words`."""
    from metatube_helper import walker_publish as wp
    from metatube_helper.channel import ChannelMismatch
    from metatube_helper.store import source

    try:
        channel, data, video_id = _channel_row(ctx, key, _profile())
    except (ChannelMismatch, StoreError, RuntimeError) as exc:
        return _error(str(exc))
    if not video_id:
        return _error("no video_id; run match first")
    try:
        words = source.row_words(ctx, key, channel)
    except StoreError as exc:
        return _error(str(exc))
    needs_walker = words == "walker" or a.adopt_walker_words
    try:
        located, w, path = _walker_for(a, key, ctx)
    except _WalkerRefusal as exc:
        if needs_walker:
            return _walker_refused(exc)
        located, w, path, consulted = None, None, "today", f"Walker not consulted: {exc}"
    else:
        consulted = None
    item = _item(key)
    has_words = path == "walker" and wp.item_words(w, item) is not None
    if needs_walker:
        if not has_words:
            why = _walker_none(located, w, path, item)
            what = ("this video is published with Walker's words; Walker gave none (" + why + ")"
                    if words == "walker" else "nothing to adopt: " + why)
            return _walker_refused(_WalkerRefusal(_walker_prefix(key) + what, _walker_block(located, w)))
        return _update_walker(a, key, ctx, channel, data, video_id, w, adopt=words != "walker", located=located)
    try:
        args = update_argv(video_id, data, execute=a.execute)
    except ValueError as exc:
        return _error(str(exc))
    r = run_ytstudio(args, _profile())
    payload = {"argv": r.argv, "returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr,
               "studio_url": f"https://studio.youtube.com/video/{video_id}/edit", "channel": channel,
               "warnings": [consulted] if consulted else []}
    if located is not None:
        payload["walker"] = _walker_block(located, w)
    if has_words:
        payload.update(walker_words_available=True,
                       hint=f"update {a.sidecar} --source {a.source} --adopt-walker-words")
    if a.execute and r.returncode == 0:  # YouTube has the change: its `applied` revision
        try:
            source.record_applied(ctx, key, channel, update_fields(data))
        except StoreError as exc:
            payload["warnings"].append(f"YouTube has the update; recording it in the store failed: {exc}")
    return _emit(payload, r.returncode)


THREE = ("title", "description", "tags")


def _update_walker(a: argparse.Namespace, key, ctx, channel: str, row: dict, video_id: str, w, *, adopt: bool,
                   located) -> int:
    """Send Walker's words for a live video (spec 7.3-7.7, 8): refused as section 5 says; nothing sent when they are
    what was last sent (unless `--resend` or adopting); else all three fields. `--execute`, YouTube took them: one
    transaction writes the row, marks it Walker's and records what was sent. ytstudio failed: nothing is written."""
    from metatube_helper import walker_publish as wp
    from metatube_helper.store import publications, source

    pre, block = _walker_prefix(key), _walker_block(located, w)

    def refuse(why: str) -> int:
        return _walker_refused(_WalkerRefusal(pre + why, block))

    item = _item(key)
    fix = _fix_in_walker(item)
    why = wp.refusal(w, item, store_mode=True)
    if why:
        return refuse(why)
    words = wp.item_words(w, item)
    checked = lint(wp.build_sidecar(words, lang=key.lang, row=row, defaults=load_config().defaults))
    if not checked.ok:
        fixes = [f"{e}: {fix}" for e in checked.errors]
        return refuse(f"MetaTube's lint: {fixes[0]}" if len(fixes) == 1 else
                      "failed MetaTube's lint:\n" + "\n".join(fixes))
    new = {k: words[k] for k in THREE}
    try:
        sent = update_fields(new)
        args = update_argv(video_id, new, execute=a.execute)
    except ValueError as exc:
        return refuse(f"{exc}: {fix}")
    missing = [k for k in THREE if k not in sent]
    if missing:  # never part of an item: YouTube must end up holding exactly Walker's words
        return refuse(f"Walker's words have no {' and no '.join(missing)}; MetaTube sends all three: {fix}")
    try:
        with ctx.store.snapshot() as cur:
            dest = publications.find_destination(cur, channel)
            last = None if dest is None else publications.last_sent(cur, dest, key)
    except StoreError as exc:
        return refuse(str(exc))
    base = {"channel": channel, "studio_url": f"https://studio.youtube.com/video/{video_id}/edit",
            "words_from": "walker", "adopt": adopt, "executed": a.execute, "walker": block,
            "warnings": checked.warnings}
    if not adopt and not a.resend and wp.unchanged(new, last):
        return _emit({**base, "unchanged": True, "video_id": video_id})
    differs = [k for k in THREE if last is None or last.get(k) != new[k]]
    r = run_ytstudio(args, _profile())
    payload = {**base, "argv": r.argv, "returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr,
               "last_sent": last if last is not None else "unknown", "new": new, "differs": differs,
               "row": {k: row.get(k) for k in THREE}}
    if a.execute and r.returncode == 0:
        try:
            source.apply_walker_update(ctx, key, channel, video_id, new, sent)
            payload["recorded"] = True
        except StoreError as exc:
            payload["recorded"] = False
            if adopt:  # YouTube holds Walker's words while the row says MetaTube's: never a quiet success
                payload["error"] = (f"YouTube now has Walker's words, but the store's row still says MetaTube's "
                                    f"({exc}); run update {a.sidecar} --source {a.source} --adopt-walker-words "
                                    "--execute again to record it")
                return _emit(payload, 1)
            payload["warnings"] = [*checked.warnings, f"YouTube has the update; recording it in the store failed: "
                                   f"{exc}"]
    return _emit(payload, r.returncode)


def _fix_in_walker(item) -> str:
    """Where a refused item's words are fixed in Walker: the video's in publish.yaml, a Short's with the Short."""
    return "fix publish.yaml in Walker" if item == "video" else f"fix Short {item}'s words in Walker"


def cmd_update(a: argparse.Namespace) -> int:
    try:
        key, ctx = _sidecar_ctx(Path(a.sidecar))
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    if ctx is not None:
        return _update_store(a, key, ctx)
    if a.adopt_walker_words:
        return _error("--adopt-walker-words needs the shared store: Walker's words are published only from it")
    data = load_sidecar(Path(a.sidecar))
    video_id = data.get("video_id")
    if not video_id:
        return _error("no video_id; run match first")
    try:
        args = update_argv(video_id, data, execute=a.execute)
    except ValueError as exc:
        return _error(str(exc))
    r = run_ytstudio(args, _profile())
    payload = {"argv": r.argv, "returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr,
               "studio_url": f"https://studio.youtube.com/video/{video_id}/edit"}
    warnings = _file_mode_warnings(a, Path(a.sidecar))
    if warnings:
        payload["warnings"] = warnings
    return _emit(payload, r.returncode)


FILE_MODE_WARNING = "Walker has words for this run; MetaTube 2.1 uses them only with the shared store"


def _file_mode_warnings(a: argparse.Namespace, path: Path, run_folder: bool = False) -> list[str]:
    """File mode (spec 9): today's path, plus a warning when a usable `walker` has words for the Walker run `path`
    names. Anything that goes wrong asking Walker only leaves the warning out: file mode is unchanged."""
    from metatube_helper import walker_publish as wp
    from metatube_helper.store.keys import key_from_path, key_from_run_folder

    if not getattr(a, "source", None):
        return []
    key = key_from_run_folder(path) if run_folder else key_from_path(path)
    if key is None:
        return []
    located = wp.locate()
    if located.cli is None:
        return []
    try:
        w = wp.ask(located.cli, source=Path(a.source), key=key, timeout=load_config().walker_timeout)
    except (wp.WalkerPublishError, wp.OlderWalker):
        return []
    return [FILE_MODE_WARNING] if w.words == "ok" else []


class _WalkerRefusal(Exception):
    """A refusal on Walker's account: exit 1 with `{"error": ..., "walker": {...}}`."""

    def __init__(self, message: str, walker: dict):
        super().__init__(message)
        self.walker = walker


def _walker_prefix(key) -> str:
    return f"Walker's words for {key.episode or key.subject} {key.lang} run {key.run_id}: "


def _walker_block(located, w=None) -> dict:
    """The payload's `walker`: whether it is usable and, once it answered, what it said."""
    block = located.payload()
    if w is not None:
        block.update(words=w.words, approved=w.approved, problems=w.problems, warnings=w.warnings)
    return block


def _walker_refused(exc: _WalkerRefusal) -> int:
    return _emit({"error": str(exc), "walker": exc.walker}, 1)


def _walker_for(a: argparse.Namespace, key, ctx):
    """(Located, Words or None, path) for a store-mode run (spec 4): Words None when `walker` is not usable (path
    "today"), else Walker's answer and the path `choose_path` chose ("walker" or "today"). Raises _WalkerRefusal: a run with Walker's `publish`
    document and no usable `walker`, no --source, Walker failed, or its answer refuses (spec 4.4)."""
    from metatube_helper import walker_publish as wp
    from metatube_helper.store import walker_read

    pre = _walker_prefix(key)
    located = wp.locate()
    w = None
    if located.cli is not None:
        if not getattr(a, "source", None):
            raise _WalkerRefusal(pre + "pass --source SOURCE (the Walker source folder): MetaTube asks Walker for "
                                 "this run's words", located.payload())
        try:
            w = wp.ask(located.cli, source=Path(a.source), key=key, timeout=load_config().walker_timeout)
        except wp.OlderWalker as exc:
            located = wp.Located(None, f"{exc}; MetaTube needs walker >= 2.7.0")
        except wp.WalkerPublishError as exc:
            raise _WalkerRefusal(pre + str(exc), located.payload()) from None
    if w is None:
        try:
            recorded = walker_read.has_publish_doc(ctx.store, key)
        except StoreError as exc:
            raise _WalkerRefusal(pre + str(exc), located.payload()) from None
        if recorded:
            raise _WalkerRefusal(pre + "this run has Walker's publishing record: install Walker >= 2.7.0 on this "
                                 "machine", located.payload())
        return located, None, "today"
    try:
        path = wp.choose_path(w, store_mode=True)
    except wp.WalkerPublishError as exc:
        raise _WalkerRefusal(pre + str(exc), _walker_block(located, w)) from None
    return located, w, path


def _upload_store(a: argparse.Namespace, folder: Path, key, ctx) -> int:
    """Upload one run's cut through the store: the row of the profile's live channel is the sidecar. In place when the
    run is here and its file mirrors that channel; else staged in a temporary folder. A new id is read back whatever
    ytstudio's exit code, and kept in the cache when the store cannot take it. A run Walker has words for takes
    Walker's cut and words (`_upload_walker`)."""
    from types import SimpleNamespace

    from metatube_helper.channel import ChannelMismatch
    from metatube_helper.platforms import youtube
    from metatube_helper.store import source

    profile = _profile()
    try:
        channel, sidecar, vid = _channel_row(ctx, key, profile, missing_ok=True)
        try:
            stem, stored = source.run_video_file(ctx, key, folder)
            no_video = None
        except StoreError as exc:
            stem, stored, no_video = None, None, exc
    except (ChannelMismatch, StoreError, RuntimeError) as exc:
        return _error(str(exc))
    if vid:
        if no_video is not None:
            return _error(str(no_video))
        return _emit({"channel": channel, "video": str(folder / f"{stem}.mp4"), "executed": a.execute,
                      "skipped_live": True, "video_id": vid, "results": []})
    try:
        located, w, path = _walker_for(a, key, ctx)
    except _WalkerRefusal as exc:
        return _walker_refused(exc)
    if path != "walker" and sidecar is not None:  # a row with Walker's words never takes today's path (spec 7.2)
        try:
            walker_row = source.row_words(ctx, key, channel) == "walker"
        except StoreError as exc:
            return _walker_refused(_WalkerRefusal(_walker_prefix(key) + str(exc), _walker_block(located, w)))
        if walker_row:
            why = _walker_none(located, w, path, "video")
            return _walker_refused(_WalkerRefusal(_walker_prefix(key) + "this video is published with Walker's "
                                                  f"words; Walker gave none ({why})", _walker_block(located, w)))
    if path == "walker":
        return _upload_walker(a, folder, key, ctx, w, channel=channel, row=sidecar, stem=stem, located=located)
    if sidecar is None:
        return _error(_no_row(channel))
    if no_video is not None:
        return _error(str(no_video))
    walker = _walker_block(located, w)
    if w is not None:
        walker["hint"] = w.problems
    video, target_yaml = folder / f"{stem}.mp4", folder / f"{stem}.yaml"
    base = {"channel": channel, "video": str(video), "executed": a.execute, "walker": walker}
    mirror = _mirror_file(a, target_yaml, channel)
    in_place = video.is_file() and mirror is not None and target_yaml.is_file()
    if in_place:  # the file mirrors the row: as 0.6.1, ytstudio writes the new id into it; never rewritten here
        try:
            here = load_sidecar(target_yaml)
        except (OSError, YAMLError) as exc:
            return _error(f"{target_yaml} cannot be read ({type(exc).__name__}); run write-sidecar")
        if here.get("video_id"):
            return _error(f"{target_yaml} holds a video_id the store's row lacks; run store import first")
        if not youtube.same_metadata(source.sidecar_json(here), sidecar):
            return _error(f"{target_yaml}: the file differs from its row; run write-sidecar or walker-sync")
    warnings = ["--max does not apply in store mode: one run folder is one upload"] if a.max is not None else []
    if a.privacy is not None or a.publish_at is not None:
        warnings.append("--privacy and --publish-at apply only to Walker's words; this upload sends the row's")
    if not a.execute and not video.is_file() and stored is not None:  # a dry run downloads nothing
        return _emit({**base, "staged": True, "upload": None, "warnings": warnings, "results": [],
                      "would_download": {"blob_key": stored.blob_key, "bytes": stored.bytes}, "sidecar": sidecar,
                      **_possible_duplicates(SimpleNamespace(pending=[video]))})
    return _upload_send(a, key, ctx, channel=channel, base=base, warnings=warnings, video=video,
                        target_yaml=target_yaml, mirror=mirror,
                        stage=None if in_place else lambda into: source.stage_upload(ctx, key, video, stored,
                                                                                     sidecar, into))


def _upload_walker(a: argparse.Namespace, folder: Path, key, ctx, w, *, channel: str, row: dict | None,
                   stem: str | None, located) -> int:
    """Upload Walker's cut with Walker's words (spec 6): refused unless `refusal` allows the video, MetaTube's lint
    passes and the cut is the file Walker recorded; always staged (the cut may sit in a subfolder, where no sidecar
    may be written). `--execute` writes the row (Walker's words, `words = 'walker'`) before the upload."""
    from types import SimpleNamespace

    from metatube_helper import walker_publish as wp
    from metatube_helper.store import source

    pre, block = _walker_prefix(key), _walker_block(located, w)

    def refuse(why: str) -> int:
        return _walker_refused(_WalkerRefusal(pre + why, block))

    why = wp.refusal(w, "video", store_mode=True)
    if why:
        return refuse(why)
    sidecar = wp.build_sidecar(wp.item_words(w, "video"), lang=key.lang, row=row, defaults=load_config().defaults,
                               privacy=a.privacy, publish_at=a.publish_at)
    checked = lint(sidecar)
    if not checked.ok:
        fixes = [f"{e}: " + ("fix --publish-at" if e.startswith("publish_at") and a.publish_at is not None
                             else "fix publish.yaml in Walker") for e in checked.errors]
        if len(fixes) == 1:
            return refuse(f"MetaTube's lint: {fixes[0]}")
        return refuse("failed MetaTube's lint:\n" + "\n".join(fixes))
    cut = w.cut
    mismatch = f"the cut {cut.rel} does not match Walker's record: walker fetch --run {w.run}, then try again"
    rel = Path(cut.rel)
    if not cut.rel.startswith("video/") or ".." in rel.parts or rel.is_absolute():
        return refuse(mismatch)
    local = folder / cut.rel.removeprefix("video/")
    try:
        stored = None if local.is_file() else source.stored_file_at(ctx, key, cut.rel)
        replaced = row is not None and source.row_words(ctx, key, channel) == "metatube"
    except StoreError as exc:
        return refuse(str(exc))
    if not local.is_file() and (stored is None or stored.sha256 != cut.sha256):
        return refuse(mismatch)
    base = {"channel": channel, "video": str(local), "executed": a.execute, "words_from": "walker",
            "cut": {"rel": cut.rel, "sha256": cut.sha256, "here": local.is_file()}, "sidecar": sidecar,
            "replaced_draft": replaced, "walker": block}
    warnings = ["--max does not apply in store mode: one run folder is one upload"] if a.max is not None else []
    warnings += checked.warnings
    plain = folder / f"{stem}.mp4" if stem else None
    if plain is None or not plain.parent.is_dir():
        warnings.append("no thumbnail: the plain cut's folder is not on this machine")
    elif not any(plain.with_suffix(x).is_file() for x in (".jpg", ".png")):
        warnings.append(f"no thumbnail: neither {plain.stem}.jpg nor {plain.stem}.png is beside the plain cut")
    if not a.execute and stored is not None:  # a dry run downloads nothing
        return _emit({**base, "staged": True, "upload": None, "warnings": warnings, "results": [],
                      "would_download": {"rel": cut.rel, "blob_key": stored.blob_key, "bytes": stored.bytes},
                      **_possible_duplicates(SimpleNamespace(pending=[local]))})

    def stage(into: Path) -> Path:
        try:
            return source.stage_upload(ctx, key, local, stored, sidecar, into, thumbs_from=plain, sha256=cut.sha256)
        except source.CutMismatch:
            raise _WalkerRefusal(pre + mismatch, block) from None

    def write_row() -> str | None:
        try:
            return source.put_walker_row(ctx, key, channel, sidecar)
        except StoreError as exc:
            raise _WalkerRefusal(pre + str(exc), block) from None

    def recorded(back: dict) -> dict:  # what was sent, with the id and time ytstudio wrote back
        return {**sidecar, **{k: back[k] for k in ("video_id", "uploaded_at") if k in back}}

    return _upload_send(a, key, ctx, channel=channel, base=base, warnings=warnings, video=local,
                        target_yaml=folder / f"{stem or local.stem}.yaml", mirror=None, stage=stage,
                        under_lock=write_row, recorded=recorded, walker=True)


def _upload_send(a: argparse.Namespace, key, ctx, *, channel: str, base: dict, warnings: list[str], video: Path,
                 target_yaml: Path, mirror: Path | None, stage, under_lock=None, recorded=None,
                 walker: bool = False) -> int:
    """The upload itself: stage (`stage(into)`, or in place when `stage` is None), then, with --execute, take the
    lock, write the row (`under_lock`, which returns a post id when the row went live meanwhile), re-read it, upload
    and record the new id (the sidecar `recorded(back)`, default what ytstudio wrote back; `walker`: as the Walker
    writer, which the trigger asks of a post id on a row of Walker's words)."""
    import tempfile
    from contextlib import ExitStack
    from types import SimpleNamespace

    from metatube_helper.store import source

    profile = _profile()
    lock = f"metatube.upload {channel} {key.subject}/{key.series}/{key.episode}/{key.lang}/{key.run_id}"
    with ExitStack() as stack:
        try:
            if stage is None:
                upload = video
            else:
                into = Path(stack.enter_context(tempfile.TemporaryDirectory(prefix="metatube-upload-")))
                upload = stage(into)
        except _WalkerRefusal as exc:
            return _walker_refused(exc)
        except (StoreError, ValueError, OSError) as exc:
            return _error(str(exc))
        payload = {**base, "staged": stage is not None, "upload": str(upload), "warnings": warnings}
        if not a.execute:
            payload.update(_possible_duplicates(SimpleNamespace(pending=[video])))
        else:  # held from this re-read until the row is written: two uploads of one row never both run
            try:
                if not ctx.store.try_lock(lock):
                    return _emit({**payload, "skipped_live": True, "busy": True, "results": []})
                stack.callback(ctx.store.unlock, lock)
                live = under_lock() if under_lock is not None else None
                if live:
                    return _emit({**payload, "skipped_live": True, "video_id": live, "results": []})
                now = source.get_sidecar(ctx, key, channel)
            except _WalkerRefusal as exc:
                return _walker_refused(exc)
            except StoreError as exc:
                return _error(str(exc))
            if now is None:
                return _error(f"the store no longer has this video's row on {channel}; run walker-status")
            if now[1]:  # another process uploaded it meanwhile
                return _emit({**payload, "skipped_live": True, "video_id": now[1], "results": []})
        staged_yaml = upload.with_suffix(".yaml")
        original = staged_yaml.read_bytes() if staged_yaml.is_file() else None
        new_id = None
        try:
            r = run_ytstudio(["videos", "upload", os.path.abspath(upload)] + (["--execute"] if a.execute else []),
                             profile)
            if a.execute and staged_yaml.is_file():
                back = source.sidecar_json(load_sidecar(staged_yaml))
                new_id = str(back["video_id"]) if back.get("video_id") else None
                if new_id:
                    if not ctx.store.holds_lock(lock):  # still written: set_row_video_id refuses another's id safely
                        warnings.append("the upload lock was lost during the upload")
                    source.set_row_video_id(ctx, key, channel, new_id, file=mirror,
                                            sidecar=recorded(back) if recorded is not None else back, walker=walker)
        except BaseException as exc:  # Ctrl-C included: a new id must never be lost
            kept = source.recover(staged_yaml, original)
            if kept is None:
                if isinstance(exc, Exception):
                    return _error(str(exc))
                raise
            try:
                got = source.file_video_id(kept)
            except (OSError, ValueError, YAMLError):
                got = None
            why = str(exc) if isinstance(exc, (StoreError, LiveSidecarError)) else type(exc).__name__
            code = 130 if isinstance(exc, KeyboardInterrupt) else 1
            if got is None:
                return _error(f"the upload may have happened ({why}); its sidecar is kept in {kept}; check Studio "
                              f"before uploading again", code)
            return _error(f"uploaded as {got}; recording it failed ({why}) and the store may hold it already; kept "
                          f"in {kept}; run set-video-id {target_yaml} {got} --source {a.source or '<source>'}", code)
    payload.update(results=[r], video_id=new_id, skipped_live=False)
    if new_id:
        payload.update(_export_source(ctx, a))
    return _emit(payload, r.returncode)


def cmd_upload(a: argparse.Namespace) -> int:
    folder = Path(a.folder)
    try:
        key, ctx = _sidecar_ctx(folder, run_folder=True)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    if ctx is not None:
        return _upload_store(a, folder, key, ctx)
    before = {v.stem for v in discover(folder).videos if v.live}
    plan = plan_upload(discover(folder), a.max)
    results = ytstudio.run_upload(plan, execute=a.execute, profile=_profile())
    after = {v.stem for v in discover(folder).videos if v.live}
    code = results[-1].returncode if results else 0
    payload = {"plan": plan, "results": results, "now_live": sorted(after - before),
               "audit_passed": load_config().audit_passed}
    if not a.execute:
        payload.update(_possible_duplicates(plan))
    warnings = _file_mode_warnings(a, folder, run_folder=True)
    if warnings:
        payload["warnings"] = warnings
    return _emit(payload, code)


def _possible_duplicates(plan: ytstudio.UploadPlan) -> dict:
    """Pending videos whose name matches a channel title were probably uploaded in Studio already."""
    try:
        channel = list_channel_videos(_profile())
    except (RuntimeError, ValueError) as exc:
        return {"possible_duplicates": [], "duplicate_check_error": str(exc)}
    dupes = []
    for path in plan.pending:
        names = {path.stem.casefold(), path.name.casefold()}
        ids = [v.id for v in channel if v.title.strip().casefold() in names]
        if ids:
            dupes.append({"stem": path.stem, "video_ids": ids})
    return {"possible_duplicates": dupes}


def _walker_quota(a: argparse.Namespace, src: WalkerSource, m: Manifest, states: list[EpisodeState]) -> int:
    wanted = ("ready",) if a.mode == "upload" else ("ready", "live")
    eligible = [s for s in states if s.status in wanted and s.run and s.run.has_sidecar]
    # Shorts are updated, never uploaded: those with a sidecar and a video id
    shorts = 0 if a.mode == "upload" else sum(1 for s in states for x in s.shorts if x.has_sidecar and x.video_id)
    added = set(m.playlist.added) if m.playlist else set()
    adds = 0 if src.kind == "single" else len([s for s in eligible if not (s.video_id and s.video_id in added)])
    creates = 0 if src.kind == "single" or (m.playlist and m.playlist.id) else 1
    # the Shorts playlist: its live Shorts are updated, never uploaded, so only an update counts it
    s_adds = 0 if a.mode == "upload" or src.kind == "single" else len(_shorts_pending(m, states))
    has_live = src.kind == "series" and a.mode != "upload" and bool(live_shorts(states))
    s_creates = 1 if has_live and not (m.shorts_playlist and m.shorts_playlist.id) else 0
    kinds = {"uploads": len(eligible)} if a.mode == "upload" else {"updates": len(eligible) + shorts}
    units = estimate_quota(**kinds, playlist_creates=creates + s_creates, playlist_adds=adds + s_adds)
    return _emit({"count": len(eligible), "shorts": shorts, "playlist_creates": creates, "playlist_adds": adds,
                  "shorts_playlist_creates": s_creates, "shorts_playlist_adds": s_adds,
                  "estimated_units": units, "daily_quota": ytstudio.DAILY_QUOTA,
                  "over_safe_daily": a.mode == "upload" and len(eligible) > SAFE_UPLOADS_PER_DAY})


def cmd_quota(a: argparse.Namespace) -> int:
    try:
        walker = _walker_states(Path(a.folder), a.lang, a.repo)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    if walker:
        return _walker_quota(a, *walker)
    d = discover(Path(a.folder))
    if a.mode == "upload":
        count = len([v for v in d.videos if v.sidecar is not None and not v.live])
        units = estimate_quota(uploads=count)
    else:
        count = len([v for v in d.videos if v.sidecar is not None])
        units = estimate_quota(updates=count)
    return _emit({"count": count, "estimated_units": units, "daily_quota": ytstudio.DAILY_QUOTA,
                  "over_safe_daily": a.mode == "upload" and count > SAFE_UPLOADS_PER_DAY})


def _config_payload() -> dict:
    cfg = load_config()
    brand = config_path().parent / "brand.md"
    return {**to_jsonable(cfg), "mode": default_mode(cfg), "path": str(config_path()),
            "brand_path": str(brand), "brand_exists": brand.exists()}


def cmd_config(a: argparse.Namespace) -> int:
    if a.action == "set":
        try:
            save_config(set_value(load_config(), a.key, a.value))
        except ValueError as exc:
            return _error(str(exc))
    return _emit(_config_payload())


def cmd_secrets_present(a: argparse.Namespace) -> int:
    return _emit({"client_secrets_present": CLIENT_SECRETS.exists()})


class _SourceError(Exception):
    def __init__(self, message: str, code: int):
        super().__init__(message)
        self.code = code


STORE_REFUSAL = "the shared store cannot be used: {}; run metatube-helper store status"


def _store_ctx(folder: Path):
    """The StoreContext of a Walker source in store mode, None in file mode; opened once per command. Raises
    _SourceError (exit 1) when the store is configured but cannot be used: never a fallback to the files."""
    key = Path(folder).resolve()
    if key not in _CTX:
        from metatube_helper.store.mode import store_for

        try:
            _CTX[key] = store_for(Path(folder), _profile(), _CHANNEL)
        except StoreError as exc:
            raise _SourceError(STORE_REFUSAL.format(exc), 1) from None
        except RuntimeError as exc:  # the profile's channel could not be told
            raise _SourceError(str(exc), 1) from None
    return _CTX[key]


def _provider(folder: Path, src: WalkerSource):
    """`resolve`'s run provider in store mode; None (Walker's folders) in file mode."""
    ctx = _store_ctx(folder)
    if ctx is None:
        return None
    from metatube_helper.store.source import StoreProvider

    return StoreProvider(ctx, src)


def _languages(folder: Path, src: WalkerSource) -> list[str]:
    """`languages(src)`, and in store mode also the languages the store has runs in."""
    found = languages(src)
    ctx = _store_ctx(folder)
    if ctx is None:
        return found
    from metatube_helper.store import walker_read
    from metatube_helper.store.source import owner_of

    subject, series, _ = owner_of(src, src.episodes[0] if src.episodes else None)
    try:
        stored = walker_read.langs(ctx.store, subject, series)
    except StoreError as exc:
        raise _SourceError(STORE_REFUSAL.format(exc), 1) from None
    return found + sorted(x for x in stored if x not in found)


def _manifest(folder: Path, src: WalkerSource, lang: str) -> Manifest:
    """A language's manifest: the store's rows of the command's channel in store mode, else `metatube.yaml`."""
    ctx = _store_ctx(folder)
    if ctx is None:
        return load_manifest(folder, lang)
    from metatube_helper.store.source import load_manifest_store

    try:
        return load_manifest_store(ctx, src, lang, ctx.channel)
    except StoreError as exc:
        raise _SourceError(STORE_REFUSAL.format(exc), 1) from None


def _load_walker(folder: Path, repo: str | None = None, lang: str = "en") -> tuple[WalkerSource, Manifest]:
    """Load a Walker series/single source and its manifest, or raise _SourceError. In store mode the manifest comes
    from the store and `metatube.yaml` is neither read nor written."""
    if not folder.is_dir():
        raise _SourceError(f"not a folder: {folder}", 2)
    kind = detect(folder)
    if kind == "episode":
        raise _SourceError(f"this is an episode; point me at the series folder: {folder.parent}", 2)
    if kind == "plain":
        raise _SourceError(f"not a Walker series or single-video folder: {folder}", 2)
    if _store_ctx(folder) is not None:
        src = load_source(folder)  # the repo from the path, else --repo
        src.repo_name = src.repo_name or repo
        if src.repo_name is None:
            raise _SourceError("repo name unknown; pass --repo <name Walker uses under ~/.walker>", 1)
        return src, _manifest(folder, src, lang)
    m = load_manifest(folder, lang)
    src = load_source(folder, repo)
    if repo and m.repo != repo:
        m.repo = repo
        save_manifest(folder, m)
    if src.repo_name is None:
        src.repo_name = m.repo
    if src.repo_name is None:
        raise _SourceError("repo name unknown; pass --repo <name Walker uses under ~/.walker>", 1)
    return src, m


def _walker_states(folder: Path, lang: str = "en",
                   repo: str | None = None) -> tuple[WalkerSource, Manifest, list[EpisodeState]] | None:
    """Resolve a Walker source in one language for the v1 subcommands; None for a plain folder. Raises _SourceError."""
    if folder.is_dir() and detect(folder) == "plain":
        return None
    src, m = _load_walker(folder, repo, lang)
    return src, m, _resolve(folder, src, m, lang)


def _resolve(folder: Path, src: WalkerSource, m: Manifest, lang: str = "en") -> list[EpisodeState]:
    try:
        return resolve(src, m, lang, _provider(folder, src))
    except StoreError as exc:
        raise _SourceError(STORE_REFUSAL.format(exc), 1) from None


def _walker_context(a: argparse.Namespace):
    """Returns (src, manifest, None) or (None, None, exit code)."""
    try:
        src, m = _load_walker(Path(a.source), getattr(a, "repo", None), getattr(a, "lang", "en"))
    except _SourceError as exc:
        return None, None, _error(str(exc), exc.code)
    return src, m, None


def cmd_walker_status(a: argparse.Namespace) -> int:
    """Read-only, and never refused on Walker's account: in store mode a run Walker failed for carries that as its
    note; in file mode the payload is as it was."""
    from metatube_helper import walker_publish as wp

    src, m, code = _walker_context(a)
    if src is None:
        return code
    folder = Path(a.source)
    try:
        states = _resolve(folder, src, m)
        base = video_root(src, "_").parents[1] if src.kind == "series" else video_root(src, None)
        payload = {"kind": src.kind, "title": src.title, "repo": src.repo_name, "video_root_base": base,
                   "episodes": _with_walker(a, folder, src, states, "en"), "playlist": m.playlist,
                   **_shorts_status(src, m, states)}
        others = _languages(folder, src)[1:]
        if others:  # only then: an English-only source's answer is as it was before languages
            payload["languages"] = {lang: _lang_status(a, folder, src, _manifest(folder, src, lang), lang)
                                    for lang in others}
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    ctx = _store_ctx(folder)
    if ctx is not None:  # file mode's payload stays as it was (spec 9): Walker's words are only for the store
        payload["store"] = {"channel": ctx.channel, "server": server_label(ctx.settings.db_url)}
        payload["walker"] = wp.locate().payload()
    return _emit(payload)


def _lang_status(a: argparse.Namespace, folder: Path, src: WalkerSource, m: Manifest, lang: str) -> dict:
    """walker-status' fields for one language other than English: its episodes (each with its Shorts) and playlists."""
    states = _resolve(folder, src, m, lang)
    return {"episodes": _with_walker(a, folder, src, states, lang), "playlist": m.playlist,
            **_shorts_status(src, m, states)}


def _with_walker(a: argparse.Namespace, folder: Path, src: WalkerSource, states: list[EpisodeState],
                 lang: str) -> list:
    """`states`, in store mode with each chosen run and each Short carrying `_walker_view`'s fields; file mode: as
    they were (whose words a video uses is known only from the store's rows)."""
    ctx = _store_ctx(folder)
    if ctx is None:
        return states
    keys = [k for st in states for _, k, _ in _view_items(src, st, lang)]
    try:
        words_by_key = _row_words(ctx, keys)
    except StoreError as exc:
        raise _SourceError(STORE_REFUSAL.format(exc), 1) from None
    out = []
    for st in states:
        e = to_jsonable(st)
        view = _walker_view(a, src, st, lang, words_by_key)
        if view["run"] is not None:
            e["run"].update(view["run"])
        for short in e["shorts"]:
            short.update(view["shorts"].get(short["number"], {}))
        out.append(e)
    return out


def _view_items(src: WalkerSource, st: EpisodeState, lang: str) -> list:
    """(slot, key, item) for an episode's chosen run ("run", its key, "video") and each Short (its number twice)."""
    from metatube_helper.store.keys import YtKey
    from metatube_helper.store.source import owner_of

    subject, series, episode = owner_of(src, st.key if src.kind == "series" else None)
    items = []
    if st.run is not None:
        items.append(("run", YtKey(subject, series, episode, lang, st.run.run_id, None), "video"))
    for s in st.shorts:
        items.append((s.number, YtKey(subject, series, episode, lang, s.run_id, s.number), s.number))
    return items


def _row_words(ctx, keys) -> dict:
    """key -> (whose words its row publishes or None, what was last sent or None), for the command's channel."""
    from metatube_helper.store import publications

    with ctx.store.snapshot() as cur:
        dest = publications.find_destination(cur, ctx.channel)
        if dest is None:
            return {}
        return {k: (publications.words_of(cur, dest, k), publications.last_sent(cur, dest, k)) for k in keys}


def _walker_view(a: argparse.Namespace, src: WalkerSource, st: EpisodeState, lang: str, words_by_key) -> dict:
    """walker-status' fields for an episode's chosen run and each of its Shorts (spec 9): `{"run": {...} or None,
    "shorts": {number: {...}}}`, each with `words_from` (whose words it uses or would use: a row's marker, a live
    row's MetaTube words, `unknown` when Walker could not be asked or refused, else Walker's when Walker has words for
    it; `unknown` too when Walker has the run's words but none for the item, its block then carrying `refusal`;
    `metatube` only when Walker is not usable or has no words for the run), `walker_words_available`,
    `walker_sent` (None unless the row publishes Walker's words and Walker gives them now; false while they are not
    yet sent, or Walker's have changed since) and `walker` (`{cut, approved, problems, warnings, words}`, the problems scoped to the item; `{note}` when Walker could
    not be asked). Walker's answer is asked once per run (`ask` caches it)."""
    from metatube_helper import walker_publish as wp

    ctx = _store_ctx(Path(a.source))
    live = {"run": st.run.video_id if st.run else None, **{s.number: s.video_id for s in st.shorts}}
    out: dict = {"run": None, "shorts": {}}
    for slot, key, item in _view_items(src, st, lang):
        refused = False
        try:
            located, w, path = _walker_for(a, key, ctx)
            note = None if w is not None else located.note
        except _WalkerRefusal as exc:  # Walker could not be asked, or refused: whose words is not known
            w, path, note, refused = None, "today", str(exc), True
        text = wp.item_words(w, item) if path == "walker" else None
        words, last = words_by_key.get(key, (None, None))
        if words == "walker":
            words_from = "walker"
        elif live[slot]:
            words_from = "metatube"  # live on MetaTube's words until adopted (an update never needs Walker)
        elif refused or (path == "walker" and text is None):
            words_from = "unknown"  # never "metatube": the skill must not draft what Walker may own (or owns)
        else:
            words_from = "walker" if text is not None else "metatube"
        sent = None
        if words == "walker" and text is not None:  # unknown while Walker's current words are
            sent = last is not None and wp.unchanged(text, last)
        if w is None:
            block = {"note": note}
        else:
            if item == "video":
                cut = {"rel": w.cut.rel, "sha256": w.cut.sha256} if w.cut else None
            else:
                cut = {"rel": w.shorts[item]["rel"]} if item in w.shorts else None
            block = {"cut": cut, "approved": w.approved, "problems": wp.item_problems(w, item),
                     "warnings": w.warnings, "words": text}
            if path == "walker" and text is None:  # Walker owns the run's words, none for this item: say why
                block["refusal"] = wp.refusal(w, item, store_mode=True) or f"Walker has no words for {item}"
        view = {"words_from": words_from, "walker_words_available": text is not None, "walker_sent": sent,
                "walker": block}
        if slot == "run":
            out["run"] = view
        else:
            out["shorts"][slot] = view
    return out


def _shorts_pending(m: Manifest, states: list[EpisodeState]) -> list[tuple[str, int, str]]:
    """The live Shorts the Shorts playlist does not hold yet, in order (every live Short with no record)."""
    added = set(m.shorts_playlist.added) if m.shorts_playlist else set()
    return [(k, n, v) for k, n, v in live_shorts(states) if v not in added]


def _shorts_status(src: WalkerSource, m: Manifest, states: list[EpisodeState]) -> dict:
    """walker-status' Shorts playlist fields: the record, the text derived from the series playlist, what is left."""
    if src.kind != "series":
        return {"shorts_playlist": None, "shorts_playlist_suggested": None, "shorts_playlist_pending": []}
    suggested = None
    if m.playlist is not None:
        title, description, privacy = shorts_text(m.playlist)
        suggested = {"title": title, "description": description, "privacy": privacy}
    return {"shorts_playlist": m.shorts_playlist, "shorts_playlist_suggested": suggested,
            "shorts_playlist_pending": [{"key": k, "short_number": n, "video_id": v}
                                        for k, n, v in _shorts_pending(m, states)]}


def cmd_walker_sync(a: argparse.Namespace) -> int:
    src, m, code = _walker_context(a)
    if src is None:
        return code
    ctx = _store_ctx(Path(a.source))
    if ctx is not None:  # the store is the record: only report how the files differ from it
        from metatube_helper.store.transfer import check

        try:
            differences = check(ctx, Path(a.source), src, a.lang)
        except StoreError as exc:
            return _error(STORE_REFUSAL.format(exc))
        return _emit({"store": True, "consistent": not differences, "differences": differences},
                     1 if differences else 0)
    states = resolve(src, m, m.lang)
    # a `disagreement` state that still has a run is the manifest-vs-sidecar clash; sync_ids reports it
    live = {s.key: (s.run.run_id, s.run.video_id) for s in states
            if s.status in ("live", "disagreement") and s.run and s.run.video_id}
    m2, conflicts = sync_ids(m, live)
    disagreements = [{"episode": s.key, "message": s.message} for s in states if s.status == "disagreement"]
    if conflicts or disagreements:
        return _emit({"synced": False, "conflicts": conflicts, "disagreements": disagreements}, 1)
    save_manifest(Path(a.source), m2)
    return _emit({"synced": True, "episodes": m2.episodes, "conflicts": [], "disagreements": []})


def _series_context(a: argparse.Namespace):
    """Like _walker_context, but refuses a single Walker video: only a series gets a playlist. In store mode the
    manifest is the profile's live channel's: playlists are created and filled on that channel only."""
    global _CHANNEL
    try:
        ctx = _store_ctx(Path(a.source))  # the store first: when it cannot be used, nothing asks YouTube
        if ctx is not None:
            _CHANNEL = ctx.channel = live_channel(_profile()).channel_id
    except _SourceError as exc:
        return None, None, _error(str(exc), exc.code)
    except RuntimeError as exc:
        return None, None, _error(str(exc))
    src, m, code = _walker_context(a)
    if src is not None and src.kind != "series":
        return None, None, _error("playlists are for a Walker series; a single Walker video has none")
    return src, m, code


def _save_manifest(a: argparse.Namespace, src: WalkerSource, m: Manifest) -> dict:
    """Save a playlist command's manifest: metatube.yaml in file mode ({}); in store mode the live channel's rows,
    then an export (its result returned). StoreError when the store refuses the write."""
    ctx = _store_ctx(Path(a.source))
    if ctx is None:
        save_manifest(Path(a.source), m)
        return {}
    from metatube_helper.channel import ensure_registered, require_channel
    from metatube_helper.store.source import save_manifest_store

    require_channel(ctx.channel, _profile(), ctx.titles)
    ensure_registered(ctx.store, ctx.channel, _profile())
    save_manifest_store(ctx, src, m, ctx.channel)
    return _export_after(ctx, Path(a.source), src)


def _require_live(a: argparse.Namespace) -> None:
    """Store mode: ChannelMismatch unless the profile is on the manifest's channel (always so via _series_context)."""
    ctx = _store_ctx(Path(a.source))
    if ctx is not None:
        from metatube_helper.channel import require_channel

        require_channel(ctx.channel, _profile(), ctx.titles)


def _known_ids(m: Manifest, states: list[EpisodeState]) -> set[str]:
    return {s.video_id for s in states if s.video_id} | {r.video_id for r in m.episodes.values() if r.video_id}


NO_SHORTS_DRAFT = "no Shorts playlist draft; run playlist-draft --shorts"


@dataclass
class _Target:
    """The playlist a command works on: the series playlist, or with --shorts the Shorts playlist."""
    attr: str  # the manifest field: "playlist" or "shorts_playlist"
    videos: list[tuple[str, str]]  # (key, video_id) in playlist order
    known: set[str]  # the video ids that belong in it
    title_test: str | None  # flag_items' title test: the series title, or None (Shorts: by id only)
    numbers: dict[str, int]  # a Short's key -> its number


def _target(shorts: bool, src: WalkerSource, m: Manifest, states: list[EpisodeState]) -> _Target:
    if shorts:
        live = live_shorts(states)
        return _Target("shorts_playlist", [(k, v) for k, _, v in live], {v for _, _, v in live}, None,
                       {k: n for k, n, _ in live})
    return _Target("playlist", episode_videos(states), _known_ids(m, states), src.title, {})


def _with_number(entry: dict, t: _Target) -> dict:
    n = t.numbers.get(entry["episode"])
    return {**entry, "short_number": n} if n is not None else entry


def cmd_playlist_draft(a: argparse.Namespace) -> int:
    if a.walker and (a.draft is not None or a.shorts):
        return _error("--walker takes the series playlist's words from Walker: leave out --from and --shorts")
    src, m, code = _series_context(a)
    if src is None:
        return code
    if a.walker:
        return _playlist_draft_walker(a, src, m)
    if a.shorts and m.playlist is None:
        return _error("draft the series playlist first")
    if a.draft is None and not a.shorts:
        return _error("playlist-draft needs --from DRAFT")
    if a.draft is None:
        title, description, privacy = shorts_text(m.playlist)
    else:
        try:
            raw = YAML(typ="safe").load(Path(a.draft).read_text(encoding="utf-8")) or {}
        except (OSError, YAMLError) as exc:
            return _error(f"cannot read draft {a.draft}: {exc}")
        if not isinstance(raw, dict):
            return _error(f"draft {a.draft} is not a mapping of title, description, privacy")
        title, description, privacy = (str(raw.get(k) or "") for k in ("title", "description", "privacy"))
    errors = lint_playlist(title, description, privacy)
    if errors:
        return _emit({"errors": errors}, 1)
    if a.shorts and same_title(title, m.playlist.title):
        return _error("the Shorts playlist's title is the series playlist's; give it its own")
    attr = "shorts_playlist" if a.shorts else "playlist"
    old = getattr(m, attr)
    setattr(m, attr, PlaylistRecord(title, description, privacy,
                                    id=old.id if old else None, added=list(old.added) if old else []))
    try:
        saved = _save_manifest(a, src, m)
    except (StoreError, RuntimeError, ChannelMismatch) as exc:
        return _error(str(exc))
    return _emit({attr: getattr(m, attr), "written": True, **saved})


def _playlist_draft_walker(a: argparse.Namespace, src: WalkerSource, m: Manifest) -> int:
    """The series playlist's title and description from Walker's `playlist`, asked of the first episode with a chosen
    run; privacy from `defaults.privacy`. Refused on a run or playlist problem, or when Walker gave none: never
    MetaTube's own draft instead. A created playlist keeps its id and its added videos, as with --from."""
    from metatube_helper import walker_publish as wp
    from metatube_helper.store.keys import YtKey
    from metatube_helper.store.source import owner_of

    folder = Path(a.source)
    try:
        ctx = _store_ctx(folder)
        if ctx is None:
            return _error("playlist-draft --walker needs the shared store: Walker's words are published only from it")
        first = next((s for s in _resolve(folder, src, m, a.lang) if s.run is not None), None)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    if first is None:
        return _error(f"no episode has a rendered run in {a.lang}: Walker's playlist words are asked of the first "
                      "episode's run")
    key = YtKey(*owner_of(src, first.key), a.lang, first.run.run_id, None)
    try:
        located, w, _ = _walker_for(a, key, ctx)
    except _WalkerRefusal as exc:
        return _walker_refused(exc)
    pre, block = _walker_prefix(key), _walker_block(located, w)
    why = (wp.refusal(w, "playlist", store_mode=True) if w is not None
           else f"the playlist's words are not ready: {located.note or 'walker is not usable'}")
    if why:
        return _walker_refused(_WalkerRefusal(pre + why, block))
    title, description = w.playlist["title"], w.playlist["description"]
    privacy = str(load_config().defaults.get("privacy") or "")
    if not privacy:
        return _error("set defaults.privacy (metatube-helper config set defaults.privacy public|unlisted|private): "
                      "the playlist's privacy comes from it")
    errors = lint_playlist(title, description, privacy)
    if errors:
        return _emit({"errors": errors, "walker": block}, 1)
    old = m.playlist
    m.playlist = PlaylistRecord(title, description, privacy, id=old.id if old else None,
                                added=list(old.added) if old else [])
    try:
        saved = _save_manifest(a, src, m)
    except (StoreError, RuntimeError, ChannelMismatch) as exc:
        return _error(str(exc))
    return _emit({"playlist": m.playlist, "written": True, "words_from": "walker", "walker": block, **saved})


def _run_adds(playlist_id: str, plan: list[tuple[str, str, int]], t: _Target) -> list[dict]:
    """Run each add in order; stop at the first that exits non-zero or doesn't report `1 added, 0 failed`
    (later positions assume it worked). Unattempted adds have returncode None."""
    results, stopped = [], False
    for episode, video_id, position in plan:
        args = add_argv(playlist_id, video_id, position, execute=True)
        entry = _with_number({"episode": episode, "video_id": video_id, "position": position}, t)
        if stopped:
            results.append({**entry, "argv": ["ytstudio", *args], "returncode": None, "stdout": "", "stderr": ""})
            continue
        r = run_ytstudio(args, _profile())
        results.append({**entry, "argv": r.argv, "returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr})
        stopped = r.returncode != 0 or "1 added, 0 failed" not in r.stdout
    return results


def _playlist_language(m: Manifest) -> str | None:
    return load_config().defaults.get("default_language") if m.lang == "en" else youtube_language(m.lang)


def cmd_playlist(a: argparse.Namespace) -> int:
    src, m, code = _series_context(a)
    if src is None:
        return code
    pl = m.shorts_playlist if a.shorts else m.playlist
    if pl is None:
        return _error(NO_SHORTS_DRAFT if a.shorts else "no playlist draft; run generate")
    if a.shorts and not (m.playlist and m.playlist.id):
        return _error("create the series playlist first")
    states = resolve(src, m, m.lang)
    disagreements = [{"episode": s.key, "message": s.message} for s in states if s.status == "disagreement"]
    if disagreements:
        return _emit({"error": "video ids disagree; run walker-sync and resolve them first",
                      "disagreements": disagreements}, 1)
    errors = lint_playlist(pl.title, pl.description, pl.privacy)
    if errors:
        return _emit({"errors": errors}, 1)
    t = _target(a.shorts, src, m, states)
    if a.shorts and not t.videos and not pl.id:  # no live Short: nothing to add, so no empty playlist either
        return _emit({"playlist_id": None, "create": None, "adds": [], "executed": a.execute})
    saved: dict = {}
    try:
        _require_live(a)
        create = None
        if not pl.id:
            same = [p for p in list_playlists(_profile()) if same_title(p.title, pl.title)]
            if same and not a.create_new:
                collision = []
                for p in same:
                    its = playlist_items(p.id, _profile())
                    collision.append({"id": p.id, "title": p.title, "items": its,
                                      "flagged": flag_items(its, t.known, t.title_test)})
                return _emit({"collision": collision}, 1)
            args = create_playlist_argv(pl.title, pl.description, pl.privacy,
                                        _playlist_language(m), execute=a.execute)
            text = {"title": pl.title, "description": pl.description, "privacy": pl.privacy}
            if not a.execute:
                create = {"argv": ["ytstudio", *args], **text}
            else:
                r = run_ytstudio(args, _profile())
                create = {"argv": r.argv, **text, "returncode": r.returncode, "stdout": r.stdout, "stderr": r.stderr}
                if r.returncode != 0:
                    return _emit({"error": "playlist create failed", **create}, 1)
                try:
                    pl.id = parse_created_id(r.stdout)
                except ValueError as exc:
                    adopt = "playlist-adopt --shorts" if a.shorts else "playlist-adopt"
                    return _emit({"error": f"{exc}; the playlist may have been created: find it in Studio and "
                                           f"run {adopt} with its id", **create}, 1)
                pl.added = []
                saved = _save_manifest(a, src, m)  # recorded before any add, so a failure can't orphan it
        items = playlist_items(pl.id, _profile()) if pl.id else []
        if a.execute:  # already in it (an add that timed out but went through, or one added by hand): recorded
            there = {i.video_id for i in items}
            pl.added += [v for _, v in t.videos if v in there and v not in pl.added]
        plan = plan_adds(t.videos, set(pl.added), items)
        if not a.execute:
            target = pl.id or "<new playlist id>"
            adds = [_with_number({"episode": e, "video_id": v, "position": p,
                                  "argv": ["ytstudio", *add_argv(target, v, p, execute=False)]}, t)
                    for e, v, p in plan]
            return _emit({"playlist_id": pl.id, "create": create, "adds": adds, "executed": False})
        results = _run_adds(pl.id, plan, t)
        present = {i.video_id for i in playlist_items(pl.id, _profile())} if results else set()
        pl.added += [r["video_id"] for r in results if r["video_id"] in present and r["video_id"] not in pl.added]
        saved = _save_manifest(a, src, m)
    except (StoreError, RuntimeError, ChannelMismatch) as exc:
        return _error(str(exc))
    not_added = [r for r in results if r["video_id"] not in present]
    return _emit({"playlist_id": pl.id, "create": create, "adds": results, "added": pl.added,
                  "not_added": not_added, "executed": True, **saved}, 1 if not_added else 0)


def cmd_playlist_adopt(a: argparse.Namespace) -> int:
    src, m, code = _series_context(a)
    if src is None:
        return code
    pl, other = (m.shorts_playlist, m.playlist) if a.shorts else (m.playlist, m.shorts_playlist)
    if pl is None:
        return _error(NO_SHORTS_DRAFT if a.shorts else "no playlist draft; run generate")
    if other is not None and other.id == a.playlist_id:
        which = "the series playlist" if a.shorts else "the Shorts playlist"
        return _error(f"{a.playlist_id} is {which}; refusing to adopt it as this one")
    if pl.id and pl.id != a.playlist_id:
        return _error(f"metatube.yaml already records playlist {pl.id}; refusing to replace it")
    states = resolve(src, m, m.lang)
    t = _target(a.shorts, src, m, states)
    try:
        its = playlist_items(a.playlist_id, _profile())
    except RuntimeError as exc:
        return _error(str(exc))
    flagged = flag_items(its, t.known, t.title_test)
    saved: dict = {}
    if a.confirm:
        pl.id = a.playlist_id
        pl.added = [i.video_id for i in its if i.video_id in t.known]
        try:
            saved = _save_manifest(a, src, m)
        except (StoreError, RuntimeError, ChannelMismatch) as exc:
            return _error(str(exc))
    return _emit({"playlist_id": a.playlist_id, "items": its, "flagged": flagged, "adopted": a.confirm, **saved})


def _store_settings():
    """The configured store's settings, or a StoreError saying why there are none."""
    s = load_settings()
    if s is None:
        raise StoreError(f"no shared store: {walker_dir() / 'config.yaml'} has no `store:`")
    return s


def cmd_store_migrate(a: argparse.Namespace) -> int:
    from metatube_helper.store.rows import PgStore

    try:
        store = PgStore(_store_settings().db_url)
        try:
            result = store.preview() if a.dry_run else store.migrate()
            found = store.schema("metatube")
            version = found[0] if found else None
        finally:
            store.close()
    except StoreError as exc:
        return _error(str(exc))
    return _emit({**result, "version": version})


def _metatube_store():
    """A PgStore on the configured store whose `metatube` schema this MetaTube can use (no Walker source needed)."""
    from metatube_helper.store.rows import PgStore, metatube_problem

    store = PgStore(_store_settings().db_url)
    try:
        problem = metatube_problem(store.schema("metatube"))
    except StoreError:
        store.close()
        raise
    if problem:
        store.close()
        raise StoreError(f"{problem[0]}; {problem[1]}")
    return store


def cmd_channel_register(a: argparse.Namespace) -> int:
    try:
        store = _metatube_store()
        try:
            live = live_channel(_profile())
            store.register_channel(live.channel_id, live.title)
        finally:
            store.close()
    except (StoreError, RuntimeError) as exc:
        return _error(str(exc))
    return _emit({"registered": True, "profile": _profile(), "channel_id": live.channel_id, "title": live.title})


def cmd_channel_list(a: argparse.Namespace) -> int:
    try:
        store = _metatube_store()
        try:
            rows = store.channels()
        finally:
            store.close()
    except StoreError as exc:
        return _error(str(exc))
    return _emit({"channels": [{"channel_id": k, "title": v} for k, v in rows.items()]})


def _store_source(a: argparse.Namespace):
    """(src, ctx) of a Walker source in store mode, or an exit code."""
    folder = Path(a.source)
    try:
        ctx = _store_needed(folder, f"{a.command} needs the shared store: `store:` in Walker's config.yaml")
        src, _ = _load_walker(folder, getattr(a, "repo", None))
    except _SourceError as exc:
        return None, None, _error(str(exc), exc.code)
    return src, ctx, None


def _store_needed(folder: Path, refusal: str):
    """The folder's StoreContext; _SourceError when it is not in store mode, raised before anything is read or saved
    (file mode's _load_walker may save `--repo` into metatube.yaml). A folder that is not a Walker source gets
    _load_walker's own error."""
    ctx = _store_ctx(folder)
    if ctx is None:
        if folder.is_dir() and detect(folder) in ("series", "single"):
            raise _SourceError(refusal, 1)
        _load_walker(folder)  # raises: not a Walker source
        raise _SourceError(refusal, 1)
    return ctx


def cmd_store_import(a: argparse.Namespace) -> int:
    from metatube_helper.store.transfer import apply_import, import_channel, plan_import, read_file

    src, ctx, code = _store_source(a)
    if src is None:
        return code
    folder = Path(a.source)
    try:
        top = import_channel(folder, read_file(folder), a.channel, ctx.channel)
        items = plan_import(ctx, folder, src, top)
        conflicts = sum(1 for i in items if i.action == "conflict")
        if conflicts or not a.execute:  # all or nothing: a conflict imports nothing, so nothing is exported over
            return _emit({"items": items, "executed": False, "conflicts": conflicts}, 1 if conflicts else 0)
        inserted = apply_import(ctx, items)
    except (StoreError, RuntimeError) as exc:
        return _error(str(exc))
    return _emit({"items": items, "executed": True, "conflicts": 0, "inserted": inserted, "channel": top,
                  **_export_after(ctx, folder, src, top=top, imported=True)})


def cmd_store_export(a: argparse.Namespace) -> int:
    from metatube_helper.store.transfer import export

    src, ctx, code = _store_source(a)
    if src is None:
        return code
    try:
        return _emit({"path": str(export(ctx, Path(a.source), src))})
    except (StoreError, OSError) as exc:
        return _error(str(exc))


def cmd_pin(a: argparse.Namespace) -> int:
    from metatube_helper.channel import ensure_registered
    from metatube_helper.manifest import EpisodeRecord
    from metatube_helper.store.source import save_manifest_store

    folder = Path(a.source)
    try:
        ctx = _store_needed(folder, "pin keeps its record in the shared store; without one, set pin_run in "
                                    "metatube.yaml")
        src, m = _load_walker(folder, getattr(a, "repo", None), a.lang)
    except _SourceError as exc:
        return _error(str(exc), exc.code)
    key = a.episode if src.kind == "series" else SINGLE_KEY
    if src.kind == "series" and a.episode not in src.episodes:
        return _error(f"no episode {a.episode} in this series")
    if not RUN_ID.match(a.run_id):
        return _error(f"{a.run_id} is not a Walker run id (YYYYMMDD-HHMMSS)")
    from metatube_helper.store import walker_read
    from metatube_helper.walker import run_folders

    episode = a.episode if src.kind == "series" else None
    here = {p.name for p in run_folders(video_root(src, episode), a.lang)}
    try:
        stored = {r.key.run_id for r in walker_read.runs(ctx.store, str(src.repo_name),
                                                         str(src.series_name) if src.kind == "series" else "",
                                                         episode or "", a.lang)}
    except StoreError as exc:
        return _error(str(exc))
    if a.run_id not in here | stored:
        return _error(f"no run {a.run_id} of {key} ({a.lang}) here or in the store")
    rec = m.episodes.setdefault(key, EpisodeRecord())
    rec.pin_run = a.run_id
    try:
        ensure_registered(ctx.store, ctx.channel, _profile())
        save_manifest_store(ctx, src, m, ctx.channel)
    except (StoreError, RuntimeError) as exc:
        return _error(str(exc))
    return _emit({"episode": key, "lang": a.lang, "pin_run": a.run_id, "channel": ctx.channel,
                  **_export_after(ctx, folder, src)})


def _today():
    from datetime import date

    return date.today()


def cmd_analytics_fetch(a: argparse.Namespace) -> int:
    from metatube_helper.store import analytics

    src, ctx, code = _store_source(a)
    if src is None:
        return code
    if a.days < 1:
        return _error("--days must be 1 or more")
    try:
        # looked up at call time, so the tests' fakes of either are used
        videos, scope = analytics.fetch(ctx, src, a.lang, a.days, _today(), run_ytstudio,
                                        lambda *x: ytstudio.run_ytstudio_python(*x))
    except (StoreError, RuntimeError) as exc:
        return _error(str(exc))
    payload: dict = {"videos": videos}
    if scope:
        payload["scope_error"] = "log in again: ytstudio login (the login lacks YouTube Analytics' scope)"
    return _emit(payload, 1 if any(v["status"] == "failed" for v in videos) else 0)


def cmd_analytics_report(a: argparse.Namespace) -> int:
    from metatube_helper.store import analytics

    global _CHANNEL
    # the report reads the store only: its channel is given, never asked of YouTube
    _CHANNEL = a.channel or load_config().channel_id
    if not _CHANNEL:
        return _error("analytics report needs a channel: pass --channel UC... or set channel_id with "
                      "metatube-helper config set channel_id")
    src, ctx, code = _store_source(a)
    if src is None:
        return code
    try:
        return _emit({"markdown": analytics.report(ctx, src, ctx.channel, a.lang)})
    except StoreError as exc:
        return _error(str(exc))


def _schema_status(found: tuple[int, int] | None, problem) -> dict:
    out: dict = {"version": found[0] if found else None, "compat": found[1] if found else None}
    issue = problem(found)
    out["usable"] = issue is None
    if issue:
        out["reason"], out["next_step"] = issue
    return out


def cmd_store_status(a: argparse.Namespace) -> int:
    """The store's server (never its credentials), both schemas, the container's reach, the SAS expiry (or the service
    principal), channels and destinations."""
    from metatube_helper.store.blobs import reachable
    from metatube_helper.store.rows import PgStore, metatube_problem, walker_problem

    try:
        s = _store_settings()
    except StoreError as exc:
        return _error(str(exc))
    payload: dict = {"server": server_label(s.db_url)}
    store = PgStore(s.db_url)
    try:
        payload["metatube"] = _schema_status(store.schema("metatube"), metatube_problem)
        payload["walker"] = _schema_status(store.schema("walker"), walker_problem)
        usable = payload["metatube"]["usable"]  # destination exists only from 0002, so a compat 1 store lists none
        payload["channels"] = [{"channel_id": k, "title": v} for k, v in store.channels().items()] if usable else []
        payload["destinations"] = ([{"platform": p, "account_id": a, "title": t} for p, a, t in store.destinations()]
                                    if usable else [])
    except StoreError as exc:
        down = {"version": None, "compat": None, "usable": False, "reason": str(exc),
                "next_step": "check WALKER_STORE_URL, the network and the server's firewall"}
        payload.update(metatube=down, walker=dict(down), channels=[], destinations=[])
    finally:
        store.close()
    ok, reason = reachable(s)
    payload["container"] = {"name": s.container, "reachable": ok, **({"reason": reason} if reason else {})}
    payload["auth"] = auth_label(s)
    payload["sas_days_left"] = (None if s.service_principal
                                else sas_days_left(s.blob_url, datetime.now(UTC)) if s.blob_url else None)
    usable = payload["metatube"]["usable"] and payload["walker"]["usable"] and ok
    return _emit(payload, 0 if usable else 1)


def _lang(value: str) -> str:
    if not LANG.match(value):
        raise argparse.ArgumentTypeError(f"a language is two lowercase letters (en, hi), not {value!r}")
    return value


def _lang_arg(s: argparse.ArgumentParser) -> None:
    s.add_argument("--lang", type=_lang, default="en", help="the language's cut: Walker's video/<lang>/ (default en)")


def _parser() -> argparse.ArgumentParser:
    p = argparse.ArgumentParser(prog="metatube-helper")
    sub = p.add_subparsers(dest="command", required=True)
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--profile", default=None,
                        help="the ytstudio profile to use (default: config's ytstudio_profile)")

    def leaf(parent, name: str, **kw) -> argparse.ArgumentParser:
        """A subcommand that runs: every one takes --profile."""
        return parent.add_parser(name, parents=[common], **kw)

    s = leaf(sub, "discover"); s.add_argument("folder"); s.set_defaults(fn=cmd_discover)
    s = leaf(sub, "lint"); s.add_argument("path"); s.set_defaults(fn=cmd_lint)
    s = leaf(sub, "auth-check"); s.set_defaults(fn=cmd_auth_check)
    s = leaf(sub, "match"); s.add_argument("folder"); s.add_argument("--limit", type=int, default=50)
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    _lang_arg(s); s.set_defaults(fn=cmd_match)
    s = leaf(sub, "set-video-id"); s.add_argument("sidecar"); s.add_argument("ref")
    s.add_argument("--replace-deleted", action="store_true"); s.add_argument("--source", default=None)
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    s.set_defaults(fn=cmd_set_video_id)
    s = leaf(sub, "write-sidecar"); s.add_argument("sidecar")
    s.add_argument("--from", dest="draft", required=True)
    s.add_argument("--source", default=None, help="store mode: the Walker source (its metatube.yaml's channel:)")
    s.add_argument("--channel", default=None, help="store mode: the channel this sidecar is for (UC...)")
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    s.set_defaults(fn=cmd_write_sidecar)
    s = leaf(sub, "update"); s.add_argument("sidecar"); s.add_argument("--execute", action="store_true")
    s.add_argument("--source", default=None, help="store mode: the Walker source, exported after the change")
    s.add_argument("--adopt-walker-words", action="store_true",
                   help="store mode: send Walker's words for this live video and publish them from now on")
    s.add_argument("--resend", action="store_true",
                   help="store mode, Walker's words: send all three fields even when they are what was last sent")
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    s.set_defaults(fn=cmd_update)
    s = leaf(sub, "upload"); s.add_argument("folder"); s.add_argument("--execute", action="store_true")
    s.add_argument("--max", type=int, default=None)
    s.add_argument("--source", default=None, help="store mode: the Walker source, exported after the change")
    s.add_argument("--privacy", choices=["private", "unlisted", "public"], default=None,
                   help="store mode, Walker's words: this upload's privacy (else the draft row's, else the default)")
    s.add_argument("--publish-at", dest="publish_at", default=None,
                   help="store mode, Walker's words: this upload's publish_at (ISO 8601 with a timezone)")
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    s.set_defaults(fn=cmd_upload)
    s = leaf(sub, "quota"); s.add_argument("folder")
    s.add_argument("--mode", choices=["update", "upload"], required=True); _lang_arg(s)
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    s.set_defaults(fn=cmd_quota)
    s = sub.add_parser("config"); cs = s.add_subparsers(dest="action", required=True)
    leaf(cs, "show").set_defaults(fn=cmd_config)
    c = leaf(cs, "set"); c.add_argument("key"); c.add_argument("value"); c.set_defaults(fn=cmd_config)
    s = leaf(sub, "walker-status"); s.add_argument("source"); s.add_argument("--repo", default=None)
    s.add_argument("--channel", default=None, help="store mode: the channel whose records to show (UC...)")
    s.set_defaults(fn=cmd_walker_status)
    s = leaf(sub, "walker-sync"); s.add_argument("source"); _lang_arg(s)
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    s.set_defaults(fn=cmd_walker_sync)
    s = leaf(sub, "playlist-draft"); s.add_argument("source")
    s.add_argument("--from", dest="draft", default=None); s.add_argument("--shorts", action="store_true")
    s.add_argument("--walker", action="store_true",
                   help="store mode: the series playlist's title and description from Walker's publish.yaml")
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    _lang_arg(s); s.set_defaults(fn=cmd_playlist_draft)
    s = leaf(sub, "playlist"); s.add_argument("source"); s.add_argument("--execute", action="store_true")
    s.add_argument("--create-new", action="store_true",
                   help="the same-title playlist is a different one; create this series' own")
    s.add_argument("--shorts", action="store_true", help="the series' Shorts playlist, not its episode playlist")
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    _lang_arg(s); s.set_defaults(fn=cmd_playlist)
    s = leaf(sub, "playlist-adopt"); s.add_argument("source"); s.add_argument("playlist_id")
    s.add_argument("--confirm", action="store_true"); s.add_argument("--shorts", action="store_true")
    s.add_argument("--repo", default=None, help="the name Walker uses under ~/.walker, when the path does not say")
    _lang_arg(s); s.set_defaults(fn=cmd_playlist_adopt)
    s = leaf(sub, "secrets-present"); s.set_defaults(fn=cmd_secrets_present)
    s = sub.add_parser("analytics", help="store mode: YouTube analytics of a Walker source's videos")
    an = s.add_subparsers(dest="action", required=True)
    c = leaf(an, "fetch", help="from YouTube into the store (the bare `analytics SOURCE` is this)")
    c.add_argument("source"); c.add_argument("--days", type=int, default=28)
    c.add_argument("--lang", default=None, help="one language only (default: all)")
    c.add_argument("--repo", default=None); c.set_defaults(fn=cmd_analytics_fetch)
    c = leaf(an, "report", help="Markdown from the store, with the sentence on screen at each drop; read-only")
    c.add_argument("source"); c.add_argument("--channel", default=None)
    c.add_argument("--lang", default=None, help="one language only (default: all)")
    c.add_argument("--repo", default=None); c.set_defaults(fn=cmd_analytics_report)
    s = sub.add_parser("store", help="the shared store (Walker's Postgres + Azure Blob)")
    st = s.add_subparsers(dest="action", required=True)
    c = leaf(st, "migrate", help="create or update the metatube schema")
    c.add_argument("--dry-run", action="store_true", help="say what would change; take no lock, run no file")
    c.set_defaults(fn=cmd_store_migrate)
    leaf(st, "status", help="the store's schemas, container and channels").set_defaults(fn=cmd_store_status)
    c = leaf(st, "import", help="a Walker source's metatube.yaml and sidecar files into the store (dry run)")
    c.add_argument("source"); c.add_argument("--execute", action="store_true")
    c.add_argument("--channel", default=None, help="the channel of a file without `channel:`")
    c.add_argument("--repo", default=None); c.set_defaults(fn=cmd_store_import)
    c = leaf(st, "export", help="write a Walker source's metatube.yaml from the store")
    c.add_argument("source"); c.add_argument("--channel", default=None); c.add_argument("--repo", default=None)
    c.set_defaults(fn=cmd_store_export)
    s = leaf(sub, "pin", help="store mode: publish this run for the episode rather than the latest")
    s.add_argument("source"); s.add_argument("episode"); s.add_argument("run_id"); _lang_arg(s)
    s.add_argument("--channel", default=None); s.add_argument("--repo", default=None); s.set_defaults(fn=cmd_pin)
    s = sub.add_parser("channel", help="the YouTube channels registered in the shared store")
    ch = s.add_subparsers(dest="action", required=True)
    leaf(ch, "register", help="register the profile's channel").set_defaults(fn=cmd_channel_register)
    leaf(ch, "list", help="the registered channels").set_defaults(fn=cmd_channel_list)
    return p


# A bare video id may start with "-" (e.g. -4QVAulxDCo), which argparse takes for a flag; a youtu.be link is not.
# shortcut: an id starting with "--" still reads as a flag, so pass its URL; no flag here is 11 characters long.
_DASH_ID = re.compile(r"^-[A-Za-z0-9_][A-Za-z0-9_-]{9}$")


_VALUED = {"--profile", "--days", "--lang", "--repo"}  # analytics fetch's options that take a value


def _analytics_default(argv: list[str]) -> list[str]:
    """`analytics [options] SOURCE` is `analytics fetch [options] SOURCE`."""
    if not argv or argv[0] != "analytics":
        return argv
    i = 1
    while i < len(argv):
        tok = argv[i]
        if tok in _VALUED:
            i += 2
        elif tok.startswith("-"):
            i += 1
        else:
            return argv if tok in ("fetch", "report") else ["analytics", "fetch", *argv[1:]]
    return argv


def main(argv: list[str] | None = None) -> int:
    argv = _analytics_default(sys.argv[1:] if argv is None else list(argv))
    argv = [f"https://youtu.be/{a}" if _DASH_ID.match(a) else a for a in argv]
    args = _parser().parse_args(argv)
    global _PROFILE, _CHANNEL
    _PROFILE = getattr(args, "profile", None)
    _CHANNEL = getattr(args, "channel", None)
    _CTX.clear()
    try:
        return args.fn(args)
    finally:
        for ctx in {id(c): c for c in _CTX.values()}.values():
            if ctx is not None:
                ctx.store.close()
        _CTX.clear()


if __name__ == "__main__":
    raise SystemExit(main())

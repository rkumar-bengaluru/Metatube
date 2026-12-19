"""Walker's words for a run, from `walker publish --json` (Walker >= 2.7.0): find the `walker` command, ask it about
one run and read its answer. Anything unexpected refuses (`WalkerPublishError`, its message the refusal); nothing here
falls back to MetaTube's own drafts."""

import json
import os
import re
import shutil
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path

from metatube_helper.store.blobs import cache_dir
from metatube_helper.walker import load_source

MIN_VERSION = (2, 7, 0)
NEW_KEYS = ("words", "store", "problems_by")  # an answer without them is an older Walker
WORDS = ("ok", "none", "unreadable", "store_unread", "unsaved")
STDERR_LINES = 20
_VERSION = re.compile(r"^walker, version (\d+)\.(\d+)\.(\d+)$")


@dataclass(frozen=True)
class WalkerCli:
    path: str
    version: tuple[int, int, int]


@dataclass(frozen=True)
class Located:
    cli: WalkerCli | None
    note: str | None  # why not usable; None when usable

    def payload(self) -> dict:
        return {"usable": self.cli is not None,
                "version": ".".join(map(str, self.cli.version)) if self.cli else None,
                "note": self.note}


class WalkerPublishError(Exception):
    """A refusal: its message says why."""


class OlderWalker(Exception):
    """The answer lacks NEW_KEYS: a Walker from before them, treated as not usable."""


@dataclass(frozen=True)
class Cut:
    rel: str
    sha256: str


@dataclass(frozen=True)
class Words:
    run: str
    lang: str
    words: str  # "ok" | "none" | "unreadable" | "store_unread" | "unsaved"
    store_configured: bool
    store_read: bool
    cut: Cut | None
    video: dict | None  # {title, description, tags}
    shorts: dict[int, dict]  # number -> {rel, title, description, tags}
    playlist: dict | None  # {title, description}
    approved: dict  # words, final (final falls back to shorts)
    problems: list[str]
    problems_by: dict | None  # {"run", "video", "playlist", "shorts": {N: [...]}}; None only via fallback
    warnings: list[str]


_located: Located | None = None
_answers: dict[tuple[str, str, str], Words] = {}


def forget() -> None:
    """Forget what `locate` found and what `ask` was answered (as a new process would)."""
    global _located
    _located = None
    _answers.clear()


def _run(argv: list[str], timeout: float) -> tuple[int, str, str]:
    """(exit code, stdout, stderr) of `argv`, no shell, UTF-8 both ways. On timeout the child is killed with its tree
    (on Windows `walker.exe` starts a Python child that `kill()` alone leaves running)."""
    try:
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8",
                             errors="replace", env={**os.environ, "PYTHONIOENCODING": "utf-8"})
    except OSError as e:
        raise WalkerPublishError(f"walker could not be started: {e}") from e
    try:
        out, err = p.communicate(timeout=timeout)
    except subprocess.TimeoutExpired:
        if sys.platform == "win32":
            subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
        else:
            p.kill()
        p.communicate()
        raise WalkerPublishError(f"walker publish did not answer in {timeout:g} s") from None
    return p.returncode, out or "", err or ""


def locate(timeout: float = 30) -> Located:
    """The `walker` on the PATH, when it is >= 2.7.0; asked once per process."""
    global _located
    if _located is None:
        _located = _locate(timeout)
    return _located


def _locate(timeout: float) -> Located:
    path = shutil.which("walker")
    if path is None:
        return Located(None, "walker is not on the PATH")
    try:
        code, out, _ = _run([path, "--version"], timeout)
    except WalkerPublishError:
        return Located(None, f"walker --version ({path}) did not answer in {timeout:g} s")
    m = _VERSION.match(out.strip())
    if code != 0 or m is None:
        said = out.strip().splitlines()[-1] if out.strip() else f"nothing (exit {code})"
        return Located(None, f"walker --version ({path}) said {said!r}, not a version MetaTube can read; "
                             f"MetaTube needs walker >= {_text(MIN_VERSION)}")
    version = (int(m[1]), int(m[2]), int(m[3]))
    if version < MIN_VERSION:
        return Located(None, f"walker {_text(version)} ({path}) is older than {_text(MIN_VERSION)}, "
                             "which MetaTube needs to ask for a run's words")
    return Located(WalkerCli(path=path, version=version), None)


def _text(version: tuple[int, ...]) -> str:
    return ".".join(map(str, version))


def walker_args(source: Path, key) -> tuple[Path, Path]:
    """(REPO, the `--walker` folder) for `key` (a `store.keys.YtKey`) from the Walker source folder `source`."""
    source = Path(source).absolute()
    if not source.is_dir():
        raise WalkerPublishError(f"--source {source} does not exist on this machine")
    src = load_source(source)
    if src.kind == "series":
        if not key.series:
            raise WalkerPublishError(f"--source is series {src.series_name}; this video is not in a series")
        if src.series_name != key.series:
            raise WalkerPublishError(f"--source is series {src.series_name}; this video is series {key.series}")
        if key.episode not in src.episodes:
            raise WalkerPublishError(f"episode {key.episode} is not one of series {src.series_name}'s episodes "
                                     f"({', '.join(src.episodes) or 'none'})")
        folder = source / key.episode
    else:
        if key.series:
            raise WalkerPublishError(f"--source is a single walker; this video is series {key.series}")
        folder = source
    if not folder.is_dir():
        raise WalkerPublishError(f"{folder} does not exist on this machine: Walker needs the walker folder "
                                 "checked out here")
    return _repo(source, key.subject), folder


def _repo(source: Path, subject: str) -> Path:
    """The repo holding `source` when its name is the subject (Walker reads only the name), else an empty stand-in."""
    for p in (source, *source.parents):
        if p.name == ".walker":
            if os.path.normcase(p.parent.name) == os.path.normcase(subject):
                return p.parent
            break
    stand_in = cache_dir() / "walker-repo" / subject
    stand_in.mkdir(parents=True, exist_ok=True)
    return stand_in


def ask(cli: WalkerCli, *, source: Path, key, timeout: float) -> Words:
    """Walker's answer for `key`'s run, asked once per process per (walker folder, lang, run)."""
    repo, folder = walker_args(source, key)
    cache_key = (str(folder), key.lang, key.run_id)
    if cache_key in _answers:
        return _answers[cache_key]
    argv = [cli.path, "publish", str(repo), "--walker", str(folder), "--lang", key.lang, "--run", key.run_id, "--json"]
    code, out, err = _run(argv, timeout)
    if code != 0:
        what = {1: "was aborted", 2: "refused", 3: "hit a bug"}.get(code, f"failed (exit {code})")
        tail = "\n".join(err.strip().splitlines()[-STDERR_LINES:]) or "(nothing on stderr)"
        raise WalkerPublishError(f"walker publish {what}:\n{tail}")
    try:
        doc = json.loads(out)
    except ValueError:
        raise WalkerPublishError("walker publish --json: its output is not one JSON object") from None
    words = parse(doc, run=key.run_id, lang=key.lang)
    _answers[cache_key] = words
    return words


# parse


def _bad(path: str, what: str) -> WalkerPublishError:
    return WalkerPublishError(f"walker publish --json: `{path}` is not {what}")


def _str(d: dict, k: str, path: str) -> str:
    v = d.get(k)
    if not isinstance(v, str):
        raise _bad(f"{path}.{k}" if path else k, "text")
    return v


def _strs(v, path: str) -> list[str]:
    if not (isinstance(v, list) and all(isinstance(x, str) for x in v)):
        raise _bad(path, "a list of text")
    return list(v)


def _dict(v, path: str) -> dict:
    if not isinstance(v, dict):
        raise _bad(path, "an object")
    return v


def _flag(v, path: str, nullable: bool) -> bool | None:
    if isinstance(v, bool) or (nullable and v is None):
        return v
    raise _bad(path, "true, false or null" if nullable else "true or false")


def _int(v, path: str) -> int:
    if isinstance(v, bool) or not isinstance(v, int):
        raise _bad(path, "a whole number")
    return v


def _words_of(d: dict, path: str) -> dict:
    return {"title": _str(d, "title", path), "description": _str(d, "description", path),
            "tags": _strs(d.get("tags"), f"{path}.tags")}


def parse(doc: object, *, run: str, lang: str) -> Words:
    """`doc` (Walker's answer) read for the run `run` in `lang`; unknown keys are ignored, a known key of the wrong
    type refuses, an answer without NEW_KEYS is an `OlderWalker`."""
    if not isinstance(doc, dict):
        raise WalkerPublishError("walker publish --json: its output is not one JSON object")
    missing = [k for k in NEW_KEYS if k not in doc]
    if missing:
        raise OlderWalker(f"walker publish --json has no {', '.join(missing)}: a Walker from before 2.7.0's release")
    if doc.get("run") != run:
        raise WalkerPublishError(f"walker publish --json answered for run {doc.get('run')!r}; MetaTube asked for {run}")
    if doc.get("lang") != lang:
        raise WalkerPublishError(f"walker publish --json answered in {doc.get('lang')!r}; MetaTube asked for {lang}")
    if doc["words"] not in WORDS:
        raise _bad("words", "one of " + ", ".join(WORDS))
    store = _dict(doc["store"], "store")
    cut = None
    if doc.get("cut") is not None:
        c = _dict(doc["cut"], "cut")
        cut = Cut(rel=_str(c, "rel", "cut"), sha256=_str(c, "sha256", "cut"))
    video = _words_of(_dict(doc["video"], "video"), "video") if doc.get("video") is not None else None
    playlist = None
    if doc.get("playlist") is not None:
        p = _dict(doc["playlist"], "playlist")
        playlist = {"title": _str(p, "title", "playlist"), "description": _str(p, "description", "playlist")}
    items = doc.get("shorts", [])
    if not isinstance(items, list):
        raise _bad("shorts", "a list")
    shorts: dict[int, dict] = {}
    for i, s in enumerate(items):
        path = f"shorts[{i}]"
        s = _dict(s, path)
        n = _int(s.get("number"), f"{path}.number")
        if n in shorts:
            raise _bad(f"{path}.number", f"a new number ({n} is there twice)")
        shorts[n] = {"rel": _str(s, "rel", path), **_words_of(s, path)}
    approved = _dict(doc.get("approved"), "approved")
    final = approved["final"] if "final" in approved else approved.get("shorts")
    approved_out = {"words": _flag(approved.get("words"), "approved.words", True),
                    "final": _flag(final, "approved.final" if "final" in approved else "approved.shorts", True)}
    by = _dict(doc["problems_by"], "problems_by")
    by_shorts = _dict(by.get("shorts", {}), "problems_by.shorts")
    if not all(re.fullmatch(r"\d+", k) for k in by_shorts):
        raise _bad("problems_by.shorts", "keyed by Short numbers")
    problems_by = {k: _strs(by.get(k, []), f"problems_by.{k}") for k in ("run", "video", "playlist")}
    problems_by["shorts"] = {int(k): _strs(v, f"problems_by.shorts.{k}") for k, v in by_shorts.items()}
    return Words(
        run=run,
        lang=lang,
        words=doc["words"],
        store_configured=bool(_flag(store.get("configured"), "store.configured", False)),
        store_read=bool(_flag(store.get("read"), "store.read", False)),
        cut=cut,
        video=video,
        shorts=shorts,
        playlist=playlist,
        approved=approved_out,
        problems=_strs(doc.get("problems", []), "problems"),
        problems_by=problems_by,
        warnings=_strs(doc.get("warnings", []), "warnings"),
    )

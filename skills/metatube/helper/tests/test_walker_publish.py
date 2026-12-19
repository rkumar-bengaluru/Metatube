"""walker_publish: finding `walker`, asking `walker publish --json` and reading its answer (a fake `walker` first on
the PATH, from conftest's `fake_walker`)."""

import json
import os
import shutil
import sys
import time
from dataclasses import replace
from pathlib import Path

import pytest
from conftest import walker_doc, without_walker

from metatube_helper import walker_publish as wp
from metatube_helper.store.keys import YtKey

RUN = "20261218-101500"
SERIES_YAML = (
    "format: walker/0.2\n"
    "series: {name: s1, title: \"AEVIS in practice\"}\n"
    "episodes: [ep1, ep2]\n"
    "project: {name: AEVIS}\n"
)


def _write(p: Path, text: str = "") -> Path:
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8", newline="\n")
    return p


def _series(root: Path, *, episodes=("ep1", "ep2")) -> Path:
    _write(root / "series.yaml", SERIES_YAML)
    for ep in episodes:
        _write(root / ep / "walker.yaml", "format: walker/0.2\n")
    return root


def _key(subject="AEVIS", series="s1", episode="ep1", lang="en", run=RUN, short=None) -> YtKey:
    return YtKey(subject=subject, series=series, episode=episode, lang=lang, run_id=run, short_number=short)


def _calls(bin_dir: Path) -> list[list[str]]:
    path = bin_dir / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]


def _ask(tmp_path, key=None, timeout=60.0):
    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1")
    located = wp.locate()
    assert located.cli is not None, located.note
    return wp.ask(located.cli, source=source, key=key or _key(), timeout=timeout), source


# locate


def test_locate_not_on_path(tmp_path, monkeypatch, fake_walker):
    empty = tmp_path / "empty"
    empty.mkdir()
    monkeypatch.setenv("PATH", str(empty))
    loc = wp.locate()
    assert loc.cli is None
    assert loc.note == "walker is not on the PATH"
    assert loc.payload() == {"usable": False, "version": None, "note": "walker is not on the PATH"}


def test_locate_old_version(fake_walker):
    fake_walker(version="2.6.1")
    loc = wp.locate()
    assert loc.cli is None
    assert "2.6.1" in loc.note and "2.7.0" in loc.note
    assert loc.payload()["usable"] is False


@pytest.mark.parametrize("version", ["2.7.0rc1", "2.7.0a2", "2.7.0b1", "2.7.0.dev3", "2.6.9+g1a2b"])
def test_locate_pre_release_of_2_7_0_is_older(fake_walker, version):
    fake_walker(version=version)
    loc = wp.locate()
    assert loc.cli is None
    assert version in loc.note and "older than 2.7.0" in loc.note


def test_locate_unreadable_version(fake_walker):
    fake_walker(version="dev")
    loc = wp.locate()
    assert loc.cli is None
    assert loc.note


@pytest.mark.parametrize(("version", "want"), [("2.7.0", (2, 7, 0)), ("2.10.0", (2, 10, 0)), ("3.0.1", (3, 0, 1)),
                                               ("2.7.1rc1", (2, 7, 1)), ("2.7.0+g1a2b", (2, 7, 0)),
                                               ("2.8.0.dev3", (2, 8, 0)), ("2.7.0.post1", (2, 7, 0))])
def test_locate_ok(fake_walker, version, want):
    fake_walker(version=version)
    loc = wp.locate()
    assert loc.cli is not None, loc.note
    assert loc.cli.version == want
    assert loc.note is None
    assert loc.payload() == {"usable": True, "version": version, "note": None}


def test_locate_cached(fake_walker, monkeypatch):
    fake_walker()
    first = wp.locate()
    monkeypatch.setenv("PATH", "")
    assert wp.locate() is first


# walker_args


def test_args_series_real_repo(tmp_path):
    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1")
    repo, folder = wp.walker_args(source, _key())
    assert repo == tmp_path / "AEVIS"
    assert folder == source / "ep1"


def test_args_repo_name_in_another_case_uses_stand_in(tmp_path):
    # Walker reads only the repo's folder name: a folder `aevis` would make it look for subject `aevis` (on Windows
    # too), so only an exact name passes the real repo; the stand-in carries the exact subject.
    source = _series(tmp_path / "aevis" / ".walker" / "series" / "s1")
    repo, _ = wp.walker_args(source, _key(subject="AEVIS"))
    assert repo == Path(os.environ["METATUBE_CACHE"]) / "walker-repo" / "AEVIS"


def test_args_series_stand_in(tmp_path):
    source = _series(tmp_path / "Walker" / "examples" / "aevis" / "series")
    repo, folder = wp.walker_args(source, _key())
    assert repo == Path(os.environ["METATUBE_CACHE"]) / "walker-repo" / "AEVIS"
    assert repo.is_dir() and not any(repo.iterdir())
    assert folder == source / "ep1"


def test_args_other_repo_name_uses_stand_in(tmp_path):
    source = _series(tmp_path / "Other" / ".walker" / "series" / "s1")
    repo, _ = wp.walker_args(source, _key())
    assert repo == Path(os.environ["METATUBE_CACHE"]) / "walker-repo" / "AEVIS"


def test_args_wrong_series_refused(tmp_path):
    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1")
    with pytest.raises(wp.WalkerPublishError, match="--source is series s1; this video is series s2"):
        wp.walker_args(source, _key(series="s2"))


def test_args_unknown_episode_refused(tmp_path):
    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1")
    with pytest.raises(wp.WalkerPublishError, match="ep9"):
        wp.walker_args(source, _key(episode="ep9"))


def test_args_missing_folder_refused(tmp_path):
    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1", episodes=("ep1",))
    with pytest.raises(wp.WalkerPublishError, match="does not exist"):
        wp.walker_args(source, _key(episode="ep2"))


def test_args_single_walker(tmp_path):
    source = tmp_path / "AEVIS" / ".walker"
    _write(source / "walker.yaml", "format: walker/0.2\nproject: {name: AEVIS}\n")
    repo, folder = wp.walker_args(source, _key(series="", episode=""))
    assert repo == tmp_path / "AEVIS"
    assert folder == source


def test_args_single_walker_for_series_key_refused(tmp_path):
    source = tmp_path / "AEVIS" / ".walker"
    _write(source / "walker.yaml", "format: walker/0.2\nproject: {name: AEVIS}\n")
    with pytest.raises(wp.WalkerPublishError, match="series s1"):
        wp.walker_args(source, _key())


def test_args_series_for_single_key_refused(tmp_path):
    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1")
    with pytest.raises(wp.WalkerPublishError, match="--source is series s1"):
        wp.walker_args(source, _key(series="", episode=""))


# ask


def test_ask_argv(tmp_path, fake_walker):
    bin_dir = fake_walker()
    words, source = _ask(tmp_path)
    assert words.words == "ok"
    assert _calls(bin_dir) == [["publish", str(tmp_path / "AEVIS"), "--walker", str(source / "ep1"), "--lang", "en",
                                "--run", RUN, "--json"]]


def test_ask_parses_the_answer(tmp_path, fake_walker):
    fake_walker()
    words, _ = _ask(tmp_path)
    assert words.run == RUN and words.lang == "en"
    assert words.store_configured is True and words.store_read is True
    assert words.cut == wp.Cut(rel="video/aevis-cinematic.mp4", sha256="a" * 64)
    assert words.video == {"title": "AEVIS in five minutes", "description": "What AEVIS does.",
                           "tags": ["aevis", "demo"]}
    assert sorted(words.shorts) == [1, 2]
    assert words.shorts[2] == {"rel": "video/shorts/aevis-short-2.mp4", "title": "Short two", "description": "Two.",
                               "tags": ["aevis"]}
    assert words.playlist == {"title": "AEVIS in practice", "description": "The series."}
    assert words.approved == {"words": True, "final": True}
    assert words.problems == [] and words.warnings == []
    assert words.problems_by == {"run": [], "video": [], "playlist": [], "shorts": {1: [], 2: []}}


def test_ask_timeout_kills_tree(tmp_path, fake_walker, monkeypatch):
    fake_walker(sleep=30)
    killed = []
    real_run = wp.subprocess.run

    def spy(argv, *args, **kwargs):
        if isinstance(argv, list) and argv and argv[0] == "taskkill":
            killed.append(argv)
        return real_run(argv, *args, **kwargs)

    source = _series(tmp_path / "AEVIS" / ".walker" / "series" / "s1")
    located = wp.locate()
    assert located.cli is not None, located.note
    monkeypatch.setattr(wp.subprocess, "run", spy)
    started = time.monotonic()
    with pytest.raises(wp.WalkerPublishError, match="did not answer in 1 s"):
        wp.ask(located.cli, source=source, key=_key(), timeout=1)
    assert time.monotonic() - started < 10
    if sys.platform == "win32":
        assert killed and killed[0][:4] == ["taskkill", "/F", "/T", "/PID"]


def test_ask_exit_1_abort(tmp_path, fake_walker):
    fake_walker(code=1, stderr="Aborted!\n", doc="")
    with pytest.raises(wp.WalkerPublishError, match="Aborted!"):
        _ask(tmp_path)


def test_ask_exit_2_quotes_stderr(tmp_path, fake_walker):
    lines = "".join(f"line {i}\n" for i in range(30)) + "Error: the store is not configured\n"
    fake_walker(code=2, stderr=lines, doc="")
    with pytest.raises(wp.WalkerPublishError) as e:
        _ask(tmp_path)
    assert "the store is not configured" in str(e.value)
    assert "line 0\n" not in str(e.value)  # only the last 20 lines


def test_ask_unknown_run(tmp_path, fake_walker):
    fake_walker(code=2, doc="", stderr="Error: composing what ep1 publishes: expected a render in en\n")
    with pytest.raises(wp.WalkerPublishError, match="a render in en"):
        _ask(tmp_path)


def test_ask_exit_3_bug(tmp_path, fake_walker):
    fake_walker(code=3, doc="", stderr="Doing: running walker (KeyError: x)\nLog: C:/x/log.txt\n")
    with pytest.raises(wp.WalkerPublishError, match="log.txt"):
        _ask(tmp_path)


def test_ask_not_json(tmp_path, fake_walker):
    fake_walker(doc="Composing...\nnot json")
    with pytest.raises(wp.WalkerPublishError, match="not one JSON object"):
        _ask(tmp_path)


def test_ask_json_not_an_object(tmp_path, fake_walker):
    fake_walker(doc=[1, 2])
    with pytest.raises(wp.WalkerPublishError, match="not one JSON object"):
        _ask(tmp_path)


def test_ask_wrong_run_refused(tmp_path, fake_walker):
    fake_walker(doc=walker_doc(run="20261217-090000"))
    with pytest.raises(wp.WalkerPublishError, match="20261217-090000"):
        _ask(tmp_path)


def test_ask_wrong_lang_refused(tmp_path, fake_walker):
    fake_walker(doc=walker_doc(lang="hi"))
    with pytest.raises(wp.WalkerPublishError, match="hi"):
        _ask(tmp_path)


def test_answer_without_new_keys_is_older(tmp_path, fake_walker):
    doc = walker_doc()
    del doc["problems_by"]
    fake_walker(doc=doc)
    with pytest.raises(wp.OlderWalker):
        _ask(tmp_path)


@pytest.mark.parametrize("missing", wp.NEW_KEYS)
def test_parse_each_new_key_missing_is_older(missing):
    doc = walker_doc()
    del doc[missing]
    with pytest.raises(wp.OlderWalker):
        wp.parse(doc, run=RUN, lang="en")


def test_ask_cached_once(tmp_path, fake_walker):
    bin_dir = fake_walker()
    first, source = _ask(tmp_path)
    again = wp.ask(wp.locate().cli, source=source, key=_key(), timeout=60)
    assert again == first
    assert len(_calls(bin_dir)) == 1


def test_ask_utf8(tmp_path, fake_walker):
    title = "एआई एजेंट: पाँच मिनट में"
    fake_walker(doc=walker_doc(video={"title": title, "description": "हिंदी में", "tags": ["एआई"]}))
    words, _ = _ask(tmp_path)
    assert words.video["title"] == title
    assert words.video["tags"] == ["एआई"]


def test_run_passes_utf8_to_the_child():
    code, out, _ = wp._run([sys.executable, "-c", "import os; print(os.environ['PYTHONIOENCODING'])"], 30)
    assert (code, out.strip()) == (0, "utf-8")


# parse


def _broken(path: str):
    doc = walker_doc()
    if path == "video.tags":
        doc["video"]["tags"] = "aevis, demo"
    elif path == "cut.sha256":
        del doc["cut"]["sha256"]
    elif path == "shorts[0].number":
        doc["shorts"][0]["number"] = "1"
    elif path == "words":
        doc["words"] = "maybe"
    elif path == "store.read":
        doc["store"]["read"] = "yes"
    elif path == "approved.words":
        doc["approved"]["words"] = "yes"
    elif path == "problems_by.shorts":
        doc["problems_by"]["shorts"] = {"one": []}
    elif path == "problems":
        doc["problems"] = "none"
    return doc


@pytest.mark.parametrize("path", ["video.tags", "cut.sha256", "shorts[0].number", "words", "store.read",
                                  "approved.words", "problems_by.shorts", "problems"])
def test_parse_type_errors(path):
    with pytest.raises(wp.WalkerPublishError) as e:
        wp.parse(_broken(path), run=RUN, lang="en")
    assert str(e.value).startswith(f"walker publish --json: `{path}`")


@pytest.mark.parametrize("value", ["ok", "none", "unreadable", "store_unread", "unsaved"])
def test_parse_words_values_accepted(value):
    assert wp.parse(walker_doc(words=value), run=RUN, lang="en").words == value


def test_parse_unknown_keys_ignored():
    doc = walker_doc(future={"anything": 1})
    doc["video"]["thumbnail"] = "x.png"
    doc["shorts"][0]["extra"] = True
    words = wp.parse(doc, run=RUN, lang="en")
    assert words.video == {"title": "AEVIS in five minutes", "description": "What AEVIS does.",
                           "tags": ["aevis", "demo"]}
    assert "extra" not in words.shorts[1]


def test_parse_final_falls_back_to_shorts():
    words = wp.parse(walker_doc(approved={"words": True, "shorts": False}), run=RUN, lang="en")
    assert words.approved == {"words": True, "final": False}
    words = wp.parse(walker_doc(approved={"words": None, "final": None, "shorts": None}), run=RUN, lang="en")
    assert words.approved == {"words": None, "final": None}


def test_parse_absent_and_null_parts():
    doc = walker_doc(cut=None, words="none", shorts=[])
    del doc["video"], doc["playlist"]
    words = wp.parse(doc, run=RUN, lang="en")
    assert words.cut is None and words.video is None and words.playlist is None and words.shorts == {}


def test_parse_problems_by_short_numbers_are_ints():
    doc = walker_doc(problems=["Short 2 has no words"],
                     problems_by={"run": [], "video": [], "playlist": [],
                                  "shorts": {"1": [], "2": ["Short 2 has no words"]}})
    words = wp.parse(doc, run=RUN, lang="en")
    assert words.problems_by["shorts"] == {1: [], 2: ["Short 2 has no words"]}


def test_parse_approved_without_final_or_shorts_refuses():
    with pytest.raises(wp.WalkerPublishError, match="`approved.final`"):
        wp.parse(walker_doc(approved={"words": True}), run=RUN, lang="en")


# review notes on ask, locate and _run


def test_ask_caches_failures(tmp_path, fake_walker):
    bin_dir = fake_walker(code=2, doc="", stderr="Error: the store timed out\n")
    with pytest.raises(wp.WalkerPublishError, match="timed out"):
        _ask(tmp_path)
    source = tmp_path / "AEVIS" / ".walker" / "series" / "s1"
    with pytest.raises(wp.WalkerPublishError, match="timed out"):
        wp.ask(wp.locate().cli, source=source, key=_key(), timeout=60)
    assert len(_calls(bin_dir)) == 1


def test_ask_caches_older_walker(tmp_path, fake_walker):
    doc = walker_doc()
    del doc["words"]
    bin_dir = fake_walker(doc=doc)
    with pytest.raises(wp.OlderWalker):
        _ask(tmp_path)
    source = tmp_path / "AEVIS" / ".walker" / "series" / "s1"
    with pytest.raises(wp.OlderWalker):
        wp.ask(wp.locate().cli, source=source, key=_key(), timeout=60)
    assert len(_calls(bin_dir)) == 1


def test_locate_note_keeps_a_start_error(monkeypatch):
    monkeypatch.setattr(wp.shutil, "which", lambda name: "C:/nowhere/walker.exe")

    def broken(argv, timeout):
        raise wp.WalkerPublishError("walker could not be started: [WinError 2] not found")

    monkeypatch.setattr(wp, "_run", broken)
    wp.forget()
    try:
        note = wp.locate().note
    finally:
        wp.forget()
    assert "could not be started" in note
    assert "did not answer" not in note


def test_locate_note_on_timeout(monkeypatch):
    monkeypatch.setattr(wp.shutil, "which", lambda name: "C:/nowhere/walker.exe")

    def slow(argv, timeout):
        raise wp._Timeout(f"walker publish did not answer in {timeout:g} s")

    monkeypatch.setattr(wp, "_run", slow)
    wp.forget()
    try:
        note = wp.locate(timeout=30).note
    finally:
        wp.forget()
    assert note == "walker --version (C:/nowhere/walker.exe) did not answer in 30 s"


def test_run_timeout_second_communicate_bounded(monkeypatch):
    calls = []

    class Stuck:
        pid = 1
        returncode = None

        def communicate(self, timeout=None):
            calls.append(timeout)
            raise wp.subprocess.TimeoutExpired("walker", timeout)

        def kill(self):
            pass

    monkeypatch.setattr(wp.subprocess, "Popen", lambda *a, **k: Stuck())
    monkeypatch.setattr(wp.subprocess, "run", lambda *a, **k: None)
    with pytest.raises(wp.WalkerPublishError, match="did not answer in 1 s"):
        wp._run(["walker"], 1)
    assert calls == [1, 10]


def test_ask_exit_3_quotes_only_the_log_line(tmp_path, fake_walker):
    stderr = ("Doing: running walker (OperationalError: password authentication failed for user \"walker\")\n"
              "Expected: no error: this is a Walker bug\n"
              "Next: report it with the log below\n"
              "Log: C:/Users/x/.walker/logs/walker.log\n")
    fake_walker(code=3, doc="", stderr=stderr)
    with pytest.raises(wp.WalkerPublishError) as e:
        _ask(tmp_path)
    assert "Log: C:/Users/x/.walker/logs/walker.log" in str(e.value)
    assert "password" not in str(e.value) and "OperationalError" not in str(e.value)


# choose_path (spec 4.4)


def _words(**over) -> wp.Words:
    return wp.parse(walker_doc(**over), run=RUN, lang="en")


def test_path_ok_store_read_is_walker():
    assert wp.choose_path(_words(), store_mode=True) == "walker"


def test_path_none_store_read_is_today():
    w = _words(words="none", video=None, shorts=[], problems=["no publish.yaml for en"],
               problems_by={"run": [], "video": ["no publish.yaml for en"], "playlist": [], "shorts": {}})
    assert wp.choose_path(w, store_mode=True) == "today"


def test_path_none_gated_series_is_today():
    w = _words(words="none", video=None, approved={"words": False, "final": False})
    assert wp.choose_path(w, store_mode=True) == "today"


def test_store_unread_refuses():
    w = _words(store={"configured": True, "read": False})
    with pytest.raises(wp.WalkerPublishError, match="Walker could not read the shared store: walker store status"):
        wp.choose_path(w, store_mode=True)


def test_store_not_configured_refuses_in_store_mode():
    w = _words(store={"configured": False, "read": False})
    with pytest.raises(wp.WalkerPublishError, match="Walker could not read the shared store"):
        wp.choose_path(w, store_mode=True)


@pytest.mark.parametrize("store_mode", [True, False])
def test_unreadable_words_refuses(store_mode):
    w = _words(words="unreadable", problems=["publish/en/publish.yaml: line 3: bad indent"])
    with pytest.raises(wp.WalkerPublishError) as e:
        wp.choose_path(w, store_mode=store_mode)
    assert str(e.value) == "Walker's words cannot be read (unreadable): publish/en/publish.yaml: line 3: bad indent"


@pytest.mark.parametrize("store_mode", [True, False])
def test_store_unread_words_refuses(store_mode):
    w = _words(words="store_unread", store={"configured": True, "read": store_mode},
               problems=["the store was not read"])
    with pytest.raises(wp.WalkerPublishError, match=r"cannot be read \(store_unread\)"):
        wp.choose_path(w, store_mode=store_mode)


@pytest.mark.parametrize("store_mode", [True, False])
def test_unsaved_words_refuses(store_mode):
    w = _words(words="unsaved", problems=["publish.yaml is not in the saved record"])
    with pytest.raises(wp.WalkerPublishError, match=r"cannot be read \(unsaved\): publish.yaml is not in the saved"):
        wp.choose_path(w, store_mode=store_mode)


def test_file_mode_without_store_goes_on():
    no_store = {"configured": False, "read": False}
    assert wp.choose_path(_words(store=no_store, words="none", video=None), store_mode=False) == "today"
    assert wp.choose_path(_words(store=no_store), store_mode=False) == "today"  # words ok: warn, today's path


# refusal (spec 5)


def _by(run=(), video=(), playlist=(), shorts=None) -> dict:
    shorts = {"1": [], "2": []} if shorts is None else shorts
    problems = [*run, *video, *playlist, *(p for v in shorts.values() for p in v)]
    return {"problems": problems,
            "problems_by": {"run": list(run), "video": list(video), "playlist": list(playlist), "shorts": shorts}}


def test_run_problem_blocks_video_and_shorts():
    w = _words(**_by(run=["the run is not saved"]))
    for item in ("video", 1, 2, "playlist"):
        assert "the run is not saved" in wp.refusal(w, item, store_mode=True)
    assert wp.refusal(w, "video", store_mode=True) == "not publishable: the run is not saved"


def test_video_problem_blocks_only_video():
    w = _words(**_by(video=["title: YouTube rejects '<' and '>'", "description: too long"]))
    assert wp.refusal(w, "video", store_mode=True) == ("not publishable: title: YouTube rejects '<' and '>'\n"
                                      "not publishable: description: too long")
    assert wp.refusal(w, 1, store_mode=True) is None and wp.refusal(w, 2, store_mode=True) is None and wp.refusal(w, "playlist", store_mode=True) is None


def test_playlist_problem_blocks_only_playlist():
    w = _words(**_by(playlist=["the series has no description"]))
    assert wp.refusal(w, "playlist", store_mode=True) == "the playlist's words are not ready: the series has no description"
    assert wp.refusal(w, "video", store_mode=True) is None and wp.refusal(w, 1, store_mode=True) is None


def test_short_problem_blocks_only_that_short():
    w = _words(**_by(shorts={"1": [], "2": ["Short 2 has no title"]}))
    assert wp.refusal(w, 2, store_mode=True) == "not publishable: Short 2 has no title"
    assert wp.refusal(w, 1, store_mode=True) is None and wp.refusal(w, "video", store_mode=True) is None
    assert wp.item_problems(w, 2) == ["Short 2 has no title"]


def test_fallback_short_prefix_without_problems_by():
    w = replace(_words(problems=["Short 2 has no title", "Short 12: too long", "the run is not saved"]),
                problems_by=None)
    assert wp.item_problems(w, 2) == ["the run is not saved", "Short 2 has no title"]
    assert wp.item_problems(w, 12) == ["the run is not saved", "Short 12: too long"]
    assert wp.item_problems(w, 1) == ["the run is not saved"]
    assert wp.item_problems(w, "video") == ["the run is not saved"]
    assert wp.item_problems(w, "playlist") == ["the run is not saved"]


def test_words_false_refuses_video_not_shorts():
    w = _words(approved={"words": False, "final": True})
    assert wp.refusal(w, "video", store_mode=True) == "the words (publish/en) are not approved: approve them in Walker Studio"
    assert wp.refusal(w, 1, store_mode=True) is None


def test_final_false_refuses_video_and_shorts():
    w = _words(approved={"words": True, "final": False})
    assert wp.refusal(w, "video", store_mode=True) == "this run is not the approved final (final/en): approve it in Walker Studio"
    assert wp.refusal(w, 2, store_mode=True) == "the Shorts are approved with the final (final/en), which is not approved"


def test_null_approvals_pass_when_store_read():
    w = _words(approved={"words": None, "final": None})
    assert wp.refusal(w, "video", store_mode=True) is None and wp.refusal(w, 1, store_mode=True) is None
    no_store = _words(approved={"words": None, "final": None}, store={"configured": False, "read": False})
    assert wp.refusal(no_store, "video", store_mode=False) is None  # file mode, no store


def test_null_approvals_refused_when_store_unread():
    w = _words(approved={"words": None, "final": None}, store={"configured": True, "read": False})
    for item in ("video", 1, "playlist"):
        assert wp.refusal(w, item, store_mode=True).startswith("Walker could not read the shared store")


def test_no_cut_refuses_video():
    w = _words(cut=None)
    assert wp.refusal(w, "video", store_mode=True) == ("the cut (none) does not match Walker's record: "
                                      f"walker fetch --run {RUN}, then try again")
    assert wp.refusal(w, 1, store_mode=True) is None


def test_short_without_entry_refused():
    w = _words()
    assert wp.refusal(w, 3, store_mode=True) == "Walker has no words for Short 3"
    assert wp.item_words(w, 3) is None


def test_no_playlist_refused():
    doc = walker_doc()
    del doc["playlist"]
    w = wp.parse(doc, run=RUN, lang="en")
    assert wp.refusal(w, "playlist", store_mode=True) == "the playlist's words are not ready: Walker gave no playlist"
    assert wp.item_words(w, "playlist") is None


def test_warnings_never_refuse():
    w = _words(warnings=["the title is 80 characters", "Short 1 has 5 tags"])
    for item in ("video", 1, 2, "playlist"):
        assert wp.refusal(w, item, store_mode=True) is None


def test_unreadable_words_refuse_every_item():
    w = _words(words="unsaved", problems=[])
    for item in ("video", 1, "playlist"):
        assert wp.refusal(w, item, store_mode=True) == "Walker's words cannot be read (unsaved): Walker gave no reason"


def test_item_words():
    w = _words()
    assert wp.item_words(w, "video") == {"title": "AEVIS in five minutes", "description": "What AEVIS does.",
                                         "tags": ["aevis", "demo"]}
    assert wp.item_words(w, 2) == {"title": "Short two", "description": "Two.", "tags": ["aevis"]}
    assert wp.item_words(w, "playlist") == {"title": "AEVIS in practice", "description": "The series."}


# build_sidecar, unchanged

WORDS_EN = {"title": "AEVIS in five minutes", "description": "What AEVIS does.",
            "tags": ["aevis", "demo", "ai agents", "evaluation", "open source", "python", "llm", "testing"]}
DEFAULTS = {"privacy": "public", "category_id": "28", "default_language": "en", "default_audio_language": "en",
            "made_for_kids": False}


def test_sidecar_defaults_from_config():
    s = wp.build_sidecar(WORDS_EN, lang="en", row=None, defaults=DEFAULTS)
    assert s == {"title": WORDS_EN["title"], "description": WORDS_EN["description"], "privacy": "public",
                 "tags": WORDS_EN["tags"], "category_id": "28", "default_language": "en",
                 "default_audio_language": "en", "made_for_kids": False}
    assert list(s) == ["title", "description", "privacy", "tags", "category_id", "default_language",
                       "default_audio_language", "made_for_kids"]
    assert s["tags"] is not WORDS_EN["tags"]


def test_sidecar_settings_from_draft_row():
    row = {"title": "MetaTube's draft", "description": "old", "tags": ["old"], "privacy": "unlisted",
           "category_id": "27", "made_for_kids": True, "publish_at": "2099-01-01T10:00:00+05:30",
           "default_language": "fr"}
    s = wp.build_sidecar(WORDS_EN, lang="en", row=row, defaults=DEFAULTS)
    assert s["title"] == WORDS_EN["title"] and s["description"] == WORDS_EN["description"]
    assert s["tags"] == WORDS_EN["tags"]
    assert (s["privacy"], s["category_id"], s["made_for_kids"]) == ("unlisted", "27", True)
    assert s["publish_at"] == "2099-01-01T10:00:00+05:30"
    assert s["default_language"] == "en"  # from the key's language, never the row
    assert list(s)[:4] == ["title", "description", "privacy", "publish_at"]


def test_sidecar_flags_override():
    row = {"privacy": "unlisted", "category_id": "27", "publish_at": "2099-01-01T10:00:00+05:30"}
    s = wp.build_sidecar(WORDS_EN, lang="en", row=row, defaults=DEFAULTS, privacy="private",
                         publish_at="2099-02-02T09:00:00+00:00")
    assert s["privacy"] == "private"
    assert s["publish_at"] == "2099-02-02T09:00:00+00:00"
    assert s["category_id"] == "27"


def test_sidecar_hindi_and_chinese_codes():
    hi = wp.build_sidecar(WORDS_EN, lang="hi", row=None, defaults=DEFAULTS)
    assert (hi["default_language"], hi["default_audio_language"]) == ("hi", "hi")
    zh = wp.build_sidecar(WORDS_EN, lang="zh", row=None, defaults=DEFAULTS)
    assert (zh["default_language"], zh["default_audio_language"]) == ("zh-Hans", "zh-Hans")


def test_sidecar_lints_clean():
    from metatube_helper.schema import lint

    result = lint(wp.build_sidecar(WORDS_EN, lang="en", row=None, defaults=DEFAULTS))
    assert result.ok and result.warnings == []
    row = {"privacy": "private", "publish_at": "2099-01-01T10:00:00+05:30", "category_id": "28"}
    assert lint(wp.build_sidecar(WORDS_EN, lang="hi", row=row, defaults=DEFAULTS)).ok


def test_unchanged_none_last_is_false():
    assert wp.unchanged(WORDS_EN, None) is False


def test_unchanged_same():
    sidecar = wp.build_sidecar(WORDS_EN, lang="en", row=None, defaults=DEFAULTS)
    assert wp.unchanged(sidecar, dict(WORDS_EN)) is True
    assert wp.unchanged(sidecar, {**WORDS_EN, "description": "edited"}) is False


def test_unchanged_tags_order_matters():
    last = {**WORDS_EN, "tags": list(reversed(WORDS_EN["tags"]))}
    assert wp.unchanged(WORDS_EN, last) is False


def test_store_not_configured_refuses_short_in_store_mode():
    w = _words(store={"configured": False, "read": False})
    assert wp.refusal(w, 1, store_mode=True) == wp.STORE_UNREAD
    assert wp.refusal(w, 1, store_mode=False) is None


def test_store_unread_refuses_in_file_mode_too():
    w = _words(store={"configured": True, "read": False})
    assert wp.refusal(w, "video", store_mode=False) == wp.STORE_UNREAD


def test_sidecar_drops_a_past_publish_at_from_the_row():
    from metatube_helper.schema import lint

    row = {"privacy": "private", "category_id": "28", "publish_at": "2020-01-01T10:00:00+05:30"}
    s = wp.build_sidecar(WORDS_EN, lang="en", row=row, defaults=DEFAULTS)
    assert "publish_at" not in s
    assert lint(s).ok
    naive = wp.build_sidecar(WORDS_EN, lang="en", row={**row, "publish_at": "2099-01-01T10:00:00"}, defaults=DEFAULTS)
    assert "publish_at" not in naive


def test_sidecar_keeps_a_past_publish_at_flag_for_lint():
    from metatube_helper.schema import lint

    s = wp.build_sidecar(WORDS_EN, lang="en", row=None, defaults=DEFAULTS, publish_at="2020-01-01T10:00:00+00:00")
    assert s["publish_at"] == "2020-01-01T10:00:00+00:00"
    assert not lint(s).ok


def test_ask_cached_failure_does_not_mask_another_run(tmp_path, fake_walker):
    fake_walker(code=2, doc="", stderr="Error: no such run\n")
    with pytest.raises(wp.WalkerPublishError, match="no such run"):
        _ask(tmp_path, key=_key(run="20261217-090000"))
    source = tmp_path / "AEVIS" / ".walker" / "series" / "s1"
    fake_walker(doc=walker_doc())  # forgets the caches: put run A's failure back
    wp._answers[(str(source / "ep1"), "en", "20261217-090000")] = wp.WalkerPublishError("Error: no such run")
    words = wp.ask(wp.locate().cli, source=source, key=_key(), timeout=60)
    assert words.run == RUN
    with pytest.raises(wp.WalkerPublishError, match="no such run"):
        wp.ask(wp.locate().cli, source=source, key=_key(run="20261217-090000"), timeout=60)


def test_cached_failure_raised_as_a_copy(tmp_path, fake_walker):
    fake_walker(code=2, doc="", stderr="Error: the store timed out\n")
    with pytest.raises(wp.WalkerPublishError) as first:
        _ask(tmp_path)
    source = tmp_path / "AEVIS" / ".walker" / "series" / "s1"
    with pytest.raises(wp.WalkerPublishError) as again:
        wp.ask(wp.locate().cli, source=source, key=_key(), timeout=60)
    assert again.value is not first.value and str(again.value) == str(first.value)


def test_ask_exit_3_quotes_the_last_log_line(tmp_path, fake_walker):
    fake_walker(code=3, doc="", stderr="Log: C:/old.log\nDoing: x\nLog: C:/x/walker.log\n")
    with pytest.raises(wp.WalkerPublishError) as e:
        _ask(tmp_path)
    assert "C:/x/walker.log" in str(e.value) and "C:/old.log" not in str(e.value)


def test_tests_never_see_a_real_walker(tmp_path):
    """The autouse `no_real_walker` leaves out every PATH folder holding a `walker`; nothing else is left out."""
    real, other = tmp_path / "real-bin", tmp_path / "other-bin"
    real.mkdir()
    other.mkdir()
    (real / ("walker.exe" if sys.platform == "win32" else "walker")).write_bytes(b"")
    if sys.platform != "win32":
        (real / "walker").chmod(0o755)
    assert shutil.which("walker", path=str(real)) is not None  # it looks real
    assert without_walker(os.pathsep.join([str(real), str(other)])) == str(other)
    assert shutil.which("walker") is None  # the machine's own (if any) is hidden from this test
    assert wp.locate().payload() == {"usable": False, "version": None, "note": "walker is not on the PATH"}

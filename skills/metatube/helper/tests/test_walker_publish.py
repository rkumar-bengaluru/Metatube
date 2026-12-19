"""walker_publish: finding `walker`, asking `walker publish --json` and reading its answer (a fake `walker` first on
the PATH, from conftest's `fake_walker`)."""

import json
import os
import sys
import time
from pathlib import Path

import pytest
from conftest import walker_doc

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


def test_locate_unreadable_version(fake_walker):
    fake_walker(version="dev")
    loc = wp.locate()
    assert loc.cli is None
    assert loc.note


@pytest.mark.parametrize(("version", "want"), [("2.7.0", (2, 7, 0)), ("2.10.0", (2, 10, 0)), ("3.0.1", (3, 0, 1))])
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


@pytest.mark.skipif(sys.platform != "win32", reason="repo names compare case-insensitively only on Windows")
def test_args_repo_name_case_insensitive_on_windows(tmp_path):
    source = _series(tmp_path / "aevis" / ".walker" / "series" / "s1")
    repo, _ = wp.walker_args(source, _key(subject="AEVIS"))
    assert repo == tmp_path / "aevis"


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
    fake_walker(code=3, doc="", stderr="Walker hit a bug; the log is at C:/x/log.txt\n")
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

"""Walker's per-language layout: `video/<lang>/<run>/` beside the old flat `video/<run>/` (English)."""

import pytest
from test_cli import SIDECAR, run, write

from metatube_helper import cli
from metatube_helper.manifest import EpisodeRecord, Manifest, PlaylistRecord, load_manifest, save_manifest
from metatube_helper.walker import find_runs, run_folders


@pytest.fixture(autouse=True)
def isolated_config(tmp_path, monkeypatch):
    monkeypatch.setenv("METATUBE_CONFIG", str(tmp_path / "cfg" / "config.yaml"))


def write_p(p, text=""):
    p.parent.mkdir(parents=True, exist_ok=True)
    p.write_text(text, encoding="utf-8")


def _series(tmp_path, monkeypatch, languages="[en, hi]"):
    home = tmp_path / "wh"
    monkeypatch.setenv("WALKER_HOME", str(home))
    s = tmp_path / "myrepo" / ".walker" / "series" / "cube"
    write_p(s / "series.yaml", "format: walker/0.2\nseries: {name: cube-gs}\nepisodes: [ep1, ep2]\n"
            f"project: {{walked_tag: v1, languages: {languages}}}\n")
    for ep in ("ep1", "ep2"):
        write_p(s / ep / "walker.yaml", "format: walker/0.2\n")
    return s, home / "myrepo" / "series" / "cube-gs"


def _run(eps, ep, *parts, video_id=None):
    d = eps / ep / "video"
    for p in parts:
        d = d / p
    write_p(d / f"cube-gs-{ep}.mp4")
    write_p(d / f"cube-gs-{ep}.yaml", SIDECAR + (f"video_id: {video_id}\n" if video_id else ""))
    return d


def test_language_folders_are_not_runs(tmp_path):
    root = tmp_path / "video"
    for p in ("20261126-155125", "en/20261130-072006", "hi/20261130-072519"):
        write_p(root / p / "x.mp4")
    assert [p.name for p in run_folders(root)] == ["20261126-155125", "20261130-072006"]
    assert [p.name for p in run_folders(root, "hi")] == ["20261130-072519"]
    cands, _ = find_runs(root, "x", "hi")
    assert [c.run_id for c in cands] == ["20261130-072519"]


def test_english_only_status_has_no_languages_key(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch, languages="[en]")
    _run(eps, "ep1", "20261027-100000")
    _, out = run(capsys, "walker-status", str(s))
    assert "languages" not in out
    assert out["episodes"][0]["run"]["run_id"] == "20261027-100000"


def test_mixed_home_status(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    _run(eps, "ep1", "20261126-155125", video_id="cKQsHJBd9ok")  # old flat run, live
    _run(eps, "ep1", "en", "20261130-072006")  # newer English render
    hi = _run(eps, "ep1", "hi", "20261130-072519")
    write_p(hi / "shorts" / "cube-gs-ep1-short.mp4")
    _run(eps, "ep2", "en", "20261130-072825")
    code, out = run(capsys, "walker-status", str(s))
    assert code == 0
    en1, en2 = out["episodes"]
    assert (en1["status"], en1["run"]["run_id"], en1["newer_run"]) == ("live", "20261126-155125", "20261130-072006")
    assert (en2["status"], en2["run"]["run_id"]) == ("ready", "20261130-072825")
    assert list(out["languages"]) == ["hi"]
    hi1, hi2 = out["languages"]["hi"]["episodes"]
    assert (hi1["key"], hi1["status"], hi1["run"]["run_id"]) == ("ep1", "ready", "20261130-072519")
    assert hi1["run"]["sidecar"] == str(hi / "cube-gs-ep1.yaml")
    assert [x["number"] for x in hi1["shorts"]] == [1] and en1["shorts"] == []
    assert hi2["status"] == "not_rendered"
    assert out["languages"]["hi"]["playlist"] is None


def test_language_found_on_disk_without_declaring_it(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch, languages="[en]")
    _run(eps, "ep2", "hi", "20261130-072519")
    _, out = run(capsys, "walker-status", str(s))
    assert out["languages"]["hi"]["episodes"][1]["status"] == "ready"


def test_hindi_notes_are_its_screenplay_and_titles(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    _run(eps, "ep1", "hi", "20261130-072519")
    for p in ("ep1/story.md", "ep1/screenplay.md", "en/ep1/screenplay.md", "hi/ep1/screenplay.md", "hi/titles.yaml"):
        write_p(s / p, "words " * 40)
    _, out = run(capsys, "walker-status", str(s))
    assert out["episodes"][0]["notes"] == [str(s / "ep1/story.md"), str(s / "en/ep1/screenplay.md")]
    assert out["languages"]["hi"]["episodes"][0]["notes"] == [
        str(s / "ep1/story.md"), str(s / "hi/ep1/screenplay.md"), str(s / "hi/titles.yaml")]


def test_language_manifest_round_trip_keeps_english(tmp_path):
    english = Manifest(repo="r", episodes={"ep1": EpisodeRecord(video_id="aaaaaaaaaaa")},
                       playlist=PlaylistRecord("T", "D", "public", id="PL1"))
    save_manifest(tmp_path, english)
    hi = load_manifest(tmp_path, "hi")
    assert hi.episodes == {} and hi.playlist is None and hi.repo == "r"
    hi.playlist = PlaylistRecord("T hi", "D", "public")
    hi.episodes["ep1"] = EpisodeRecord(video_id="bbbbbbbbbbb")
    save_manifest(tmp_path, hi)
    en = load_manifest(tmp_path)
    assert (en.playlist.id, en.episodes["ep1"].video_id) == ("PL1", "aaaaaaaaaaa")
    assert load_manifest(tmp_path, "hi").episodes["ep1"].video_id == "bbbbbbbbbbb"
    save_manifest(tmp_path, en)  # English kept `languages` as a key it carries through
    assert load_manifest(tmp_path, "hi").playlist.title == "T hi"


def test_walker_sync_per_language(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    _run(eps, "ep1", "en", "20261130-072006", video_id="aaaaaaaaaaa")
    _run(eps, "ep1", "hi", "20261130-072519", video_id="bbbbbbbbbbb")
    assert run(capsys, "walker-sync", str(s))[0] == 0
    assert load_manifest(s).episodes["ep1"].video_id == "aaaaaaaaaaa"
    assert load_manifest(s, "hi").episodes == {}
    code, out = run(capsys, "walker-sync", str(s), "--lang", "hi")
    assert code == 0 and out["episodes"]["ep1"]["run_id"] == "20261130-072519"
    assert load_manifest(s, "hi").episodes["ep1"].video_id == "bbbbbbbbbbb"
    assert load_manifest(s).episodes["ep1"].video_id == "aaaaaaaaaaa"


def test_set_video_id_refuses_english_id_for_hindi_cut(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    _run(eps, "ep1", "en", "20261130-072006", video_id="aaaaaaaaaaa")
    hi = _run(eps, "ep1", "hi", "20261130-072519")
    code, out = run(capsys, "set-video-id", str(hi / "cube-gs-ep1.yaml"), "aaaaaaaaaaa", "--source", str(s))
    assert code == 1 and "ep1" in out["error"]
    en = eps / "ep1" / "video" / "en" / "20261130-072006" / "cube-gs-ep1.yaml"
    set_hi = run(capsys, "set-video-id", str(hi / "cube-gs-ep1.yaml"), "bbbbbbbbbbb", "--source", str(s))
    assert set_hi[0] == 0
    code, out = run(capsys, "set-video-id", str(en), "bbbbbbbbbbb", "--source", str(s), "--replace-deleted")
    assert code == 1 and "ep1 [hi]" in out["error"]


def test_hindi_playlist_dry_run(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    _run(eps, "ep1", "20261027-100000", video_id="aaaaaaaaaaa")
    _run(eps, "ep1", "hi", "20261130-072519", video_id="bbbbbbbbbbb")
    save_manifest(s, Manifest(repo="myrepo", playlist=PlaylistRecord("T", "D", "public", id="PL1",
                                                                     added=["aaaaaaaaaaa"])))
    write(tmp_path, "draft.yaml", 'title: "T हिंदी"\ndescription: "D"\nprivacy: public\n')
    assert run(capsys, "playlist-draft", str(s), "--lang", "hi", "--from", str(tmp_path / "draft.yaml"))[0] == 0
    monkeypatch.setattr(cli, "run_ytstudio", lambda args, profile=None: pytest.fail("no ytstudio call"))
    monkeypatch.setattr(cli, "list_playlists", lambda profile: [])
    code, out = run(capsys, "playlist", str(s), "--lang", "hi")
    assert code == 0 and out["create"]["argv"][-2:] == ["--language", "hi"]
    assert [(a["episode"], a["video_id"]) for a in out["adds"]] == [("ep1", "bbbbbbbbbbb")]
    assert load_manifest(s).playlist.title == "T"
    code, out = run(capsys, "quota", str(s), "--mode", "update", "--lang", "hi")
    assert (out["count"], out["playlist_creates"], out["playlist_adds"]) == (1, 1, 1)


def test_write_sidecar_warns_on_english_languages_in_a_hindi_run(tmp_path, capsys):
    d = tmp_path / "video" / "hi" / "20261130-072519"
    write_p(d / "x.mp4")
    write(tmp_path, "draft.yaml", SIDECAR + "default_language: en\ndefault_audio_language: hi\n")
    code, out = run(capsys, "write-sidecar", str(d / "x.yaml"), "--from", str(tmp_path / "draft.yaml"))
    assert code == 0 and len([w for w in out["warnings"] if "'hi' render" in w]) == 1


def test_a_chinese_run_wants_youtubes_simplified_chinese(tmp_path, capsys):
    d = tmp_path / "video" / "zh" / "20261130-072519"
    write_p(d / "x.mp4")
    write(tmp_path, "draft.yaml", SIDECAR + "default_language: zh\ndefault_audio_language: zh-Hans\n")
    code, out = run(capsys, "write-sidecar", str(d / "x.yaml"), "--from", str(tmp_path / "draft.yaml"))
    assert code == 0
    (warning,) = [w for w in out["warnings"] if "'zh' render" in w]
    assert warning.startswith("default_language is 'zh'") and "'zh-Hans'" in warning


def test_youtube_language_codes():
    from metatube_helper.walker import youtube_language
    assert [youtube_language(x) for x in ("en", "hi", "zh")] == ["en", "hi", "zh-Hans"]


def test_lang_must_be_two_letters(tmp_path, capsys):
    with pytest.raises(SystemExit):
        cli.main(["walker-sync", str(tmp_path), "--lang", "../x"])


def test_episodes_as_folder_and_title_mappings(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    write_p(s / "series.yaml", "format: walker/0.2\nseries: {name: cube-gs}\nepisodes:\n"
            "  - {folder: ep1, title: \"Give your agent a memory\"}\n  - {folder: ep2, title: \"Useful\"}\n")
    _run(eps, "ep1", "en", "20261130-072006")
    code, out = run(capsys, "walker-status", str(s))
    assert code == 0 and [e["key"] for e in out["episodes"]] == ["ep1", "ep2"]
    assert out["episodes"][0]["status"] == "ready"
    assert run(capsys, "walker-status", str(s / "ep1"))[0] == 2  # an episode folder is still told apart


def test_hindi_cut_named_with_lang_suffix(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    new = eps / "ep1" / "video" / "hi" / "20261201-090000"
    write_p(new / "cube-gs-ep1-hi.mp4")
    write_p(new / "cube-gs-ep1-hi.yaml", SIDECAR + "video_id: hhhhhhhhhhh\n")
    write_p(new / "shorts" / "cube-gs-ep1-hi-short.mp4")
    write_p(new / "shorts" / "cube-gs-ep1-hi-short-2.mp4")
    _run(eps, "ep2", "hi", "20261130-072519")  # before Walker added the suffix: the plain stem
    _run(eps, "ep2", "en", "20261130-072006")
    _, out = run(capsys, "walker-status", str(s))
    hi1, hi2 = out["languages"]["hi"]["episodes"]
    assert (hi1["status"], hi1["video_id"]) == ("live", "hhhhhhhhhhh")
    assert hi1["run"]["video"] == str(new / "cube-gs-ep1-hi.mp4")
    assert hi1["run"]["sidecar"] == str(new / "cube-gs-ep1-hi.yaml")
    assert [x["video"] for x in hi1["shorts"]] == [str(new / "shorts" / "cube-gs-ep1-hi-short.mp4"),
                                                  str(new / "shorts" / "cube-gs-ep1-hi-short-2.mp4")]
    assert hi2["run"]["video"].endswith("hi/20261130-072519/cube-gs-ep2.mp4")
    assert out["episodes"][1]["run"]["video"].endswith("en/20261130-072006/cube-gs-ep2.mp4")


def test_english_ignores_a_lang_suffixed_file(tmp_path, capsys, monkeypatch):
    s, eps = _series(tmp_path, monkeypatch)
    write_p(eps / "ep1" / "video" / "en" / "20261201-090000" / "cube-gs-ep1-en.mp4")
    _, out = run(capsys, "walker-status", str(s))
    assert out["episodes"][0]["status"] == "not_rendered"

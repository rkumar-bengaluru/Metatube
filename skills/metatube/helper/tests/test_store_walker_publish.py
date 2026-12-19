"""Store mode through `walker publish --json` (Walker >= 2.7.0): `upload` takes Walker's cut and words, refuses what
Walker says is not ready, and falls back to MetaTube's own path only where the spec allows."""

import json
from pathlib import Path

import psycopg
import pytest
from conftest import walker_doc

from metatube_helper.config import Config, save_config
from store_seed import blob_key, seed_blobs, seed_walker_run, sha
from test_store_mode import R1, eps_home, row, source, write_p
from test_store_publish import Studio, revisions, row_of, run, yt  # noqa: F401 - yt: the fixture

pytestmark = pytest.mark.docker
CUT = b"the cinematic cut"
PLAIN = b"the plain cut"
WORDS = {"title": "Cube in five minutes", "description": "What Cube does.",
         "tags": ["cube", "semantic layer", "demo"]}
PREFIX = f"Walker's words for ep1 en run {R1}: "


@pytest.fixture
def studio(monkeypatch):
    from metatube_helper import cli

    s = Studio()
    monkeypatch.setattr(cli, "run_ytstudio", s)
    monkeypatch.setattr(cli, "list_channel_videos", lambda profile, limit=50: [])
    return s


@pytest.fixture
def env(configured_store, tmp_path, yt, studio):  # noqa: F811 - yt: the imported fixture
    save_config(Config(channel_id="UCa"))
    configured_store.src = source(tmp_path)
    configured_store.run_dir = eps_home(tmp_path) / "ep1" / "video" / "en" / R1
    configured_store.target = configured_store.run_dir / "cube-gs-ep1.yaml"
    configured_store.studio = studio
    return configured_store


def doc(rel="video/cinematic/cube-gs-ep1.mp4", data=CUT, **over) -> dict:
    """Walker's answer for ep1's run R1: its cut `rel` with `data`'s sha256, WORDS for the video."""
    base = {"run": R1, "lang": "en", "cut": {"rel": rel, "sha256": sha(data)}, "video": dict(WORDS),
            "shorts": [], "problems_by": {"run": [], "video": [], "playlist": [], "shorts": {}}}
    return walker_doc(**{**base, **over})


def store_run(env, files=None, publish_doc=False):
    files = files if files is not None else {"video/cube-gs-ep1.mp4": PLAIN, "video/cinematic/cube-gs-ep1.mp4": CUT}
    seed_walker_run(env.db_url, "myrepo", "cube-gs", "ep1", "en", R1, files)
    seed_blobs(env.blob_connection, env.container, files)
    if publish_doc:
        with psycopg.connect(env.db_url, autocommit=True) as c:
            c.execute("INSERT INTO walker.run_doc (run_id, name, body, sha256, machine) "
                      "SELECT id, 'publish', '{}'::jsonb, 'x', 'm1' FROM walker.run WHERE run_id = %s", (R1,))


def register(env, channel="UCa"):
    """The channel as `channel register` leaves it, for a run that has no row yet."""
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("INSERT INTO metatube.destination (platform, account_id, title) VALUES ('youtube', %s, %s)",
                  (channel, channel.removeprefix("UC").upper()))


def words_col(env, channel="UCa"):
    with psycopg.connect(env.db_url, autocommit=True) as c:
        got = c.execute("SELECT p.words FROM metatube.publication p JOIN metatube.destination d "
                        "ON d.id = p.destination_id WHERE d.account_id = %s AND p.episode = 'ep1' "
                        "AND p.short_number IS NULL AND p.status <> 'removed'", (channel,)).fetchone()
    return got[0] if got else None


def calls(bin_dir: Path) -> list[list[str]]:
    f = bin_dir / "calls.jsonl"
    return [json.loads(x) for x in f.read_text(encoding="utf-8").splitlines()] if f.is_file() else []


def upload(capsys, env, *extra, source=True):
    argv = ["upload", str(env.run_dir), *(["--source", str(env.src)] if source else []), *extra]
    return run(capsys, *argv)


def test_upload_walker_dry_run_shows_words_and_cut(env, capsys, fake_walker):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "plain")
    (env.run_dir / "cinematic").mkdir(parents=True)
    (env.run_dir / "cinematic" / "cube-gs-ep1.mp4").write_bytes(CUT)
    bin_dir = fake_walker(doc=doc(warnings=["the hook is 13 s"]))
    code, out = upload(capsys, env)
    assert code == 0, out
    assert out["words_from"] == "walker" and out["executed"] is False
    assert out["sidecar"]["title"] == WORDS["title"] and out["sidecar"]["tags"] == WORDS["tags"]
    assert out["sidecar"]["default_language"] == "en" and out["sidecar"]["category_id"] == "28"
    assert out["cut"] == {"rel": "video/cinematic/cube-gs-ep1.mp4", "sha256": sha(CUT), "here": True}
    assert out["walker"]["approved"] == {"words": True, "final": True}
    assert out["walker"]["warnings"] == ["the hook is 13 s"] and out["replaced_draft"] is False
    assert env.studio.calls and "--execute" not in env.studio.calls[0]
    assert env.studio.seen["cube-gs-ep1.mp4"] == CUT
    assert not (env.run_dir / "cinematic" / "cube-gs-ep1.yaml").exists()
    assert row_of(env) is None  # a dry run writes no row
    argv = calls(bin_dir)[0]
    assert argv[0] == "publish" and argv[2:] == ["--walker", str(env.src / "ep1"), "--lang", "en", "--run", R1,
                                                 "--json"]


def test_upload_walker_from_store(env, capsys, fake_walker, tmp_path):
    store_run(env)
    register(env)
    fake_walker(doc=doc())
    code, out = upload(capsys, env)
    assert code == 0, out
    assert out["upload"] is None and env.studio.calls == []
    assert out["would_download"] == {"rel": "video/cinematic/cube-gs-ep1.mp4", "blob_key": blob_key(sha(CUT)),
                                     "bytes": len(CUT)}
    code, out = upload(capsys, env, "--execute")
    assert code == 0, out
    assert out["video_id"] == "NEWIDxxxxxx" and env.studio.seen["cube-gs-ep1.mp4"] == CUT
    assert not env.run_dir.exists() and not (tmp_path / "_cache" / "blobs").exists()


def test_upload_walker_presenter_cut_staged_with_thumbnail(env, capsys, fake_walker):
    write_p(env.run_dir / "cube-gs-ep1.mp4", "plain")
    write_p(env.run_dir / "cube-gs-ep1.jpg", "thumb")
    (env.run_dir / "presenter").mkdir(parents=True)
    (env.run_dir / "presenter" / "cube-gs-ep1-presenter.mp4").write_bytes(CUT)
    register(env)
    fake_walker(doc=doc(rel="video/presenter/cube-gs-ep1-presenter.mp4"))
    code, out = upload(capsys, env, "--execute")
    assert code == 0, out
    staged = Path(env.studio.calls[0][2])
    assert staged.name == "cube-gs-ep1-presenter.mp4" and staged.parent != env.run_dir / "presenter"
    assert env.studio.seen["cube-gs-ep1-presenter.mp4"] == CUT
    assert env.studio.seen["cube-gs-ep1-presenter.jpg"] == b"thumb"
    assert sorted((env.run_dir / "presenter").iterdir()) == [env.run_dir / "presenter" / "cube-gs-ep1-presenter.mp4"]
    assert row_of(env)[0] == "NEWIDxxxxxx"


def test_upload_walker_sha_mismatch_refused(env, capsys, fake_walker):
    (env.run_dir / "cinematic").mkdir(parents=True)
    (env.run_dir / "cinematic" / "cube-gs-ep1.mp4").write_bytes(b"another cut")
    fake_walker(doc=doc())
    msg = (PREFIX + "the cut video/cinematic/cube-gs-ep1.mp4 does not match Walker's record: "
           f"walker fetch --run {R1}, then try again")
    for extra in ((), ("--execute",)):
        code, out = upload(capsys, env, *extra)
        assert code == 1 and out["error"] == msg and "walker" in out
    assert env.studio.calls == [] and row_of(env) is None


def test_upload_walker_stored_sha_mismatch_refused_before_download(env, capsys, fake_walker, tmp_path):
    store_run(env)
    fake_walker(doc=doc(data=b"not what the store holds"))
    for extra in ((), ("--execute",)):
        code, out = upload(capsys, env, *extra)
        assert code == 1 and "does not match Walker's record" in out["error"]
    assert env.studio.calls == [] and row_of(env) is None


def test_upload_walker_refused_when_final_false(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(approved={"words": True, "final": False}))
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + "this run is not the approved final (final/en): approve it in Walker Studio"
    assert out["walker"]["approved"] == {"words": True, "final": False}
    assert env.studio.calls == [] and row_of(env) is None


def test_store_unread_refuses(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(store={"configured": True, "read": False}, approved={"words": None, "final": None}))
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + "Walker could not read the shared store: walker store status says why"
    assert env.studio.calls == []


def test_unreadable_words_refuses(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(words="unreadable", video=None, problems=["publish/en/publish.yaml: line 3: bad"]))
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("Walker's words cannot be read (unreadable): publish/en/publish.yaml: line 3: "
                                     "bad")
    assert out["walker"]["problems"] == ["publish/en/publish.yaml: line 3: bad"] and env.studio.calls == []


def test_upload_walker_video_problem_refuses(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(problems=["the description has no chapters"],
                        problems_by={"run": [], "video": ["the description has no chapters"], "playlist": [],
                                     "shorts": {}}))
    code, out = upload(capsys, env, "--execute")
    assert code == 1 and out["error"] == PREFIX + "not publishable: the description has no chapters"
    assert env.studio.calls == []


def test_upload_walker_lint_error_refuses(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(video={**WORDS, "title": "A <b>bold</b> title"}))
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + "MetaTube's lint: title: YouTube rejects '<' and '>': fix publish.yaml in Walker"
    assert env.studio.calls == []


def test_upload_walker_replaces_draft_row(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "MetaTube's draft", "category_id": "27",
                                                     "privacy": "unlisted"})
    fake_walker(doc=doc())
    code, out = upload(capsys, env)
    assert code == 0 and out["replaced_draft"] is True
    assert out["sidecar"]["title"] == WORDS["title"] and out["sidecar"]["privacy"] == "unlisted"
    assert out["sidecar"]["category_id"] == "27"
    assert row_of(env)[1]["title"] == "MetaTube's draft" and words_col(env) == "metatube"  # a dry run writes nothing
    code, out = upload(capsys, env, "--execute")
    assert code == 0 and out["replaced_draft"] is True and out["video_id"] == "NEWIDxxxxxx"
    assert row_of(env)[1]["title"] == WORDS["title"] and words_col(env) == "walker"


def test_upload_walker_records_what_was_sent(env, capsys, fake_walker):
    store_run(env)
    register(env)
    fake_walker(doc=doc())
    code, out = upload(capsys, env, "--execute")
    assert code == 0, out
    assert words_col(env) == "walker"
    vid, side, posted = row_of(env)
    assert vid == "NEWIDxxxxxx" and posted is not None
    assert (side["title"], side["description"], side["tags"]) == (WORDS["title"], WORDS["description"],
                                                                   WORDS["tags"])
    posted_revs = [r for r in revisions(env) if r[0] == "posted"]
    assert len(posted_revs) == 1
    assert posted_revs[0][2:5] == (out["sidecar"]["title"], out["sidecar"]["description"], out["sidecar"]["tags"])
    staged_yaml = env.studio.seen["cube-gs-ep1.yaml"].decode("utf-8")
    assert WORDS["title"] in staged_yaml and "semantic layer" in staged_yaml


def test_upload_walker_flags_override_privacy(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "draft", "category_id": "28", "privacy": "private"})
    fake_walker(doc=doc())
    code, out = upload(capsys, env, "--privacy", "public")
    assert code == 0 and out["sidecar"]["privacy"] == "public"
    code, out = upload(capsys, env, "--publish-at", "2099-01-01T10:00:00+05:30")
    assert code == 0 and out["sidecar"]["publish_at"] == "2099-01-01T10:00:00+05:30"
    assert out["sidecar"]["privacy"] == "private"


def test_upload_without_source_refused_when_walker_usable(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "t", "category_id": "28"})
    bin_dir = fake_walker(doc=doc())
    code, out = upload(capsys, env, "--execute", source=False)
    assert code == 1
    assert out["error"] == PREFIX + ("pass --source SOURCE (the Walker source folder): MetaTube asks Walker for this "
                                     "run's words")
    assert env.studio.calls == [] and calls(bin_dir) == []


def test_upload_old_walker_is_today(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "New title", "category_id": "28"})
    bin_dir = fake_walker(version="2.6.0")
    code, out = upload(capsys, env, "--execute")
    assert code == 0 and out["video_id"] == "NEWIDxxxxxx" and "words_from" not in out
    assert out["walker"]["usable"] is False and "2.6.0" in out["walker"]["note"]
    assert calls(bin_dir) == [] and env.studio.seen["cube-gs-ep1.mp4"] == PLAIN
    assert row_of(env)[1]["title"] == "New title" and words_col(env) == "metatube"


def test_upload_answer_without_new_keys_is_today(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "New title", "category_id": "28"})
    old = {k: v for k, v in doc().items() if k not in ("words", "store", "problems_by")}
    fake_walker(doc=old)
    code, out = upload(capsys, env)
    assert code == 0 and "words_from" not in out and out["walker"]["usable"] is False


def test_upload_publish_doc_without_walker_refused(env, capsys):
    store_run(env, publish_doc=True)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "New title", "category_id": "28"})
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("this run has Walker's publishing record: install Walker >= 2.7.0 on this "
                                     "machine")
    assert out["walker"]["usable"] is False and env.studio.calls == []


def test_upload_publish_doc_with_old_walker_refused(env, capsys, fake_walker):
    store_run(env, publish_doc=True)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "New title", "category_id": "28"})
    fake_walker(version="2.6.0")
    code, out = upload(capsys, env, "--execute")
    assert code == 1 and "install Walker >= 2.7.0" in out["error"] and env.studio.calls == []


def test_upload_words_none_is_today_with_hint(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "New title", "category_id": "28"})
    hint = "no publish/en/publish.yaml: walker publish draft writes one"
    fake_walker(doc=doc(words="none", video=None, approved={"words": None, "final": True}, problems=[hint],
                        problems_by={"run": [], "video": [hint], "playlist": [], "shorts": {}}))
    code, out = upload(capsys, env, "--execute")
    assert code == 0 and out["video_id"] == "NEWIDxxxxxx" and "words_from" not in out
    assert out["walker"]["usable"] is True and out["walker"]["words"] == "none"
    assert out["walker"]["hint"] == [hint]
    assert env.studio.seen["cube-gs-ep1.mp4"] == PLAIN
    assert row_of(env)[1]["title"] == "New title" and words_col(env) == "metatube"


def test_upload_words_none_without_row_refused_as_today(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(words="none", video=None))
    code, out = upload(capsys, env)
    assert code == 1 and "no sidecar for this video on channel UCa" in out["error"]


def test_upload_walker_error_refuses(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "New title", "category_id": "28"})
    fake_walker(code=2, doc="", stderr="Error: no run 20261201-100000 for ep1\n")
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + "walker publish refused:\nError: no run 20261201-100000 for ep1"
    assert env.studio.calls == [] and words_col(env) == "metatube"


def test_upload_walker_skips_live_row_without_asking(env, capsys, fake_walker):
    store_run(env)
    row(env.db_url, "UCa", "ep1", "en", R1, video_id="abcDEF12345", sidecar={"title": "t"})
    bin_dir = fake_walker(doc=doc())
    code, out = upload(capsys, env, "--execute")
    assert code == 0 and out["skipped_live"] is True and calls(bin_dir) == [] and env.studio.calls == []


def walker_draft(env):
    """A row holding Walker's words without a post id: an earlier Walker upload that did not finish."""
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": WORDS["title"], "category_id": "28"})
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("UPDATE metatube.publication SET words = 'walker'")


def test_walker_row_with_words_none_refused(env, capsys, fake_walker):
    store_run(env)
    walker_draft(env)
    fake_walker(doc=doc(words="none", video=None, problems=["no publish/en/publish.yaml"]))
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("this video is published with Walker's words; Walker gave none "
                                     "(no publish/en/publish.yaml)")
    assert env.studio.calls == []


def test_walker_row_without_walker_refused(env, capsys):
    store_run(env)
    walker_draft(env)
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("this video is published with Walker's words; Walker gave none (walker is not "
                                     "on the PATH)")
    assert env.studio.calls == []


def test_upload_walker_lint_errors_said_once(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(video={**WORDS, "title": "A <b> title", "description": "a > b"}))
    code, out = upload(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("failed MetaTube's lint:\ntitle: YouTube rejects '<' and '>': fix publish.yaml "
                                     "in Walker\ndescription: YouTube rejects '<' and '>': fix publish.yaml in Walker")


def test_upload_walker_pruned_run_warns_no_thumbnail(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc())
    code, out = upload(capsys, env)
    assert code == 0 and "no thumbnail: the plain cut's folder is not on this machine" in out["warnings"]


def test_upload_walker_row_written_under_the_lock(env, capsys, fake_walker):
    store_run(env)
    register(env)
    fake_walker(doc=doc())
    lock = f"metatube.upload UCa myrepo/cube-gs/ep1/en/{R1}"
    with psycopg.connect(env.db_url, autocommit=True) as other:
        other.execute("SELECT pg_advisory_lock(hashtext(%s))", (lock,))
        code, out = upload(capsys, env, "--execute")
    assert code == 0 and out["busy"] is True and env.studio.calls == []
    assert row_of(env) is None  # busy: nothing was written


# -- update, adoption, set-video-id, write-sidecar (spec 7, 8, 9) ----------------------------------------------------

VID = "abcDEF12345"
SHORT1 = {"number": 1, "rel": "video/shorts/cube-gs-ep1-short.mp4", "title": "Short one", "description": "One.",
          "tags": ["cube", "short"]}
SHORT2 = {"number": 2, "rel": "video/shorts/cube-gs-ep1-short-2.mp4", "title": "Short two", "description": "Two.",
          "tags": ["cube"]}
OLD = {"title": "MetaTube's title", "description": "MetaTube's description.", "tags": ["old", "tags"]}


def live(env, words="metatube", short=None, sidecar=None):
    """A live row of ep1 (or its Short `short`) on UCa holding `sidecar` (default Walker's WORDS), marked `words`."""
    side = sidecar if sidecar is not None else {**WORDS, "category_id": "28"}
    row(env.db_url, "UCa", "ep1", "en", R1, video_id=VID if short is None else f"short{short}ID001", short=short,
        sidecar=side)
    if words == "walker":
        with psycopg.connect(env.db_url, autocommit=True) as c:
            c.execute("UPDATE metatube.publication SET words = 'walker' WHERE short_number IS NOT DISTINCT FROM %s",
                      (short,))


def sent_before(env, words, short=None, changed=("title", "description", "tags")):
    """An `applied` revision of the row, as an earlier update that sent `words` leaves it."""
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("INSERT INTO metatube.publication_revision (publication_id, kind, post_id, title, description, tags, "
                  "platform_meta, changed, by) SELECT id, 'applied', post_id, %s, %s, %s, platform_meta, %s, 'test' "
                  "FROM metatube.publication WHERE short_number IS NOT DISTINCT FROM %s",
                  (words["title"], words["description"], words["tags"], list(changed), short))


def short_target(env, n=1):
    return env.run_dir / "shorts" / ("cube-gs-ep1-short.yaml" if n == 1 else f"cube-gs-ep1-short-{n}.yaml")


def update(capsys, env, *extra, target=None, source=True):
    argv = ["update", str(target or env.target), *(["--source", str(env.src)] if source else []), *extra]
    return run(capsys, *argv)


def all_three(words, video_id=VID, execute=True):
    return ["videos", "update", "--title", words["title"], "--description", words["description"], "--tags",
            ",".join(words["tags"]), *(["--execute"] if execute else []), "--", video_id]


def test_update_walker_unchanged_no_call(env, capsys, fake_walker):
    live(env, "walker")
    sent_before(env, WORDS)
    fake_walker(doc=doc())
    for extra in ((), ("--execute",)):
        code, out = update(capsys, env, *extra)
        assert code == 0 and out["unchanged"] is True, out
    assert env.studio.calls == []


def test_update_walker_change_sends_all_three(env, capsys, fake_walker):
    live(env, "walker")
    before = {**WORDS, "title": "An older title"}
    sent_before(env, before)
    fake_walker(doc=doc())
    code, out = update(capsys, env)
    assert code == 0 and out["words_from"] == "walker", out
    assert out["last_sent"] == before and out["new"] == WORDS and out["differs"] == ["title"]
    assert env.studio.calls == [all_three(WORDS, execute=False)]
    code, out = update(capsys, env, "--execute")
    assert code == 0 and env.studio.calls[-1] == all_three(WORDS)


def test_update_walker_resend_sends_all_three(env, capsys, fake_walker):
    live(env, "walker")
    sent_before(env, WORDS)
    fake_walker(doc=doc())
    code, out = update(capsys, env, "--resend", "--execute")
    assert code == 0 and "unchanged" not in out and env.studio.calls == [all_three(WORDS)]


def test_update_walker_cutover_only_sends_all_three(env, capsys, fake_walker):
    live(env, "walker")  # the seeded row: only the cutover's baseline, no applied, no uploaded_at
    fake_walker(doc=doc())
    code, out = update(capsys, env, "--execute")
    assert code == 0 and out["last_sent"] == "unknown" and out["differs"] == ["title", "description", "tags"]
    assert env.studio.calls == [all_three(WORDS)]


def test_update_walker_transaction_order(env, capsys, fake_walker, monkeypatch):
    from metatube_helper.store import publications

    live(env, "walker", sidecar={**OLD, "category_id": "28"})
    fake_walker(doc=doc())
    seen = []

    def spy(name):
        real = getattr(publications, name)

        def wrapped(cur, *args, **kw):
            cur.execute("SELECT current_setting('metatube.words_writer', true), txid_current()")
            seen.append((name, *cur.fetchone()))
            return real(cur, *args, **kw)
        monkeypatch.setattr(publications, name, wrapped)

    for name in ("write_metadata", "set_words", "record_applied"):
        spy(name)
    code, out = update(capsys, env, "--execute")
    assert code == 0, out
    assert [s[0] for s in seen] == ["write_metadata", "set_words", "record_applied"]
    assert {s[1] for s in seen} == {"walker"} and len({s[2] for s in seen}) == 1


def test_update_walker_records_applied(env, capsys, fake_walker):
    live(env, "metatube", sidecar={**OLD, "category_id": "28"})
    with psycopg.connect(env.db_url, autocommit=True) as c:
        c.execute("UPDATE metatube.publication SET words = 'walker'")
    fake_walker(doc=doc())
    code, out = update(capsys, env, "--execute")
    assert code == 0, out
    assert revisions(env)[-1] == ("applied", VID, WORDS["title"], WORDS["description"], WORDS["tags"],
                                  ["title", "description", "tags"])
    side = row_of(env)[1]
    assert (side["title"], side["description"], side["tags"], side["category_id"]) == (
        WORDS["title"], WORDS["description"], WORDS["tags"], "28")
    assert words_col(env) == "walker"
    code, out = update(capsys, env, "--execute")  # what was sent is now known: nothing to send
    assert code == 0 and out["unchanged"] is True and len(env.studio.calls) == 1


def test_update_walker_ytstudio_fails_writes_nothing(env, capsys, fake_walker):
    live(env, "walker", sidecar={**OLD, "category_id": "28"})
    baseline = revisions(env)
    fake_walker(doc=doc())
    env.studio.returncode = 1
    code, out = update(capsys, env, "--execute")
    assert code == 1 and env.studio.calls == [all_three(WORDS)]
    assert revisions(env) == baseline and row_of(env)[1]["title"] == OLD["title"]


def test_update_walker_row_walker_gone_refuses(env, capsys):
    live(env, "walker")
    code, out = update(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("this video is published with Walker's words; Walker gave none (walker is not "
                                     "on the PATH)")
    assert env.studio.calls == []


def test_update_walker_row_words_none_refuses(env, capsys, fake_walker):
    live(env, "walker")
    fake_walker(doc=doc(words="none", video=None, problems=["no publish/en/publish.yaml"]))
    code, out = update(capsys, env, "--execute")
    assert code == 1
    assert out["error"] == PREFIX + ("this video is published with Walker's words; Walker gave none "
                                     "(no publish/en/publish.yaml)")
    assert env.studio.calls == []


def test_update_metatube_row_ignores_walker(env, capsys, fake_walker):
    live(env, "metatube", sidecar={"title": "New title", "category_id": "28"})
    fake_walker(doc=doc())
    code, out = update(capsys, env, "--execute")
    assert code == 0, out
    assert env.studio.calls == [["videos", "update", "--title", "New title", "--execute", "--", VID]]
    assert out["walker_words_available"] is True
    assert out["hint"] == f"update {env.target} --source {env.src} --adopt-walker-words"
    assert words_col(env) == "metatube"


def test_adopt_dry_run_shows_live_and_walker(env, capsys, fake_walker):
    live(env, "metatube", sidecar={**OLD, "category_id": "28"})
    sent_before(env, OLD)
    fake_walker(doc=doc())
    code, out = update(capsys, env, "--adopt-walker-words")
    assert code == 0, out
    assert out["adopt"] is True and out["last_sent"] == OLD and out["new"] == WORDS
    assert out["differs"] == ["title", "description", "tags"]
    assert env.studio.calls == [all_three(WORDS, execute=False)]
    assert words_col(env) == "metatube" and row_of(env)[1]["title"] == OLD["title"]


def test_adopt_execute_sends_all_three_and_marks_row(env, capsys, fake_walker):
    live(env, "metatube", sidecar={**WORDS, "category_id": "28"})
    sent_before(env, WORDS)  # even the same words: adopting always sends
    fake_walker(doc=doc())
    code, out = update(capsys, env, "--adopt-walker-words", "--execute")
    assert code == 0, out
    assert env.studio.calls == [all_three(WORDS)] and words_col(env) == "walker"
    code, out = update(capsys, env, "--execute")  # from now on a plain update takes Walker's words
    assert code == 0 and out["unchanged"] is True


def test_adopt_without_walker_words_refused(env, capsys, fake_walker):
    live(env, "metatube", sidecar={"title": "New title", "category_id": "28"})
    fake_walker(doc=doc(words="none", video=None, problems=["no publish/en/publish.yaml"]))
    code, out = update(capsys, env, "--adopt-walker-words", "--execute")
    assert code == 1 and out["error"] == PREFIX + "nothing to adopt: no publish/en/publish.yaml"
    assert env.studio.calls == [] and words_col(env) == "metatube"


def test_update_short_uses_short_words(env, capsys, fake_walker):
    live(env, "walker", short=1, sidecar={**OLD, "category_id": "28"})
    fake_walker(doc=doc(shorts=[SHORT1, SHORT2]))
    code, out = update(capsys, env, "--execute", target=short_target(env))
    assert code == 0, out
    assert env.studio.calls == [all_three(SHORT1, "short1ID001")]


def test_update_short_refused_by_its_problem_only(env, capsys, fake_walker):
    live(env, "walker", short=1, sidecar={**OLD, "category_id": "28"})
    live(env, "walker", short=2, sidecar={**OLD, "category_id": "28"})
    fake_walker(doc=doc(shorts=[SHORT1, SHORT2], problems=["the description has no chapters", "Short 2 has no hook"],
                        problems_by={"run": [], "video": ["the description has no chapters"], "playlist": [],
                                     "shorts": {"2": ["Short 2 has no hook"]}}))
    code, out = update(capsys, env, "--execute", target=short_target(env, 2))
    assert code == 1 and out["error"] == PREFIX + "not publishable: Short 2 has no hook"
    assert env.studio.calls == []
    code, out = update(capsys, env, "--execute", target=short_target(env, 1))
    assert code == 0 and env.studio.calls == [all_three(SHORT1, "short1ID001")]


def test_hand_upload_sends_all_three(env, capsys, fake_walker):
    register(env)
    fake_walker(doc=doc())
    code, out = run(capsys, "set-video-id", str(env.target), VID, "--source", str(env.src))
    assert code == 0, out
    code, out = update(capsys, env, "--execute")
    assert code == 0 and out["last_sent"] == "unknown" and env.studio.calls == [all_three(WORDS)]


def test_set_video_id_writes_walker_row(env, capsys, fake_walker):
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "MetaTube's draft", "category_id": "27",
                                                     "privacy": "unlisted"})
    fake_walker(doc=doc(approved={"words": False, "final": True}))
    code, out = run(capsys, "set-video-id", str(env.target), VID, "--source", str(env.src))
    assert code == 0, out
    assert out["video_id"] == VID and out["words_from"] == "walker"
    said = "Walker's words are recorded, not sent; the next update refuses: the words"
    assert any(w.startswith(said) for w in out["warnings"])
    vid, side, _ = row_of(env)
    assert vid == VID and words_col(env) == "walker"
    assert (side["title"], side["tags"], side["category_id"], side["privacy"]) == (WORDS["title"], WORDS["tags"],
                                                                                  "27", "unlisted")
    assert "uploaded_at" not in side and env.studio.calls == [] and "_warnings" not in out
    assert [r[0] for r in revisions(env)].count("applied") == 0


def test_set_video_id_refused_leaves_the_draft_as_it_was(env, capsys, fake_walker):
    """Walker's words and the id are written in one transaction: a refused id leaves MetaTube's draft untouched."""
    row(env.db_url, "UCa", "ep1", "en", R1, sidecar={"title": "MetaTube's draft", "category_id": "27"})
    write_p(env.target, 'title: "MetaTube\'s draft"\ncategory_id: "27"\nvideo_id: zzzOTHER123\n')
    fake_walker(doc=doc())
    code, out = run(capsys, "set-video-id", str(env.target), VID, "--source", str(env.src))
    assert code == 1 and "zzzOTHER123" in out["error"], out
    vid, side, _ = row_of(env)
    assert (vid, side["title"], words_col(env)) == (None, "MetaTube's draft", "metatube")


def test_set_video_id_live_row_untouched(env, capsys, fake_walker):
    live(env, "metatube", sidecar={"title": "Live title", "category_id": "28"})
    bin_dir = fake_walker(doc=doc())
    code, out = run(capsys, "set-video-id", str(env.target), VID, "--source", str(env.src))
    assert code == 0, out
    assert row_of(env)[1]["title"] == "Live title" and words_col(env) == "metatube" and calls(bin_dir) == []


def test_write_sidecar_on_walker_row_refused(env, capsys, fake_walker, tmp_path):
    live(env, "walker")
    draft = write_p(tmp_path / "draft.yaml", 'title: "Another title"\ncategory_id: "28"\n')
    code, out = run(capsys, "write-sidecar", str(env.target), "--from", str(draft), "--source", str(env.src))
    assert code == 1
    assert out["error"] == "this video publishes Walker's words; change them in Walker's publish.yaml"
    assert row_of(env)[1]["title"] == WORDS["title"]


@pytest.mark.parametrize("case", ["no_source", "walker_fails", "unreadable", "publish_doc_no_walker"])
def test_update_metatube_row_never_needs_walker(env, capsys, fake_walker, case):
    live(env, "metatube", sidecar={"title": "New title", "category_id": "28"})
    source = True
    if case == "no_source":
        fake_walker(doc=doc())
        source = False
    elif case == "walker_fails":
        fake_walker(code=2, doc="", stderr="Error: no such run\n")
    elif case == "unreadable":
        fake_walker(doc=doc(words="unreadable", video=None, problems=["publish/en/publish.yaml: bad"]))
    else:
        store_run(env, publish_doc=True)  # and no walker: the tests never see one unless fake_walker made it
    code, out = update(capsys, env, "--execute", source=source)
    assert code == 0, out
    assert env.studio.calls == [["videos", "update", "--title", "New title", "--execute", "--", VID]]
    assert len(out["warnings"]) == 1 and out["warnings"][0].startswith("Walker not consulted: " + PREFIX)
    assert "walker_words_available" not in out and words_col(env) == "metatube"


def test_update_short_empty_tags_names_the_short(env, capsys, fake_walker):
    live(env, "walker", short=1, sidecar={**OLD, "category_id": "28"})
    fake_walker(doc=doc(shorts=[{**SHORT1, "tags": []}]))
    code, out = update(capsys, env, "--execute", target=short_target(env))
    assert code == 1
    assert out["error"] == PREFIX + ("Walker's words have no tags; MetaTube sends all three: fix Short 1's words in "
                                     "Walker")
    assert env.studio.calls == []


def test_update_video_empty_description_names_publish_yaml(env, capsys, fake_walker):
    live(env, "walker")
    fake_walker(doc=doc(video={**WORDS, "description": ""}))
    code, out = update(capsys, env, "--execute")
    assert code == 1 and out["error"].endswith("fix publish.yaml in Walker") and env.studio.calls == []


def test_adopt_store_failure_after_youtube_is_an_error(env, capsys, fake_walker, monkeypatch):
    from metatube_helper.store import source as src_mod
    from metatube_helper.store.settings import StoreError

    live(env, "metatube", sidecar={**OLD, "category_id": "28"})
    fake_walker(doc=doc())

    def broken(*a, **k):
        raise StoreError("the store refused the write (connection exception)")

    monkeypatch.setattr(src_mod, "apply_walker_update", broken)
    code, out = update(capsys, env, "--adopt-walker-words", "--execute")
    assert code == 1 and out["recorded"] is False and env.studio.calls == [all_three(WORDS)]
    assert out["error"].startswith("YouTube now has Walker's words, but the store's row still says MetaTube's")
    assert "--adopt-walker-words --execute again" in out["error"] and words_col(env) == "metatube"


def test_walker_words_refusal_matches_the_trigger():
    from metatube_helper.store.rows import WALKER_WORDS_REFUSAL

    sql = (Path(__file__).parents[1] / "src" / "metatube_helper" / "store" / "migrations" / "0004_words.sql")
    assert WALKER_WORDS_REFUSAL.replace("'", "''") in sql.read_text(encoding="utf-8")


# -- walker-status and playlist-draft --walker (spec 9) -------------------------------------------------------------

SHORT_FILES = {"video/shorts/cube-gs-ep1-short.mp4": b"s1", "video/shorts/cube-gs-ep1-short-2.mp4": b"s2"}


def store_run_shorts(env, episode="ep1"):
    """ep1's run R1 (or `episode`'s) with Shorts 1 and 2 in the store."""
    from store_seed import seed_walker_run

    name = f"cube-gs-{episode}"
    files = {f"video/{name}.mp4": PLAIN, f"video/cinematic/{name}.mp4": CUT,
             **{k.replace("cube-gs-ep1", name): v for k, v in SHORT_FILES.items()}}
    seed_walker_run(env.db_url, "myrepo", "cube-gs", episode, "en", R1, files, shorts=[
        {"number": 1, "title": "One", "rel_path": f"video/shorts/{name}-short.mp4"},
        {"number": 2, "title": "Two", "rel_path": f"video/shorts/{name}-short-2.mp4"}])


def status(capsys, env):
    return run(capsys, "walker-status", str(env.src))


def ep1(out):
    return next(e for e in out["episodes"] if e["key"] == "ep1")


def no_walker(monkeypatch, tmp_path):
    from metatube_helper import walker_publish

    empty = tmp_path / "nothing-on-the-path"
    empty.mkdir(exist_ok=True)
    monkeypatch.setenv("PATH", str(empty))
    walker_publish.forget()


def test_status_top_level_walker_block(env, capsys, fake_walker, monkeypatch, tmp_path):
    store_run(env)
    fake_walker(doc=doc())
    code, out = status(capsys, env)
    assert code == 0, out
    assert out["walker"] == {"usable": True, "version": "2.7.0", "note": None}
    no_walker(monkeypatch, tmp_path)
    code, out = status(capsys, env)
    assert code == 0, out
    assert out["walker"] == {"usable": False, "version": None, "note": "walker is not on the PATH"}
    r = ep1(out)["run"]
    assert (r["words_from"], r["walker_words_available"], r["walker_sent"]) == ("metatube", False, None)
    assert r["walker"] == {"note": "walker is not on the PATH"}


def test_status_words_from_walker_for_new_run(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(warnings=["the hook is 13 s"]))
    code, out = status(capsys, env)
    assert code == 0, out
    r = ep1(out)["run"]
    assert (r["words_from"], r["walker_words_available"], r["walker_sent"]) == ("walker", True, None)
    assert r["walker"] == {"cut": {"rel": "video/cinematic/cube-gs-ep1.mp4", "sha256": sha(CUT)},
                           "approved": {"words": True, "final": True}, "problems": [],
                           "warnings": ["the hook is 13 s"], "words": WORDS}


def test_status_live_metatube_row_offers_adoption(env, capsys, fake_walker):
    store_run(env)
    live(env, "metatube", sidecar={**OLD, "category_id": "28"})
    fake_walker(doc=doc())
    code, out = status(capsys, env)
    assert code == 0, out
    e = ep1(out)
    assert e["status"] == "live"
    r = e["run"]
    assert (r["words_from"], r["walker_words_available"], r["walker_sent"]) == ("metatube", True, None)


def test_status_problems_scoped_per_short(env, capsys, fake_walker):
    store_run_shorts(env)
    fake_walker(doc=doc(shorts=[SHORT1, SHORT2],
                        problems=["the gates are old", "the description has no chapters", "Short 2 has no hook"],
                        problems_by={"run": ["the gates are old"], "video": ["the description has no chapters"],
                                     "playlist": [], "shorts": {"2": ["Short 2 has no hook"]}}))
    code, out = status(capsys, env)
    assert code == 0, out
    e = ep1(out)
    assert e["run"]["walker"]["problems"] == ["the gates are old", "the description has no chapters"]
    s1, s2 = e["shorts"]
    assert s1["walker"]["problems"] == ["the gates are old"]
    assert s2["walker"]["problems"] == ["the gates are old", "Short 2 has no hook"]
    assert s1["walker"]["cut"] == {"rel": SHORT1["rel"]}
    assert s1["walker"]["words"] == {k: SHORT1[k] for k in ("title", "description", "tags")}
    assert (s1["words_from"], s1["walker_words_available"]) == ("walker", True)


def test_status_not_yet_sent_after_set_video_id(env, capsys, fake_walker):
    store_run(env)
    register(env)
    fake_walker(doc=doc())
    code, out = run(capsys, "set-video-id", str(env.target), VID, "--source", str(env.src))
    assert code == 0, out
    r = ep1(status(capsys, env)[1])["run"]
    assert (r["words_from"], r["walker_sent"]) == ("walker", False)
    code, out = update(capsys, env, "--execute")
    assert code == 0, out
    r = ep1(status(capsys, env)[1])["run"]
    assert (r["words_from"], r["walker_sent"]) == ("walker", True)


def test_status_one_call_per_run(env, capsys, fake_walker):
    store_run_shorts(env)
    store_run_shorts(env, "ep2")
    bin_dir = fake_walker(doc=doc(shorts=[SHORT1, SHORT2]))
    code, out = status(capsys, env)
    assert code == 0, out
    got = calls(bin_dir)
    assert len(got) == 2
    assert sorted(Path(c[c.index("--walker") + 1]).name for c in got) == ["ep1", "ep2"]


def test_status_walker_failure_is_a_note(env, capsys, fake_walker):
    store_run(env)
    live(env, "walker")
    fake_walker(code=2, doc="", stderr="Error: no such run\n")
    code, out = status(capsys, env)
    assert code == 0, out
    r = ep1(out)["run"]
    assert (r["words_from"], r["walker_words_available"], r["walker_sent"]) == ("walker", False, None)
    assert r["walker"]["note"].startswith(PREFIX + "walker publish refused")


@pytest.mark.parametrize("case", ["walker_fails", "store_unread", "unreadable", "publish_doc_no_walker"])
def test_status_unknown_is_never_metatube(env, capsys, fake_walker, case):
    """Walker could not be asked, or refused: an item without a row is `unknown`, so the skill never drafts it."""
    store_run(env, publish_doc=case == "publish_doc_no_walker")
    if case == "walker_fails":
        fake_walker(code=2, doc="", stderr="Error: the store did not answer\n")
    elif case == "store_unread":
        fake_walker(doc=doc(store={"configured": True, "read": False}))
    elif case == "unreadable":
        fake_walker(doc=doc(words="unreadable", video=None, problems=["publish/en/publish.yaml: bad"]))
    code, out = status(capsys, env)
    assert code == 0, out
    r = ep1(out)["run"]
    assert (r["words_from"], r["walker_words_available"], r["walker_sent"]) == ("unknown", False, None)
    assert r["walker"]["note"].startswith(PREFIX)


NO_SHORT2 = {"run": [], "video": [], "playlist": [], "shorts": {"2": ["Short 2 has no words in publish.yaml"]}}


def test_status_short_without_walker_words_is_unknown(env, capsys, fake_walker):
    """Walker's words are ok but it has none for Short 2: the Short is `unknown`, never MetaTube's to draft."""
    store_run_shorts(env)
    fake_walker(doc=doc(shorts=[SHORT1], problems=["Short 2 has no words in publish.yaml"], problems_by=NO_SHORT2))
    code, out = status(capsys, env)
    assert code == 0, out
    s1, s2 = ep1(out)["shorts"]
    assert (s1["words_from"], s1["walker_words_available"]) == ("walker", True)
    assert (s2["words_from"], s2["walker_words_available"], s2["walker_sent"]) == ("unknown", False, None)
    assert s2["walker"]["refusal"] == "not publishable: Short 2 has no words in publish.yaml"
    assert "refusal" not in s1["walker"]


def test_set_video_id_short_without_walker_words_refused(env, capsys, fake_walker):
    """A hand-uploaded Short Walker has no words for is refused, never recorded on MetaTube's draft."""
    store_run_shorts(env)
    row(env.db_url, "UCa", "ep1", "en", R1, short=2, sidecar={"title": "MetaTube's draft", "category_id": "28"})
    fake_walker(doc=doc(shorts=[SHORT1], problems=["Short 2 has no words in publish.yaml"], problems_by=NO_SHORT2))
    code, out = run(capsys, "set-video-id", str(short_target(env, 2)), "short2ID001", "--source", str(env.src))
    assert code == 1, out
    assert out["error"] == PREFIX + "not publishable: Short 2 has no words in publish.yaml"
    with psycopg.connect(env.db_url, autocommit=True) as c:
        got = c.execute("SELECT post_id, words FROM metatube.publication WHERE short_number = 2").fetchall()
    assert got == [(None, "metatube")]


def test_status_live_metatube_row_stays_metatube_when_walker_fails(env, capsys, fake_walker):
    store_run(env)
    live(env, "metatube", sidecar={**OLD, "category_id": "28"})
    fake_walker(code=2, doc="", stderr="Error: no such run\n")
    r = ep1(status(capsys, env)[1])["run"]
    assert (r["words_from"], r["walker_words_available"]) == ("metatube", False)


def playlist_draft(capsys, env, *extra):
    return run(capsys, "playlist-draft", str(env.src), "--walker", *extra)


def test_playlist_draft_walker_uses_walker_playlist(env, capsys, fake_walker):
    from metatube_helper.config import DEFAULTS

    save_config(Config(channel_id="UCa", defaults={**DEFAULTS, "privacy": "unlisted"}))
    store_run(env)
    bin_dir = fake_walker(doc=doc(playlist={"title": "Cube in practice", "description": "The series, step by step."}))
    code, out = playlist_draft(capsys, env)
    assert code == 0, out
    assert out["playlist"] == {"title": "Cube in practice", "description": "The series, step by step.",
                               "privacy": "unlisted", "id": None, "added": []}
    assert out["words_from"] == "walker"
    got = calls(bin_dir)
    assert len(got) == 1 and R1 in got[0] and Path(got[0][got[0].index("--walker") + 1]).name == "ep1"
    assert status(capsys, env)[1]["playlist"]["title"] == "Cube in practice"


@pytest.mark.parametrize("by,said", [
    ({"playlist": ["the playlist has no description"]}, "the playlist has no description"),
    ({"run": ["the gates could not be read"]}, "the gates could not be read"),
])
def test_playlist_draft_walker_playlist_problem_refused(env, capsys, fake_walker, by, said):
    store_run(env)
    problems_by = {"run": [], "video": [], "playlist": [], "shorts": {}, **by}
    fake_walker(doc=doc(problems=[said], problems_by=problems_by))
    code, out = playlist_draft(capsys, env)
    assert code == 1
    assert out["error"] == PREFIX + "the playlist's words are not ready: " + said
    assert out["walker"]["problems"] == [said]
    assert status(capsys, env)[1]["playlist"] is None


def test_playlist_draft_walker_without_playlist_refused(env, capsys, fake_walker):
    store_run(env)
    fake_walker(doc=doc(playlist=None))
    code, out = playlist_draft(capsys, env)
    assert code == 1 and out["error"] == PREFIX + "the playlist's words are not ready: Walker gave no playlist"


def test_playlist_draft_walker_without_privacy_refused(env, capsys, fake_walker):
    from metatube_helper.config import DEFAULTS

    save_config(Config(channel_id="UCa", defaults={**DEFAULTS, "privacy": ""}))
    store_run(env)
    fake_walker(doc=doc())
    code, out = playlist_draft(capsys, env)
    assert code == 1 and out["error"].startswith("set defaults.privacy (metatube-helper config set defaults.privacy")
    assert status(capsys, env)[1]["playlist"] is None


def test_playlist_draft_walker_without_walker_refused(env, capsys):
    store_run(env)
    code, out = playlist_draft(capsys, env)
    assert code == 1
    assert out["error"] == PREFIX + "the playlist's words are not ready: walker is not on the PATH"

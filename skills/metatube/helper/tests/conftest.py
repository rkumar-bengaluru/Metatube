"""Isolation for every test: MetaTube's config, Walker's folder and the cache live under tmp_path; nothing may run
ytstudio, ytstudio's Python or `uv tool dir`. Fixtures for the `docker` tests (Walker's walker-store compose stack:
Postgres on 127.0.0.1:55432, Azurite on 127.0.0.1:51000) skip when the stack is down."""

import json
import os
import re
import shutil
import socket
import subprocess
import sys
import uuid
from pathlib import Path
from types import SimpleNamespace

import pytest

from metatube_helper import channel, cli, walker_publish, ytstudio

PG_PORT = 55432
PG_ADMIN = f"postgresql://postgres:walker@127.0.0.1:{PG_PORT}/walker"
AZURITE_PORT = 51000
# Azurite's published development account key (the same for every Azurite install), not a secret.
AZURITE = ("DefaultEndpointsProtocol=http;AccountName=devstoreaccount1;"
           "AccountKey=Eby8vdM02xNOcqFlqUwJPLlmEtlCDXJ1OUzFT50uSRZ6IFsuFq2UVErCz4I6tq/K1SZFPTOtr/KBHBeksoGMGw==;"
           f"BlobEndpoint=http://127.0.0.1:{AZURITE_PORT}/devstoreaccount1;")
WALKER_0001 = Path(__file__).parent / "fixtures" / "walker_0001.sql"
SECRET_VARS = ("WALKER_STORE_URL", "WALKER_BLOB_URL", "WALKER_BLOB_CONNECTION", "WALKER_BLOB_CONTAINER",
               "AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET")
FAKE_YTSTUDIO_PYTHON = Path("/nonexistent/ytstudio-cli/python")
_YT_SCRIPT = re.compile(r"yt_.*\.py", re.IGNORECASE)


# 0.6.1 tests that run the installed ytstudio for real (a dry-run upload): marked `real_ytstudio` here, by name, so
# their files stay as they were. They run only with METATUBE_REAL_YTSTUDIO=1, and then the guard lets through only
# `ytstudio videos upload` without --execute.
REAL_YTSTUDIO_TESTS = {"test_ytstudio_dry_run_accepts_examples"}
REAL_YTSTUDIO_ENV = "METATUBE_REAL_YTSTUDIO"


def pytest_collection_modifyitems(config, items):
    enabled = os.environ.get(REAL_YTSTUDIO_ENV) == "1"
    skip = pytest.mark.skip(reason=f"runs the real ytstudio; set {REAL_YTSTUDIO_ENV}=1 to run it")
    for item in items:
        if getattr(item, "originalname", item.name) in REAL_YTSTUDIO_TESTS:
            item.add_marker(pytest.mark.real_ytstudio)
        if item.get_closest_marker("real_ytstudio") and not enabled:
            item.add_marker(skip)


@pytest.fixture(autouse=True)
def isolated_env(tmp_path, monkeypatch):
    """MetaTube's config, Walker's folder and MetaTube's cache under tmp_path; no store secret from the machine."""
    monkeypatch.setenv("METATUBE_CONFIG", str(tmp_path / "_metatube" / "config.yaml"))
    monkeypatch.setenv("WALKER_HOME", str(tmp_path / "_walker"))
    monkeypatch.setenv("METATUBE_CACHE", str(tmp_path / "_cache"))
    for name in SECRET_VARS:
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(cli, "_PROFILE", None)  # each test starts as a new process


def _dry_run_upload(argv) -> bool:
    """`ytstudio videos upload ...` without --execute: what a `real_ytstudio` test may run."""
    if isinstance(argv, (str, bytes)):
        return False
    items = [str(x) for x in argv]
    return (len(items) >= 3 and Path(items[0]).stem.lower() == "ytstudio" and items[1:3] == ["videos", "upload"]
            and "--execute" not in items)


def _forbidden(argv) -> bool:
    if isinstance(argv, (str, bytes)):
        text = argv.decode() if isinstance(argv, bytes) else argv
        return "ytstudio" in text or bool(_YT_SCRIPT.search(text)) or "uv tool dir" in text
    items = [str(x) for x in argv]
    if not items:
        return False
    if Path(items[0]).stem.lower() == "ytstudio":
        return True
    if any(_YT_SCRIPT.fullmatch(Path(i).name) for i in items):
        return True
    return [Path(items[0]).stem.lower(), *items[1:3]] == ["uv", "tool", "dir"]


@pytest.fixture(autouse=True)
def no_youtube(monkeypatch, request):
    """Any test that would run ytstudio, a `yt_*.py` script or `uv tool dir` fails; other commands run for real.

    `ytstudio_python` answers a fake path, unless the test replaced `subprocess.run` with its own fake (then the real
    lookup runs against that fake, which is safe)."""
    real_run = subprocess.run
    real_python = ytstudio.ytstudio_python

    real_allowed = (request.node.get_closest_marker("real_ytstudio") is not None
                    and os.environ.get(REAL_YTSTUDIO_ENV) == "1")

    def guard(argv, *args, **kwargs):
        if _forbidden(argv) and not (real_allowed and _dry_run_upload(argv)):
            raise AssertionError("test tried to run ytstudio")
        return real_run(argv, *args, **kwargs)

    def fake_python():
        if ytstudio.subprocess.run is not guard:
            return real_python()
        return FAKE_YTSTUDIO_PYTHON

    monkeypatch.setattr(ytstudio.subprocess, "run", guard)
    monkeypatch.setattr(ytstudio, "ytstudio_python", fake_python)
    channel.forget()  # each test starts as a new process: no channel asked yet
    yield
    channel.forget()


def without_walker(path: str) -> str:
    """`path` without the folders that hold a `walker` command; every other folder (uv, git, docker) stays."""
    return os.pathsep.join(d for d in path.split(os.pathsep) if d and shutil.which("walker", path=d) is None)


@pytest.fixture(autouse=True)
def no_real_walker(monkeypatch):
    """No test sees the machine's own `walker`: only the one `fake_walker` puts first on the PATH. `walker_publish`'s
    caches are empty before and after every test (each test is a new process)."""
    monkeypatch.setenv("PATH", without_walker(os.environ.get("PATH", "")))
    walker_publish.forget()
    yield
    walker_publish.forget()


@pytest.fixture
def walker_dir_with(tmp_path):
    """Write `config.yaml` and/or `.env` text into the isolated Walker folder; returns the folder."""
    home = tmp_path / "_walker"

    def write(config: str | None = None, env: str | None = None) -> Path:
        home.mkdir(parents=True, exist_ok=True)
        if config is not None:
            (home / "config.yaml").write_text(config, encoding="utf-8", newline="\n")
        if env is not None:
            (home / ".env").write_text(env, encoding="utf-8", newline="\n")
        return home

    return write


def _port_open(port: int) -> bool:
    try:
        socket.create_connection(("127.0.0.1", port), timeout=1).close()
        return True
    except OSError:
        return False


def _fresh_database():
    """A fresh database on 127.0.0.1:55432, dropped afterwards; skips when Postgres is not up."""
    if not _port_open(PG_PORT):
        pytest.skip(f"no Postgres on 127.0.0.1:{PG_PORT} (Walker's walker-store compose stack)")
    import psycopg

    name = f"metatube_test_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    try:
        yield f"postgresql://postgres:walker@127.0.0.1:{PG_PORT}/{name}"
    finally:
        with psycopg.connect(PG_ADMIN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


@pytest.fixture
def pg_url():
    """A fresh database on 127.0.0.1:55432, dropped afterwards; skips when Postgres is not up."""
    yield from _fresh_database()


@pytest.fixture
def pg_url_2():
    """A second fresh database, beside `pg_url`, for a test that compares two stores."""
    yield from _fresh_database()


@pytest.fixture
def blob_conn():
    """(Azurite connection string, a fresh container name), the container deleted afterwards; skips when Azurite
    is not up."""
    if not _port_open(AZURITE_PORT):
        pytest.skip(f"no Azurite on 127.0.0.1:{AZURITE_PORT} (Walker's walker-store compose stack)")
    from azure.storage.blob import BlobServiceClient

    name = f"mt{uuid.uuid4().hex[:12]}"
    svc = BlobServiceClient.from_connection_string(AZURITE)
    svc.create_container(name)
    try:
        yield AZURITE, name
    finally:
        svc.delete_container(name)


def migrate_walker(url: str) -> None:
    """Apply Walker's 0001 (the contract's DDL) to the database at `url`."""
    import psycopg

    with psycopg.connect(url, autocommit=True) as conn:
        with conn.transaction():
            conn.execute(WALKER_0001.read_text(encoding="utf-8"))


@pytest.fixture
def configured_store(walker_dir_with, pg_url, blob_conn):
    """`store: {}` in Walker's config.yaml, its .env naming the test database and container, both schemas migrated."""
    from metatube_helper.store.rows import PgStore

    conn, container = blob_conn
    home = walker_dir_with(
        config="store: {}\n",
        env=f'WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION="{conn}"\nWALKER_BLOB_CONTAINER={container}\n',
    )
    store = PgStore(pg_url)
    try:
        store.migrate()
    finally:
        store.close()
    migrate_walker(pg_url)
    return SimpleNamespace(db_url=pg_url, blob_connection=conn, container=container, home=home)


# The fake `walker`: its answers come from `walker.json` beside it.
_FAKE_WALKER = """import json, sys, time
from pathlib import Path

here = Path(__file__).resolve().parent
cfg = json.loads((here / "walker.json").read_text(encoding="utf-8"))
args = sys.argv[1:]
if args == ["--version"]:
    print("walker, version " + cfg["version"])
    sys.exit(0)
with open(here / "calls.jsonl", "a", encoding="utf-8") as f:
    f.write(json.dumps(args) + "\\n")
time.sleep(cfg["sleep"])
if cfg["stderr"]:
    sys.stderr.write(cfg["stderr"])
sys.stdout.reconfigure(encoding="utf-8")
doc = cfg["doc"]
print(doc if isinstance(doc, str) else json.dumps(doc, ensure_ascii=False))
sys.exit(cfg["code"])
"""


def walker_doc(**over) -> dict:
    """A valid `walker publish --json` answer (Walker 2.7.0's key order); `over` replaces top-level keys."""
    doc = {
        "run": "20261218-101500",
        "lang": "en",
        "cut": {"rel": "video/aevis-cinematic.mp4", "sha256": "a" * 64},
        "video": {"title": "AEVIS in five minutes", "description": "What AEVIS does.", "tags": ["aevis", "demo"]},
        "words": "ok",
        "shorts": [
            {"number": 1, "rel": "video/shorts/aevis-short.mp4", "title": "Short one", "description": "One.",
             "tags": ["aevis"]},
            {"number": 2, "rel": "video/shorts/aevis-short-2.mp4", "title": "Short two", "description": "Two.",
             "tags": ["aevis"]},
        ],
        "playlist": {"title": "AEVIS in practice", "description": "The series."},
        "approved": {"words": True, "final": True, "shorts": True},
        "store": {"configured": True, "read": True},
        "problems": [],
        "problems_by": {"run": [], "video": [], "playlist": [], "shorts": {"1": [], "2": []}},
        "warnings": [],
    }
    doc.update(over)
    return doc


@pytest.fixture
def fake_walker(tmp_path, monkeypatch):
    """`make(version, doc, code, stderr, sleep)` writes a fake `walker` into `<tmp>/bin` (first on the PATH): it
    prints its version for `--version`, else appends its argv to `bin/calls.jsonl`, sleeps, writes `stderr`, prints
    `doc` as JSON (a str as it is) and exits `code`. Returns the bin folder. `locate`'s and `ask`'s caches start empty."""
    bin_dir = tmp_path / "bin"

    def make(version="2.7.0", doc=None, code=0, stderr="", sleep=0.0) -> Path:
        bin_dir.mkdir(parents=True, exist_ok=True)
        cfg = {"version": version, "doc": walker_doc() if doc is None else doc, "code": code, "stderr": stderr,
               "sleep": float(sleep)}
        (bin_dir / "walker.json").write_text(json.dumps(cfg, ensure_ascii=False), encoding="utf-8")
        body = _FAKE_WALKER
        (bin_dir / "walker.py").write_text(body, encoding="utf-8", newline="\n")
        if sys.platform == "win32":
            (bin_dir / "walker.cmd").write_text(f'@"{sys.executable}" "%~dp0walker.py" %*\r\n', encoding="utf-8")
        else:
            exe = bin_dir / "walker"
            exe.write_text(f"#!{sys.executable}\n" + body, encoding="utf-8", newline="\n")
            exe.chmod(0o755)
        monkeypatch.setenv("PATH", str(bin_dir) + os.pathsep + os.environ.get("PATH", ""))
        walker_publish.forget()  # a second make, or one after a command asked: a new process would look again
        return bin_dir

    return make

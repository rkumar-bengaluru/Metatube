"""Make `metatube.yaml` here: the export of `seed_v1` by MetaTube 0.7.1's code (see README.md).

Run it from the uv project of the pre-change helper (a worktree of f733040):
    uv run python <this file> <that helper> <out dir> <this helper>
A scratch database on 127.0.0.1:55432 is seeded by this helper's `seed_v1` and Walker's 0001 (in a subprocess of this
helper's uv project), `store export` runs with the pre-change code, and the database is dropped."""

import os
import subprocess
import sys
import tempfile
import uuid
from pathlib import Path

import psycopg

ADMIN = "postgresql://postgres:walker@127.0.0.1:55432/walker"
EPISODES = [f"ep{i}" for i in range(1, 7)]


def main(exporter: Path, out: Path, seeder: Path) -> None:
    sys.path.insert(0, str(exporter / "src"))
    name = f"metatube_golden_{uuid.uuid4().hex[:10]}"
    with psycopg.connect(ADMIN, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
    url = f"postgresql://postgres:walker@127.0.0.1:55432/{name}"
    try:
        seed = (f"import sys; sys.path.insert(0, 'tests'); from store_seed import seed_v1; "
                f"from conftest import migrate_walker; seed_v1({url!r}); migrate_walker({url!r})")
        subprocess.run(["uv", "run", "python", "-c", seed], cwd=seeder, check=True)
        tmp = Path(tempfile.mkdtemp())
        os.environ["METATUBE_CONFIG"] = str(tmp / "_metatube" / "config.yaml")
        os.environ["WALKER_HOME"] = str(tmp / "_walker")
        os.environ["METATUBE_CACHE"] = str(tmp / "_cache")
        (tmp / "_walker").mkdir(parents=True)
        (tmp / "_walker" / "config.yaml").write_text("store: {}\n", encoding="utf-8")
        (tmp / "_walker" / ".env").write_text(f"WALKER_STORE_URL={url}\nWALKER_BLOB_CONNECTION=x\n", encoding="utf-8")
        from metatube_helper import cli
        from metatube_helper.config import Config, save_config

        save_config(Config(channel_id="UCa"))
        src = tmp / "sub" / ".walker" / "series" / "ser"
        src.mkdir(parents=True)
        (src / "series.yaml").write_text(f"format: walker/0.2\nseries: {{name: ser}}\nepisodes: [{', '.join(EPISODES)}]"
                                         f"\nproject: {{walked_tag: v1}}\n", encoding="utf-8")
        for ep in EPISODES:
            (src / ep).mkdir()
            (src / ep / "walker.yaml").write_text("format: walker/0.2\n", encoding="utf-8")
        assert cli.main(["store", "export", str(src)]) == 0
        out.mkdir(parents=True, exist_ok=True)
        (out / "metatube.yaml").write_bytes((src / "metatube.yaml").read_bytes())
    finally:
        with psycopg.connect(ADMIN, autocommit=True) as admin:
            admin.execute(f'DROP DATABASE IF EXISTS "{name}" WITH (FORCE)')


if __name__ == "__main__":
    main(Path(sys.argv[1]), Path(sys.argv[2]), Path(sys.argv[3]))

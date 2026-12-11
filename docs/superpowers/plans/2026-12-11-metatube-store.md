# MetaTube on the shared store: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** On a Walker source, when `~/.walker/config.yaml` has `store:`, MetaTube keeps its sidecars, video ids, pins
and playlists in the `metatube` Postgres schema (keyed by YouTube channel), reads Walker's runs from the `walker`
schema and their files from the blob container, refuses YouTube writes through a profile logged in to another
channel, and fetches and reports YouTube analytics. Plain folders, and Walker sources without a store, work exactly
as in 0.6.1.

**Architecture:** A new package `metatube_helper/store/` (settings, migrations, the `metatube` and `walker` row
clients, the blob cache, the store-mode resolver, import/export, analytics) behind the existing `cli.py`. Store mode
is decided once per command (`store.mode.store_for(folder)`); in store mode the CLI swaps where the manifest and
sidecars are loaded from and saved to, and keeps every other line of its logic (episode decisions, playlist
planning, lint). Channel identity comes from a small script run under ytstudio's own Python (`yt_channel.py`,
as `yt_captions.py` does), never from ytstudio's files. Analytics use `ytstudio analytics query` and, for retention,
`yt_analytics.py` under ytstudio's Python.

**Tech Stack:** Python >= 3.12, psycopg 3 (`psycopg[binary]>=3.2`), `azure-storage-blob>=12.20`, ruamel.yaml,
pydantic, pytest, ytstudio-cli 0.5.0 (subprocess and its Python), uv. Postgres 16 and Azurite from Walker's
`walker-store` compose project for the `docker` tests.

**Spec:** Walker's `docs/design/specs/2026-12-11-shared-store-design.md` (sections 2-5, 8, 10, 11, 13, 14), and the
contract MetaTube reads: Walker's `docs/reference/store-schema.md` (schema version 1, compat 1). Both are in the
Walker repo (`C:/2026/rkumar/Walker-wt/store/` on the maintainer's Windows machine); read them before Task 1.

## Global Constraints

- Branch `feat/store` in the worktree `C:/2026/rkumar/Metatube-wt/store`; never switch branches; never touch
  `C:/2026/rkumar/Metatube`. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Helper in `skills/metatube/helper/`; run tests there: `uv run pytest -q` (all of them; the `docker` ones skip when
  Postgres on 127.0.0.1:55432 is down) and `uv run pytest -q -m docker`. The 0.6.1 tests keep passing unchanged.
- The version stays 0.6.1 in `pyproject.toml` and `.claude-plugin/plugin.json`: the 0.7.0 bump is the release's.
- MetaTube never imports Walker. It reads `walker`'s tables against `store-schema.md` only: the natural key
  `(subject, series, episode, lang, run_id)`, `run.synced_at IS NOT NULL`, `run.started_at`, `stored_file(role,
  rel_path, bytes, sha256, blob_key)`, `short(number, title, hook, why, from_s, to_s, file_id)`, `run_doc` name
  `timeline`. It needs `walker` version >= 1 and compat == 1, and refuses otherwise naming `walker store migrate`.
- Walker reads `metatube.yt_video(subject, series, episode, lang, run_id, video_id)`: keep that table name and those
  columns and meanings in every migration.
- Store mode = `store:` present (any mapping, even `{}`) in `<walker dir>/config.yaml`, where `<walker dir>` is
  `$WALKER_HOME` else `~/.walker`, AND the folder is a Walker source (`walker.detect` is `series` or `single`). A
  plain folder is file mode always; no `store:` is file mode always, and then no store module is imported.
- Secrets: `WALKER_STORE_URL`, `WALKER_BLOB_URL`, `WALKER_BLOB_CONNECTION`, `WALKER_BLOB_CONTAINER` (default
  `walker`) from the environment, else from `<walker dir>/.env` (`NAME=value`, optional `export `, first line
  wins). Never printed: errors name the variable and the exception type; blob messages pass through `redact`
  (`sig=<hidden>`, `AccountKey=<hidden>`); a Postgres message is never echoed (it can carry the URL).
- `metatube.schema_version(version, compat, applied_at)`, one row; 0001 inserts `(1, 1, now())`; later migrations
  set `version`. MetaTube needs `version >= <number of its migration files>` and `compat == 1`; no upper bound.
  Migrations run under `pg_advisory_lock(hashtext('metatube.migrate'))`, each file in one transaction.
- One connection per process, opened lazily (autocommit for reads, a transaction per write), as Walker's `PgRows`.
- Blob keys `sha256/<first two hex>/<sha256>`; a downloaded file is checked against `stored_file.sha256` before use.
- Cache for fetched files: `$METATUBE_CACHE` else `~/.cache/metatube`, laid out `blobs/sha256/<2 hex>/<sha256><ext>`.
- Channels: every `yt_video`, `yt_pin`, `yt_playlist` row has `channel_id` (`UC...`). A write to YouTube (update,
  upload, playlist create/add, analytics fetch) for a row needs the profile's live channel (from `yt_channel.py`,
  asked once per process just before the first such call) to equal the row's `channel_id`; otherwise exit 1 with
  `this is channel <row title> (<row id>); profile <p> is logged in to <title> (<id>)`. Nothing reads the machine.
- `--channel CHANNEL_ID` on `walker-status`, `store import`, `store export`, `analytics report`, `write-sidecar`:
  default `config.channel_id`, else the profile's live channel.
- `--profile NAME` on every subcommand (a shared parent parser, after the subcommand name, so the skill's
  `allowed-tools` patterns still match); default `config.ytstudio_profile`.
- Guardrails unchanged: no `--execute` without the user's yes; a `video_id` is never changed or removed (the
  trigger backs it); sidecars only through `write-sidecar`; MetaTube never reads, prints or copies OAuth client
  secrets or ytstudio tokens (`yt_channel.py`/`yt_analytics.py` go through `ytstudio.services`).
- In store mode MetaTube never falls back to the files when the store is unreachable or not migrated: every
  command on a Walker source exits 1 with `the shared store cannot be used: <reason>; run metatube-helper store
  status`, and writes no manifest or sidecar file.
- Tests never write under the real `~/.walker` or MetaTube's real config, and never run `ytstudio` or ytstudio's
  Python (an autouse guard fails any test that tries).
- Every subcommand prints exactly one JSON object (`cli._emit` / `cli._error`).

## Review Focus

1. An upload succeeds on YouTube and the database write after it fails (store dropped, trigger, unique clash) →
   the new video id is never lost: it is written to the local sidecar when the run folder is here, kept in
   `<cache>/recovered/<stem>.yaml`, and named in the error with the `set-video-id` line to run (test in Task 8).
2. The store is configured but unreachable, or `metatube`/`walker` is unmigrated → `walker-status`,
   `write-sidecar`, `set-video-id`, `playlist*` on a Walker source exit 1 naming `store status` and leave
   `metatube.yaml` and every sidecar file byte-identical (tests in Tasks 5 and 6).
3. One render published on two channels: rows for channel A and B coexist; a profile logged in to B runs `update`
   on A's row → refused naming A, and no ytstudio write argv is run (test in Task 8).
4. `store import` run twice, or after a sidecar file was edited → the second run reports every row `unchanged`;
   a file that differs from its stored row is `conflict` and the row is not overwritten (test in Task 7).
5. A pruned run of a Hinglish cut with Shorts (`video/hi/<run>/<stem>-hi.mp4`, `shorts/<stem>-hi-short-2.mp4`)
   → `key_from_path` and the store resolver pick `video/<stem>-hi.mp4` and Short 2, and the fetched file matches its
   sha256 (tests in Tasks 4 and 5).

---

## File structure

```
skills/metatube/helper/
  pyproject.toml                         modify: psycopg[binary], azure-storage-blob; docker marker
  src/metatube_helper/
    cli.py                               modify: --profile parent, store mode switches, new subcommands
    walker.py                            modify: RunVideo kw-only store fields; choose_run by started_at
    episodes.py                          modify: resolve() takes injected candidates (store mode)
    channel.py                           create: live channel of a profile; the write check
    yt_channel.py                        create: run by ytstudio's Python; prints {channel_id, title}
    yt_analytics.py                      create: run by ytstudio's Python; retention curve of one video
    store/__init__.py                    create
    store/settings.py                    create: config.yaml `store:` + .env keys; redact; sas_days_left
    store/migrations/0001_metatube.sql   create
    store/rows.py                        create: PgStore (connection, migrate, version checks, metatube rows)
    store/walker_read.py                 create: WalkerRun reads from the `walker` schema
    store/blobs.py                       create: head/get + the sha-checked cache
    store/keys.py                        create: YtKey; key_from_path
    store/mode.py                        create: store_for(folder) -> StoreContext | None
    store/source.py                      create: store-mode candidates and manifest load/save
    store/transfer.py                    create: import plan/apply, export, consistency check
    store/analytics.py                   create: fetch planning + parsing; report
  tests/
    conftest.py                          create: isolation + no-YouTube guard + pg/azurite fixtures
    fixtures/walker_0001.sql             create: copy of Walker 1.0.0's 0001_walker.sql (the contract's DDL)
    store_seed.py                        create: seed_walker_run(), seed blobs
    test_store_settings.py, test_store_schema.py, test_channel.py, test_store_walker.py,
    test_store_mode.py, test_store_sidecars.py, test_store_transfer.py, test_store_publish.py,
    test_store_playlists.py, test_analytics.py, test_analytics_report.py
docs/reference/store-schema.md           create: MetaTube's contract for the `metatube` schema (Studio reads it)
skills/metatube/SKILL.md, README.md, skills/metatube/references/{cli-contract,sidecar-schema}.md   modify
```

---

### Task 1: Store settings, dependencies, test isolation

**Files:**
- Modify: `skills/metatube/helper/pyproject.toml` (deps, `[tool.pytest.ini_options] markers = ["docker: needs the walker-store compose stack"]`), `uv.lock` (`uv lock`)
- Create: `src/metatube_helper/store/__init__.py`, `src/metatube_helper/store/settings.py`
- Create: `tests/conftest.py`
- Test: `tests/test_store_settings.py`

**Interfaces:**
- Produces:
  - `walker_dir() -> Path` (`$WALKER_HOME` else `~/.walker`)
  - `class StoreError(Exception)` (message safe to print)
  - `@dataclass StoreSettings: db_url: str; blob_url: str | None; blob_connection: str | None; container: str`
  - `configured() -> bool` (config.yaml has `store:`; reads YAML only, imports nothing else)
  - `load_settings() -> StoreSettings | None` (None when not configured; `StoreError` naming the missing variable)
  - `redact(message: str) -> str`, `sas_days_left(blob_url: str, now: datetime) -> int | None`, `server_label(db_url) -> str` (`host:port/db`)
  - conftest fixtures: autouse `isolated_env` (sets `METATUBE_CONFIG`, `WALKER_HOME`, `METATUBE_CACHE` under
    `tmp_path`; clears the four `WALKER_*` secret variables), autouse `no_youtube` (patches
    `metatube_helper.ytstudio.subprocess.run` to raise `AssertionError("test tried to run ytstudio")` for argv
    whose first item is `ytstudio` or ends in `yt_*.py`; tests that fake `run_ytstudio` are unaffected),
    `walker_dir_with` (a callable writing `config.yaml` and `.env` text into the isolated `WALKER_HOME`),
    `configured_store` (`store: {}` plus `.env` pointing at `pg_url` and `blob_conn`, both migrated: `metatube`
    by `PgStore.migrate`, `walker` from `fixtures/walker_0001.sql`; available from Task 2 on),
    `pg_url` (fresh database on 127.0.0.1:55432 as `postgres:walker`, dropped after; skips when the port is
    closed), `blob_conn` (Azurite connection string on 51000 plus a fresh container name, deleted after; skips when closed).

- [ ] **Step 1: Write the failing tests**

```python
def test_not_configured_without_store_key(tmp_path):            # no config.yaml, and config.yaml without store:
    assert configured() is False and load_settings() is None

def test_empty_store_mapping_is_configured(walker_dir_with):     # "store: {}\n"
    assert configured() is True

def test_env_wins_over_file_and_file_is_read(walker_dir_with, monkeypatch):
    # .env: WALKER_STORE_URL=postgresql://u:SECRET@h:5432/d, export WALKER_BLOB_CONNECTION=...; env sets STORE_URL
    s = load_settings()
    assert s.db_url == "<env value>" and s.blob_connection and s.container == "walker"

def test_missing_db_url_names_variable_never_value(walker_dir_with):
    with pytest.raises(StoreError) as e: load_settings()
    assert "WALKER_STORE_URL" in str(e.value) and "SECRET" not in str(e.value)

def test_container_from_azure_and_azurite_urls():
    # https://acct.blob.core.windows.net/walker?sig=x -> "walker"; http://127.0.0.1:51000/devstoreaccount1/c1?sig=x -> "c1"

def test_redact_and_sas_days_left():
    assert "SECRETSIG" not in redact("...sig=SECRETSIG&se=...") and "AccountKey=<hidden>" in redact("AccountKey=abc;")
    assert sas_days_left("https://a/c?se=2026-12-21T00:00:00Z", datetime(2026, 12, 11, tzinfo=UTC)) == 10

def test_server_label_hides_credentials():
    assert server_label("postgresql://u:pw@db.example:5432/walker?sslmode=require") == "db.example:5432/walker"

def test_isolation_points_away_from_real_home():
    assert not str(walker_dir()).startswith(str(Path.home() / ".walker"))
```

- [ ] **Step 2: Run** `uv run pytest tests/test_store_settings.py -q` → FAIL (module missing).
- [ ] **Step 3: Implement** `store/settings.py` (mirror Walker's `settings.py` without `machine`, `footage`,
  `auto_sync`); `conftest.py`; add `psycopg[binary]>=3.2` and `azure-storage-blob>=12.20` to `dependencies` (the
  skill runs `uv run --project` with no extras, so they are plain dependencies, imported only inside `store/`), then `uv lock`.
- [ ] **Step 4: Run** `uv run pytest -q` → all pass (the new guard must not break 0.6.1's tests; a test that
  trips it is a real YouTube call to fake).
- [ ] **Step 5: Commit** `feat(store): store settings from Walker's config and .env; test isolation`

---

### Task 2: The `metatube` schema, its client, `store migrate` and `store status`

**Files:**
- Create: `src/metatube_helper/store/migrations/0001_metatube.sql`, `src/metatube_helper/store/rows.py`
- Create: `tests/fixtures/walker_0001.sql` (Walker's `src/walker/store/migrations/0001_walker.sql` verbatim, with a
  first comment line naming its source and contract version), `docs/reference/store-schema.md`
- Modify: `src/metatube_helper/cli.py` (`store` subparser: `migrate`, `status`)
- Test: `tests/test_store_schema.py`

**Interfaces:**
- Consumes: `StoreSettings`, `StoreError`, `server_label`, `sas_days_left` (Task 1).
- Produces (in `store/rows.py`):
  - `COMPAT = 1`, `NEEDS = <count of migration files>`, `WALKER_NEEDS = 1`, `WALKER_COMPAT = 1`
  - `class PgStore: __init__(url: str); open(); close(); migrate() -> list[int]; schema(name: str) -> tuple[int, int] | None; check() -> None` (`check` refuses `metatube` older than NEEDS or compat != 1 naming `metatube-helper store migrate`, and `walker` missing/older/other compat naming `walker store migrate`)
  - `transaction() -> ContextManager[Cursor]` (one write transaction on the instance's connection)
  - `register_channel(channel_id: str, title: str) -> None` (upsert; title refreshed)
  - `channels() -> list[tuple[str, str]]`

The migration (exact DDL; the column set is the spec's section 5):

```sql
CREATE SCHEMA IF NOT EXISTS metatube;
CREATE TABLE metatube.schema_version (version integer NOT NULL, compat integer NOT NULL, applied_at timestamptz NOT NULL);
INSERT INTO metatube.schema_version VALUES (1, 1, now());
CREATE TABLE metatube.channel (channel_id text PRIMARY KEY, title text NOT NULL, added_at timestamptz NOT NULL DEFAULT now());
CREATE TABLE metatube.yt_video (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id text NOT NULL REFERENCES metatube.channel, video_id text UNIQUE,
  subject text NOT NULL, series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL,
  run_id text NOT NULL, short_number integer, sidecar jsonb NOT NULL,
  sidecar_updated_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (channel_id, subject, series, episode, lang, run_id, short_number));
CREATE TABLE metatube.yt_pin (channel_id text NOT NULL REFERENCES metatube.channel, subject text NOT NULL,
  series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL, pin_run text,
  blank_caption boolean NOT NULL DEFAULT false, PRIMARY KEY (channel_id, subject, series, episode, lang));
CREATE TABLE metatube.yt_playlist (channel_id text NOT NULL REFERENCES metatube.channel, subject text NOT NULL,
  series text NOT NULL, lang text NOT NULL, kind text NOT NULL CHECK (kind IN ('episodes', 'shorts')),
  playlist_id text UNIQUE, title text NOT NULL, description text NOT NULL, privacy text NOT NULL,
  added jsonb NOT NULL DEFAULT '[]', PRIMARY KEY (channel_id, subject, series, lang, kind));
CREATE TABLE metatube.yt_daily (video_id text NOT NULL, day date NOT NULL, views bigint, engaged_views bigint,
  minutes double precision, avd_s double precision, avp double precision, likes bigint, shares bigint,
  comments bigint, subs_gained bigint, fetched_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (video_id, day));
CREATE TABLE metatube.yt_traffic (video_id text NOT NULL, source text NOT NULL, views bigint NOT NULL,
  start_day date NOT NULL, end_day date NOT NULL, fetched_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (video_id, source));
CREATE TABLE metatube.yt_retention (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, video_id text NOT NULL,
  fetched_at timestamptz NOT NULL DEFAULT now(), views_at_fetch bigint, points jsonb NOT NULL);
```

plus a `BEFORE UPDATE OR DELETE` trigger `metatube.yt_video_guard()` on `yt_video` that raises when, with
`OLD.video_id IS NOT NULL`: the row is deleted; `NEW.video_id IS DISTINCT FROM OLD.video_id` unless
`current_setting('metatube.replace_video_id', true) = OLD.video_id` (set with `SET LOCAL` by `set-video-id
--replace-deleted` after YouTube confirmed the old video gone); or any of `channel_id, subject, series, episode,
lang, short_number` changes, or `run_id` changes from a non-empty value (`''` is "run unknown", from an imported
`live_run_missing` episode, and may be filled in once).

`docs/reference/store-schema.md`: the tables and columns above with one line of meaning each, the version rule
(as Walker's page words it), the trigger's rules, the natural key, and "who writes": only `metatube-helper`;
Walker reads `yt_video(subject, series, episode, lang, run_id, video_id)`; Studio reads every table.

- [ ] **Step 1: Write the failing tests** (all `@pytest.mark.docker`, using `pg_url`)

```python
def test_migrate_creates_schema_once(pg_url):
    s = PgStore(pg_url); assert s.migrate() == [1] and s.migrate() == [] and s.schema("metatube") == (1, 1)

def test_two_migrates_at_once_apply_each_file_once(pg_url):        # two threads, two PgStore instances
    assert sorted(r1 + r2) == [1]

def test_check_refuses_missing_walker_schema(pg_url):
    s = PgStore(pg_url); s.migrate()
    with pytest.raises(StoreError, match="walker store migrate"): s.check()

def test_check_refuses_other_compat(pg_url):                        # UPDATE metatube.schema_version SET compat = 2
    with pytest.raises(StoreError, match="update MetaTube"): s.check()

def test_newer_version_same_compat_is_fine(pg_url):                 # version 99, compat 1 -> check() passes

def test_trigger_refuses_changing_or_removing_a_video_id(pg_url):
    # insert row with video_id 'abc'; UPDATE video_id='xyz' -> psycopg.errors.RaiseException; DELETE -> raises;
    # UPDATE run_id='other' -> raises; UPDATE sidecar=... -> ok

def test_trigger_allows_replace_only_with_matching_setting(pg_url):
    # SET LOCAL metatube.replace_video_id = 'abc'; UPDATE video_id='xyz' -> ok; with 'zzz' -> raises

def test_unknown_run_may_be_filled_once(pg_url):                    # run_id '' -> '20261201-100000' ok; then again -> raises

def test_episode_rows_are_unique_despite_null_short_number(pg_url):  # second insert of same key, short_number NULL -> UniqueViolation

def test_connect_error_never_echoes_url(pg_url):
    with pytest.raises(StoreError) as e: PgStore("postgresql://u:SECRETPW@127.0.0.1:1/x").open()
    assert "SECRETPW" not in str(e.value) and "WALKER_STORE_URL" in str(e.value)

def test_store_status_json(pg_url, configured_store, capsys):       # cli: store status
    out = run(capsys, "store", "status")[1]
    assert out["server"] == "127.0.0.1:55432/<db>" and out["metatube"] == {"version": 1, "compat": 1, "usable": True}
    assert out["walker"]["usable"] is True and "container" in out and "password" not in json.dumps(out)
```

- [ ] **Step 2: Run** `uv run pytest tests/test_store_schema.py -q -m docker` → FAIL.
- [ ] **Step 3: Implement** `rows.py` (`migrate` as Walker's: advisory lock, `_version`, one transaction per
  file, `UPDATE ... SET version` for files after 1); `store migrate` prints `{"applied": [...], "version": n}`;
  `store status` prints `server`, `metatube`, `walker` (each `{version, compat, usable, next_step?}`),
  `container` (`{"reachable": bool, "reason"?}` via a HEAD on a key that does not exist), `sas_days_left` (null
  without a SAS URL), `channels` (registered rows). Neither command needs a Walker source. Write the contract page.
- [ ] **Step 4: Run** `uv run pytest -q -m docker` → PASS; `uv run pytest -q` → PASS.
- [ ] **Step 5: Commit** `feat(store): the metatube schema, its migrations, store migrate and store status`

---

### Task 3: Channel identity from ytstudio's login, and the write check

**Files:**
- Create: `src/metatube_helper/yt_channel.py`, `src/metatube_helper/channel.py`
- Modify: `src/metatube_helper/ytstudio.py` (generalise `run_captions` into `run_ytstudio_python(script: str, args, profile)`; `run_captions` calls it), `src/metatube_helper/cli.py` (`--profile` parent parser on every subcommand; `auth-check` adds channel; `channel register`, `channel list`)
- Test: `tests/test_channel.py`

**Interfaces:**
- Produces:
  - `yt_channel.py`: `main(argv) -> int`; prints `{"channel_id": "UC...", "title": "..."}` from
    `ytstudio.services.get_data_service().channels().list(part="id,snippet", mine=True)`, or
    `{"error": "<type>: <message>"}` and exit 1; ytstudio's stdout chatter redirected to stderr (as `yt_captions.py`).
    `ytstudio status` prints only the channel title, so the id comes from here.
  - `@dataclass Channel: channel_id: str; title: str`
  - `channel.live_channel(profile: str) -> Channel` (memoised per profile per process; `RuntimeError` with ytstudio's message)
  - `channel.require_channel(row_channel: str, profile: str, titles: dict[str, str]) -> Channel` (raises
    `ChannelMismatch(row_channel, row_title, live: Channel, profile)` whose `str` is the Global Constraints sentence)
  - `channel.default_channel(profile: str, explicit: str | None) -> str` (explicit, else `config.channel_id`, else `live_channel(profile).channel_id`)
  - `cli._profile(a) -> str` (`a.profile or load_config().ytstudio_profile`)

- [ ] **Step 1: Write the failing tests** (ytstudio's Python faked by patching `ytstudio.run_ytstudio_python`)

```python
def test_live_channel_parses_script_output(monkeypatch):   # stdout '{"channel_id":"UCa","title":"A"}' -> Channel("UCa","A")
def test_live_channel_is_asked_once_per_profile(monkeypatch):    # two calls, one script run; another profile -> second run
def test_live_channel_error_raises_with_message(monkeypatch):    # {"error": "RefreshError: ..."} -> RuntimeError containing "ytstudio login"
def test_require_channel_refuses_other_channel(monkeypatch):
    with pytest.raises(ChannelMismatch) as e: require_channel("UCa", "work", {"UCa": "Alpha"})   # live is UCb "Beta"
    assert str(e.value) == "this is channel Alpha (UCa); profile work is logged in to Beta (UCb)"
def test_profile_flag_after_subcommand(capsys, monkeypatch):     # main(["auth-check", "--profile", "p2"]) -> profile p2 used
def test_auth_check_reports_channel_when_ok(capsys, monkeypatch):  # out["channel_id"] == "UCa" and out["channel_title"] == "A"
def test_channel_register_upserts(pg_url, configured_store, capsys, monkeypatch):   # docker; channel list shows it
def test_yt_channel_main_never_touches_files(monkeypatch, capsys):
    # patch ytstudio.services.get_data_service with a stub module in sys.modules; assert output JSON and that
    # builtins.open was not called with any path
```

- [ ] **Step 2: Run** `uv run pytest tests/test_channel.py -q` → FAIL.
- [ ] **Step 3: Implement.** `auth-check` keeps its contract and, when `status == "ok"`, adds `channel_id` and
  `channel_title` (null with `channel_error` when the script fails). `channel register` registers the profile's
  live channel in the store and prints it; `channel list` prints the store's `channel` rows (both need a configured
  store, not a Walker source).
- [ ] **Step 4: Run** `uv run pytest -q` → PASS.
- [ ] **Step 5: Commit** `feat: a profile's channel from ytstudio's own client; --profile; channel register`

---

### Task 4: Reading Walker's runs, keys from paths, the blob cache

**Files:**
- Create: `src/metatube_helper/store/walker_read.py`, `src/metatube_helper/store/keys.py`, `src/metatube_helper/store/blobs.py`
- Create: `tests/store_seed.py`
- Test: `tests/test_store_walker.py`

**Interfaces:**
- Consumes: `PgStore` (Task 2), `StoreSettings`, `redact` (Task 1); `walker.walker_home`, `walker.short_name`, `walker.LANG`, `walker.RUN_ID`.
- Produces:
  - `@dataclass(frozen=True) YtKey: subject: str; series: str; episode: str; lang: str; run_id: str; short_number: int | None`
  - `keys.key_from_path(path: Path, home: Path | None = None) -> YtKey | None` — parses
    `<home>/<subject>/[series/<series>/<episode>/]video/[<lang>/]<run_id>/[shorts/]<name>.(yaml|mp4)`; a flat run is
    `en`; `shorts/<x>-short.yaml` is 1, `-short-<n>` is n; anything else (not under the home, a non-run folder) is None
  - `@dataclass StoredFile: role: str; rel_path: str; bytes: int; sha256: str; blob_key: str`
  - `@dataclass StoredShort: number: int; title: str; hook: str; why: str; start: float | None; end: float | None; rel_path: str | None`
  - `@dataclass WalkerRun: key: YtKey (short_number None); started_at: datetime; files: list[StoredFile]; shorts: list[StoredShort]`
  - `walker_read.runs(store: PgStore, subject: str, series: str, episode: str, lang: str | None) -> list[WalkerRun]`
    (synced rows only; ordered by `started_at, run_id`; files and Shorts in one `REPEATABLE READ` read)
  - `walker_read.timeline(store, key: YtKey) -> dict | None` (`run_doc` `timeline` body, placeholders left as they are)
  - `walker_read.langs(store, subject, series) -> set[str]`
  - `blobs.Blobs` protocol (`head(key) -> int | None`, `get(key, dest: Path) -> None`), `AzureBlobs(settings)`,
    `blobs.cached(blobs: Blobs, f: StoredFile, suffix: str) -> Path` (cache path; downloads to `.part`, checks sha256
    and size, renames; a mismatch deletes the part and raises `StoreError` naming `rel_path`, never the URL)
  - `store_seed.seed_walker_run(conn, subject, series, episode, lang, run_id, files: dict[str, bytes], shorts=..., timeline=..., started_at=...)` and `seed_blobs(conn_str, container, files)` for later tasks' tests

- [ ] **Step 1: Write the failing tests**

```python
@pytest.mark.parametrize("rel,key", [
    ("cube/series/s1/ep1/video/en/20261201-100000/s1-ep1.yaml", YtKey("cube","s1","ep1","en","20261201-100000",None)),
    ("cube/series/s1/ep1/video/20261201-100000/s1-ep1.yaml",    YtKey("cube","s1","ep1","en","20261201-100000",None)),
    ("cube/series/s1/ep1/video/hi/20261201-100000/shorts/s1-ep1-hi-short-2.yaml", YtKey(...,"hi",...,2)),
    ("lazygit/video/en/20261201-100000/shorts/lazygit-v0.66.2-short.yaml", YtKey("lazygit","","","en","20261201-100000",1)),
])
def test_key_from_path(tmp_path, rel, key): assert key_from_path(tmp_path / rel, tmp_path) == key
def test_key_from_path_outside_home_is_none(tmp_path): ...       # a plain folder, and video/en/notarun/x.yaml

@pytest.mark.docker
def test_runs_reads_only_synced_and_orders_by_started_at(pg_url):
    # seed two runs: 20261201-230000 started 2026-12-01T17:30Z (+05:30), 20261201-200000 started 2026-12-01T19:00Z (-0)
    # plus one with synced_at NULL -> runs() returns the two, the later started_at last
def test_runs_carry_files_and_shorts(pg_url):                     # roles video/srt/short, Short 2's rel_path
def test_cached_fetch_checks_sha(blob_conn, tmp_path):            # docker: good blob -> file; bad sha -> StoreError, no file, no .part
def test_cached_fetch_reuses_cache(blob_conn):                    # second call does not call get (wrap Blobs)
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** `uv run pytest -q` and `-m docker` → PASS.
- [ ] **Step 5: Commit** `feat(store): read Walker's runs and files; keys from sidecar paths; a checked blob cache`

---

### Task 5: Store mode and `walker-status` from the store

**Files:**
- Create: `src/metatube_helper/store/mode.py`, `src/metatube_helper/store/source.py`
- Modify: `src/metatube_helper/walker.py` (`RunVideo` gains kw-only fields; `choose_run`), `src/metatube_helper/episodes.py` (`resolve` accepts a candidate provider), `src/metatube_helper/cli.py` (`_load_walker`, `_walker_states`, `cmd_walker_status`, `cmd_match`, `cmd_quota`)
- Test: `tests/test_store_mode.py`

**Interfaces:**
- Consumes: Tasks 1-4.
- Produces:
  - `RunVideo` new fields, all `field(default=None, kw_only=True)` so `ShortVideo`'s positional construction is
    unchanged: `started_at: datetime | None`, `video_key: str | None` (blob key), `srt_key: str | None`,
    `present: bool = True` (the video file is here), `synced: bool | None` (None in file mode). `choose_run`: when
    every candidate has `started_at`, the greatest `(started_at, run_id)`; else as today.
  - `@dataclass StoreContext: store: PgStore; blobs_settings: StoreSettings; channel: str; profile: str`
  - `mode.store_for(folder: Path, profile: str, channel: str | None) -> StoreContext | None` — None for a plain
    folder or no `store:`; otherwise opens and `check()`s the store, raising `StoreError` (the CLI turns it into the
    Global Constraints refusal).
  - `source.candidates(ctx, src: WalkerSource, episode: str | None, lang: str) -> tuple[list[RunVideo], list[ShortVideo], list[str]]`
    — the store's runs for the owner plus local run folders the store lacks (`synced=False`, with the warning
    `run <id> is only on this machine; walker sync sends it`); each `RunVideo.video` is the local path
    (`video_root/.../<run>/<stem>.mp4`, the stem by `run_stem` rules from the stored `rel_path`), `present` from
    the file system; `video_id` and `sidecar` (the local path when the file exists) from the run's `yt_video` row
    for `ctx.channel`; Shorts from `walker.short` with their row's `video_id`; a Short with a `yt_video` row holding a
    `video_id` but no stored Short is `missing=True`.
  - `episodes.resolve(src, m, lang="en", provider=None)`: `provider(episode, lang) -> (cands, shorts, warnings)`;
    None keeps today's folder scan.
  - `walker-status` payload in store mode adds `"store": {"channel": "UC...", "server": "host:port/db"}` and per run
    `present`, `synced`, `video_key`, `srt_key`; file mode payload is unchanged (no `store` key).

- [ ] **Step 1: Write the failing tests** (docker ones seed with `store_seed`; a source folder built in `tmp_path`
  as `test_cli.py` builds one; the config `channel_id` set to `UCa`)

```python
def test_file_mode_without_store_key(tmp_path, capsys):          # payload == 0.6.1's (compare with a golden built without the store)
def test_plain_folder_is_file_mode_even_with_store(...):          # discover/lint/update on a plain folder never open the store
@pytest.mark.docker
def test_status_lists_pruned_run_with_keys(...):                  # no local folder: run.present False, video_key == "sha256/..", status "ready"
def test_status_takes_video_ids_from_rows_of_its_channel(...):   # row UCa with video_id -> live; a UCb row only -> ready for --channel UCa
def test_status_latest_by_started_at_not_run_id(...):            # the Review Focus zone case picks the later started_at
def test_local_unsynced_run_is_listed_with_warning(...):          # local folder newer than every stored run -> chosen, synced False
def test_hinglish_pruned_run_with_shorts(...):                     # Review Focus 5: video path endswith "-hi.mp4", Short 2 from short row
def test_missing_short_kept_when_row_has_video_id(...):
def test_unreachable_store_refuses_and_writes_nothing(tmp_path, capsys):   # Review Focus 2
    # store: {} with WALKER_STORE_URL=postgresql://x:y@127.0.0.1:1/z; metatube.yaml bytes before == after
    code, out = run(capsys, "walker-status", str(src)); assert code == 1 and "store status" in out["error"]
def test_unmigrated_walker_schema_refuses(pg_url, ...):           # metatube migrated, walker not -> "walker store migrate"
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement**; `languages(src)` in store mode adds
  `walker_read.langs`. `match` and `quota` take their states through the same `_walker_states`.
- [ ] **Step 4: Run** `uv run pytest -q` and `-m docker` → PASS.
- [ ] **Step 5: Commit** `feat(store): store mode for Walker sources; walker-status from the store`

---

### Task 6: Sidecars in the store: `write-sidecar`, `set-video-id`

**Files:**
- Modify: `src/metatube_helper/store/source.py`, `src/metatube_helper/cli.py` (`cmd_write_sidecar`, `cmd_set_video_id`, `_source_holders`)
- Test: `tests/test_store_sidecars.py`

**Interfaces:**
- Consumes: `key_from_path`, `YtKey`, `StoreContext`, `live_channel`.
- Produces (in `store/source.py`):
  - `get_sidecar(ctx, key: YtKey, channel: str) -> tuple[dict, str | None] | None` (sidecar, video_id)
  - `put_sidecar(ctx, key: YtKey, channel: str, data: dict) -> None` (upsert by the unique key; refuses a
    `video_id` in `data` that differs from the row's with `LiveSidecarError`; `sidecar_updated_at = now()`)
  - `set_row_video_id(ctx, key, channel, video_id, replace_old: str | None = None) -> None` (with `replace_old`,
    `SET LOCAL metatube.replace_video_id = <old>` and `uploaded_at` dropped from the sidecar JSON; a unique clash on
    `video_id` raises `ValueError("video <id> is already recorded for <holder key>")`)
  - `sidecar_json(data: CommentedMap) -> dict` (plain JSON types; key order kept)
- Rules: in store mode, when the target path parses to a `YtKey`, `write-sidecar` lints as today, takes an existing
  `video_id` from the row (not the file), writes the row for `--channel` (default per Global Constraints), and then
  writes the file through `write_sidecar` only when the run folder exists. `set-video-id` writes the row of the
  profile's live channel (a pending row for that channel must exist: else `no sidecar for this video on channel
  <id>; write-sidecar --channel <id> first`), then the file when present. `--replace-deleted` keeps its
  `video_exists` check before touching the row. A path that does not parse is file mode, as today.

- [ ] **Step 1: Write the failing tests** (docker)

```python
def test_write_sidecar_to_pruned_run_writes_row_only(...):       # no folder: row sidecar == draft, no file created
def test_write_sidecar_present_run_writes_row_and_file(...):      # file text equals write_sidecar's output
def test_write_sidecar_keeps_row_video_id(...):                    # row has abc, draft has none -> row and file keep abc
def test_write_sidecar_refuses_changing_video_id(...):             # draft video_id xyz -> exit 1, row unchanged
def test_set_video_id_uses_live_channel_row(...):                  # live UCa; row UCa gets id; UCb row untouched
def test_set_video_id_without_row_for_channel_refuses(...):        # only a UCb row -> error names "write-sidecar --channel UCa"
def test_set_video_id_refuses_id_held_by_another_row(...):         # unique video_id -> "already recorded for"
def test_replace_deleted_goes_through_setting(...):                # video_exists faked False -> row abc -> xyz, uploaded_at dropped
def test_replace_deleted_refused_when_old_still_exists(...):       # video_exists True -> exit 1, row keeps abc
def test_store_unreachable_write_sidecar_writes_no_file(...):      # Review Focus 2: no row, no file, exit 1
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** all → PASS.
- [ ] **Step 5: Commit** `feat(store): sidecars and video ids in yt_video; files only beside present runs`

---

### Task 7: The store-backed manifest, `store import`, `store export`, `walker-sync` as a check, `pin`

**Files:**
- Create: `src/metatube_helper/store/transfer.py`
- Modify: `src/metatube_helper/store/source.py` (manifest load/save), `src/metatube_helper/manifest.py` (export header; `channels`/`channel` kept as extras), `src/metatube_helper/cli.py` (`store import`, `store export`, `pin`, `cmd_walker_sync`, every `save_manifest` call goes through `_save_manifest(a, ctx, m)`)
- Test: `tests/test_store_transfer.py`

**Interfaces:**
- Consumes: Tasks 2-6.
- Produces:
  - `source.load_manifest_store(ctx, src: WalkerSource, lang: str, channel: str) -> Manifest` (episodes from
    `yt_pin` and the episode rows of `yt_video` (`run_id`, `video_id` of the row holding one), playlists from
    `yt_playlist` kinds `episodes`/`shorts`; `repo` = subject)
  - `source.save_manifest_store(ctx, src, m: Manifest, channel: str) -> None` (writes `yt_pin` and `yt_playlist`; never
    a `video_id`: those change only through Task 6's functions)
  - `@dataclass ImportItem: table: str; key: str; action: Literal["insert", "unchanged", "conflict"]; detail: str = ""`
  - `transfer.plan_import(ctx, folder: Path, src, channel: str) -> list[ImportItem]` — from `metatube.yaml` (every
    language) and every sidecar file under the source's local run folders (episode cuts and Shorts, every run, not
    only the chosen one). A manifest episode with a `video_id` and no sidecar holding it becomes a row with its
    `run_id` or `''`, sidecar `{}`.
  - `transfer.apply_import(ctx, items) -> None` (one transaction; inserts only; registers the channel)
  - `transfer.export(ctx, folder: Path, src) -> Path` — writes `metatube.yaml`: first line exactly
    `# Generated by metatube-helper store export from the shared store; change it through MetaTube, not by hand.`;
    `channel: <id>` = the file's existing `channel:` or, the first time, the export's channel; that channel's
    records in today's shape (English at the top, others under `languages.<lang>`); every other channel's records
    under `channels.<channel_id>` in the same shape; keys sorted so two machines write the same bytes.
  - `transfer.check(ctx, folder, src, lang) -> list[dict]` — differences between the store, `metatube.yaml` and the
    sidecar files present (`{"kind": "manifest_stale" | "file_not_in_store" | "file_differs" | "file_id_differs", "path"?, "detail"}`)
  - CLI: `store import SOURCE [--channel C] [--execute]` (dry run by default: `{"channel", "items", "executed": false}`;
    `--execute` applies then exports); `store export SOURCE`; `pin SOURCE EPISODE RUN_ID [--lang L]` (store mode
    only; the replacement for editing `pin_run` by hand); `walker-sync` in store mode prints
    `{"store": true, "consistent": bool, "differences": [...]}` (exit 1 when not consistent) and writes nothing.
  - After any command that changes `yt_video` ids, `yt_pin` or `yt_playlist` in store mode, the CLI runs `export`
    (spec: "run by publish after every change", done by the helper so it cannot be skipped).

- [ ] **Step 1: Write the failing tests** (docker; the golden `examples/walker-series` copied to `tmp_path`, plus
  sidecars with and without `video_id`, a `languages.hi` block and a Shorts playlist)

```python
def test_import_dry_run_writes_nothing(...):            # items all "insert"; store tables empty; exit 0
def test_import_execute_then_again_is_unchanged(...):   # Review Focus 4: second plan all "unchanged"
def test_import_conflict_when_file_differs_from_row(...):   # edit a title in a sidecar file -> "conflict", row unchanged after --execute
def test_import_live_run_missing_gets_unknown_run(...): # manifest id, no sidecar -> row run_id "" with that video_id
def test_export_round_trip(...):                        # import then export: load_manifest(en and hi) equal to the originals'
def test_export_header_and_stable_bytes(...):           # first line exact; two exports byte-identical
def test_export_other_channel_under_channels(...):      # a UCb row -> channels.UCb.episodes...
def test_walker_sync_reports_stale_file(...):           # file title differs -> consistent False, kind file_differs, nothing written
def test_pin_writes_yt_pin_and_exports(...):            # resolve() then picks the pinned run
def test_file_mode_walker_sync_unchanged(tmp_path, capsys): # no store: today's behaviour and payload
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** all → PASS.
- [ ] **Step 5: Commit** `feat(store): store import and export; walker-sync checks; pin`

---

### Task 8: Per-channel write checks on `update` and `upload`; uploading a pruned run

**Files:**
- Modify: `src/metatube_helper/cli.py` (`cmd_update`, `cmd_upload`, `_possible_duplicates`), `src/metatube_helper/store/source.py`
- Test: `tests/test_store_publish.py`

**Interfaces:**
- Consumes: `require_channel`, `key_from_path`, `get_sidecar`, `set_row_video_id`, `blobs.cached`, `transfer.export`.
- Produces:
  - `source.stage_upload(ctx, key: YtKey, run: RunVideo, sidecar: dict, into: Path) -> Path` (copies the local
    video, or fetches it through the cache, to `into/<stem>.mp4` and writes `into/<stem>.yaml` from the row with
    `write_sidecar`; returns the video path)
  - `source.recover(staged_yaml: Path, cache: Path) -> Path` (copies to `<cache>/recovered/<stem>.yaml`)
- Rules, store mode only (the path argument parses to a `YtKey`):
  - `update SIDECAR [--execute]`: the sidecar comes from the row of the profile's live channel; no row for it but
    rows for other channels → `ChannelMismatch` for the first of them, exit 1, before any `run_ytstudio`; dry runs
    are checked too (the user sees a refusal before approving).
  - `upload RUN_FOLDER [--execute] [--max N]`: the run's episode row of the live channel (Shorts are never uploaded,
    as today); a row with a `video_id` is `skipped_live`; the file is staged in a `tempfile.TemporaryDirectory`
    under the cache, uploaded per file (`videos upload <staged mp4>`), the staged YAML read back; its `video_id`
    and `uploaded_at` go to the row (`set_row_video_id`, sidecar JSON updated) and to the local sidecar file when
    the run folder is here; then export. If the row write fails, `recover` keeps the YAML and the error says
    `uploaded as <id>; the store was not updated (<reason>); kept in <path>; run set-video-id <sidecar path> <id>`.
- [ ] **Step 1: Write the failing tests** (docker; `run_ytstudio` faked: the upload fake writes `video_id: NEWID`
  and `uploaded_at` into the staged YAML; the live channel faked)

```python
def test_update_refuses_row_of_other_channel(...):     # Review Focus 3: rows UCa and UCb; live UCb; sidecar of the UCa-only run
    code, out = run(capsys, "update", str(path)); assert code == 1 and "Alpha (UCa)" in out["error"] and fake.calls == []
def test_update_uses_row_not_file(...):                # file title "old", row title "new" -> argv has "new"
def test_two_channels_same_render_two_rows(...):       # UCa and UCb rows with different ids both update their own video
def test_upload_pruned_run_fetches_and_records_id(...):   # no local folder; blob fetched; row video_id NEWID; temp dir gone
def test_upload_present_run_also_writes_local_sidecar(...):
def test_upload_db_failure_keeps_id(...):               # Review Focus 1: break the store after the fake upload
    assert "NEWID" in out["error"] and (cache / "recovered" / f"{stem}.yaml").is_file() and local sidecar has NEWID
def test_upload_dry_run_runs_no_execute(...):           # argv lacks --execute; no row change
def test_file_mode_update_and_upload_unchanged(...):    # plain folder payloads as 0.6.1
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** all → PASS.
- [ ] **Step 5: Commit** `feat(store): writes only through a profile logged in to the row's channel; upload of pruned runs`

---

### Task 9: Playlists in store mode

**Files:**
- Modify: `src/metatube_helper/cli.py` (`cmd_playlist_draft`, `cmd_playlist`, `cmd_playlist_adopt`, `_walker_quota`)
- Test: `tests/test_store_playlists.py`

**Interfaces:**
- Consumes: `load_manifest_store`, `save_manifest_store`, `require_channel`, `export`.
- Rules: in store mode the `Manifest` a playlist command works on is `load_manifest_store(..., channel=<live
  channel>)` and every save is `save_manifest_store` then `export`; the command logic is unchanged. `playlist`
  (dry run and `--execute`) and `playlist-adopt --confirm` run `require_channel` first: the playlist rows belong to
  the live channel, so a profile on another channel sees that channel's (empty) record, never another's. The created
  id is saved to `yt_playlist` before any add (as today's "recorded before any add").

- [ ] **Step 1: Write the failing tests** (docker, fake `run_ytstudio` from `test_cli.py`'s `_Yt` pattern)

```python
def test_playlist_draft_writes_row_and_export(...):     # yt_playlist row; metatube.yaml has it under the channel
def test_playlist_execute_records_id_before_adds(...):  # the add fails -> row has playlist_id, added []
def test_playlist_adds_recorded_in_row(...):            # added == [ids] in the row and in the export
def test_shorts_playlist_kind_shorts(...):
def test_playlist_of_other_channel_not_visible(...):    # rows for UCa; live UCb -> "no playlist draft; run generate"
def test_quota_reads_store_playlist(...):               # playlist_creates 0 when the row has an id
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** all → PASS.
- [ ] **Step 5: Commit** `feat(store): series and Shorts playlists in yt_playlist`

---

### Task 10: `analytics` (fetch)

**Files:**
- Create: `src/metatube_helper/yt_analytics.py`, `src/metatube_helper/store/analytics.py`
- Modify: `src/metatube_helper/cli.py` (`analytics` with `fetch` and `report`; `main` rewrites `analytics <X>` to
  `analytics fetch <X>` when X is neither `fetch` nor `report`, so the spec's `analytics SOURCE [--days N]` works)
- Test: `tests/test_analytics.py`

**Interfaces:**
- Produces:
  - `DAILY_METRICS = "views,engagedViews,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,shares,comments,subscribersGained"`
  - `analytics.daily_argv(video_id, start: date, end: date) -> list[str]` (`analytics query -m DAILY_METRICS -d day
    -f video==<id> -s <start> -e <end> -o json --raw`; an id starting with `-` passes through `-f video==...`)
  - `analytics.traffic_argv(video_id, start, end) -> list[str]` (`-m views -d insightTrafficSourceType ...`)
  - `analytics.parse_daily(stdout: str) -> list[DailyRow]`, `parse_traffic(stdout) -> list[tuple[str, int]]`
    (through `ytstudio._json_of`; a JSON list of records)
  - `analytics.daily_start(last_day: date | None, published: date | None, today: date, days: int) -> date`
    (`last_day - 2` when there is one, so the last 3 days are fetched again; else `max(published, today - days)`)
  - `yt_analytics.py retention VIDEO_ID --start D --end D`: `get_analytics_service().reports().query(ids="channel==MINE",
    metrics="audienceWatchRatio,relativeRetentionPerformance", dimensions="elapsedVideoTimeRatio",
    filters="video==<id>", startDate, endDate)`; prints `{"points": [[ratio, awr, relative], ...]}` (100 rows), `{"points": []}`
    when YouTube has none, `{"error": ..., "scope": true}` when the error is a 403 naming insufficient permissions.
  - `analytics.fetch(ctx, src, lang: str | None, days: int, today: date) -> list[dict]` — every `yt_video` row of the
    source with a `video_id`; rows of another channel than the live one are `{"video_id", "status": "skipped",
    "detail": "channel <title> (<id>); log a profile in to it"}`; per video one daily query (upsert `yt_daily`),
    one traffic query (replace that video's `yt_traffic` rows in one transaction), one retention call (insert
    `yt_retention` with `views_at_fetch` = the sum of stored daily views; no points → no row and `no curve yet`).
    `published_at` null → filled from `ytstudio videos show -o json -- <id>`'s `published_at`.
  - CLI `analytics fetch SOURCE [--days N=28] [--lang L]`: `{"videos": [...], "scope_error"?: "log in again: ytstudio login"}`, exit 1 when any video failed.

- [ ] **Step 1: Write the failing tests** (no network: `run_ytstudio` and `run_ytstudio_python` faked)

```python
def test_daily_argv_exact(): assert daily_argv("-abc", date(2026,12,1), date(2026,12,11))[:6] == ["analytics","query","-m",DAILY_METRICS,"-d","day"]
def test_daily_start_refetches_last_three_days(): assert daily_start(date(2026,12,10), None, date(2026,12,11), 28) == date(2026,12,8)
def test_parse_daily_ignores_update_notice(): ...       # stdout JSON then "Update available" text
@pytest.mark.docker
def test_fetch_upserts_daily_and_replaces_traffic(...):  # twice: yt_daily rows unique per day, values from the second run
def test_fetch_skips_other_channel_rows(...):            # no query argv for UCb's video
def test_no_curve_yet(...):                               # points [] -> no yt_retention row, detail "no curve yet"
def test_scope_error_says_log_in_again(...):              # exit 1, scope_error present
def test_analytics_bare_source_means_fetch(capsys, ...): # main(["analytics", str(src)]) dispatches to fetch
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** all → PASS.
- [ ] **Step 5: Commit** `feat(store): analytics fetch into yt_daily, yt_traffic and yt_retention`

---

### Task 11: `analytics report`

**Files:**
- Modify: `src/metatube_helper/store/analytics.py`, `src/metatube_helper/cli.py`
- Test: `tests/test_analytics_report.py`

**Interfaces:**
- Consumes: `walker_read.timeline`, `walker_read.runs` (Shorts' spans), the analytics tables.
- Produces:
  - `analytics.drops(points: list[list[float]], n: int = 3) -> list[tuple[float, float]]` (`(ratio, fall)`: the
    `n` largest falls of `audience_watch_ratio` between consecutive points, largest first, ties by earlier ratio)
  - `analytics.sentence_at(timeline: dict, seconds: float) -> str | None` (the sentence whose `[start, start +
    duration)` holds `seconds`, from `timeline["scenes"][*]["sentences"][*]` with `start`, `duration`, `text`;
    None when the document has another shape)
  - `analytics.report(ctx, src, channel: str, lang: str | None) -> str` (Markdown: per video a `## <title>
    (<video_id>)` heading, views, average view duration (`m:ss`), traffic sources by views, and the three largest
    drops, each `- at m:ss (-N%): "<sentence>"`; the time is `ratio x` the cut's length (`timeline`'s last sentence
    end) for an episode and `from_s + ratio x seconds` for a Short; `sentence unknown` when there is none)
  - CLI `analytics report SOURCE [--channel C] [--lang L]`: `{"markdown": "..."}`; read-only, no ytstudio call.

- [ ] **Step 1: Write the failing tests**

```python
def test_drops_largest_first(): assert drops([[0.0,1.0,0],[0.01,0.6,0],[0.02,0.55,0],[0.03,0.2,0]]) [0] == (0.03, pytest.approx(0.35))
def test_sentence_at(): ...                              # boundary: start inclusive, end exclusive
def test_sentence_at_other_shape_is_none(): assert sentence_at({"x": 1}, 3.0) is None
@pytest.mark.docker
def test_report_markdown_for_episode_and_short(...):     # seeded daily/traffic/retention + timeline + short span
    assert "## " in md and "at 0:42 (-35%)" in md and '"Then we run the first job."' in md
def test_report_never_calls_ytstudio(...):               # the no_youtube guard would fail it
```

- [ ] **Step 2: Run** → FAIL. **Step 3: Implement.** **Step 4: Run** all → PASS.
- [ ] **Step 5: Commit** `feat(store): analytics report with the sentence on screen at each drop`

---

### Task 12: Docs

**Files:**
- Modify: `skills/metatube/SKILL.md` (keep its structure; add a **Shared store** section after **Plain folders and Walker sources**; setup step 6 saves `channel_id` from `auth-check`'s `channel_id`; publish adds the channel check and "the helper exports `metatube.yaml` after every change"; `pin` replaces hand-editing `pin_run` in store mode; `allowed-tools` gains `store status`, `walker-sync`, `analytics report`, `channel list`; `store migrate`, `store import --execute`, `analytics fetch` stay prompted)
- Modify: `README.md` (a "Shared store (Walker sources)" subsection under Usage; Roadmap line for 0.7.0), `skills/metatube/references/cli-contract.md` (`analytics query` use, `yt_channel.py`, `yt_analytics.py`, why `ytstudio status` is not used for the id), `skills/metatube/references/sidecar-schema.md` (in store mode the row is the truth and `metatube.yaml` is generated)
- Test: `uv run pytest -q` (the doc examples test, `test_examples.py`, still passes)

- [ ] **Step 1:** Write the sections; every command named exists in `_parser()` (check with `metatube-helper <cmd> --help`).
- [ ] **Step 2:** Guardrails list gains: "In store mode the store row wins over a sidecar file; MetaTube refuses to
  write when the store cannot be reached and never writes the files instead" and "A write to YouTube goes only
  through a profile logged in to that video's channel".
- [ ] **Step 3: Run** `uv run pytest -q` and `-m docker` → PASS.
- [ ] **Step 4: Commit** `docs: MetaTube's shared-store mode, channels and analytics`

---

## Decisions this plan makes where the spec leaves a choice

- **The channel id comes from `yt_channel.py`, not `ytstudio status`:** ytstudio 0.5.0's `status` prints only the
  channel's title (and exits 0 when logged out). The script asks `channels.list(mine=True)` through
  `ytstudio.services`, as `yt_captions.py` does; no file of ytstudio's is opened.
- **Store mode on an unreachable store refuses reads too** (`walker-status` included), not only writes: a read from
  stale files would show video ids the store may have moved past.
- **`--replace-deleted` survives the trigger** through `SET LOCAL metatube.replace_video_id = <old id>`, which the
  helper sets only after `video_exists` says the old video is gone. Deleting a row with a `video_id` is refused.
- **An imported episode with a `video_id` and no run** gets `run_id = ''`; the trigger lets it be filled in once.
- **`metatube.yaml` stays one file for every channel**: the `channel:` key's records at the top, others under
  `channels.<id>`, so two machines exporting write the same bytes.
- **The helper exports after each change** instead of the skill running `store export`.
- **`write-sidecar`/`update`/`upload` find the row from the path** (`key_from_path`), so their arguments are
  unchanged and a pruned run's would-be path still names it.
- **Local unsynced renders count in store mode** (marked `synced: false`), matching Walker's "latest" rule.
- **`yt_traffic` keeps the last fetch per video** (replaced whole); `yt_retention` keeps every fetch.
- **The new libraries are plain dependencies** (the skill's `uv run --project` takes no extras), imported only
  inside `store/`.
- **`analytics SOURCE` is `analytics fetch SOURCE`** (argparse cannot hold both a positional and a `report`
  subcommand); `main` maps the spec's form onto it.

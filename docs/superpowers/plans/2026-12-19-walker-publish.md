# MetaTube publishes Walker's words: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** For a Walker 2.7.0 run, `upload` and `update` take the cut and the words from `walker publish --json`,
refuse what Walker says is not ready, not approved or not readable, record what they sent, and call YouTube only
when something changed. Live videos keep MetaTube's words until adopted with `update --adopt-walker-words`. Plain
folders, older Walker and no Walker behave as 2.0.0, except that a stored run with Walker's `publish` document is
refused on a machine without Walker 2.7.0.

**Architecture:** One new module, `walker_publish.py`, owns everything about Walker's command: finding it, its
version, the argv, the subprocess (with a tree kill on timeout), parsing the JSON with `words`, `store` and
`problems_by`, choosing the path, the refusal rules, building a sidecar, and the "unchanged" check. It has no store
import. The store gets one additive migration (`0004_words.sql`: `publication.words` and a trigger guarding Walker's
words), three functions in `store/publications.py` and one in `store/walker_read.py`. `cli.py` branches in
`_upload_store`, `_update_store` and `_set_video_id_store` to a Walker path, reusing the existing lock, staging, id
recovery and revision code. `walker-status` and `playlist-draft --walker` read the same module.

**Tech Stack:** Python >= 3.12, argparse, psycopg 3, Postgres 16, pytest, uv; Walker's `walker-store` compose stack
for the `docker` tests (`walker store init-local`).

**Spec:** `docs/superpowers/specs/2026-12-19-walker-publish-design.md` (this repo), revised after the architect's
review. Walker's contract: Walker `docs/design/specs/2026-12-18-publish-metadata-design.md` section 7 plus the keys
`words`, `store`, `problems_by` (added before 2.7.0 is tagged), and `src/walker/publish/compose.py`, `src/walker/cli.py`
(`publish`, `main`'s exit codes) on Walker's `feat/publish-metadata`.

## Global Constraints

- **Branch:** `feat/walker-publish` in `C:/2026/rkumar/Metatube-wt/walker-publish`. Never switch branches in
  `C:/2026/rkumar/Metatube`. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
  Do not push without the maintainer.
- **Tests:** in `skills/metatube/helper/`: `uv run pytest -q` (docker tests skip when Postgres on 55432 is down) and
  `uv run pytest -q -m docker`. On Windows: `$env:PYTHONSAFEPATH="1"` first. Lint: `uvx ruff@0.15.0 check src tests`
  (120 columns).
- **Never fall back quietly.** Today's path only when: no usable `walker` (and, in store mode, the run has no
  `publish` document in the store), or Walker answered `words: "none"` with `store.read` true (file mode: no store).
  `unreadable`, `store_unread`, and in store mode anything but `store.configured and store.read`, refuse. A row with
  `words = 'walker'` never takes today's path.
- **Approvals of `null` count as ungated only when Walker read the store** (store mode).
- **Never send part of an item.** The refusal rules are spec section 5, exactly; one function decides them.
- **MetaTube never writes Walker's files**, and reads only the JSON.
- **No echoes:** stderr from Walker is quoted (last 20 lines); Postgres messages are never echoed (existing rule).
- **Store mode only** for the Walker path (spec section 9). File mode warns and is unchanged.
- **The guard stands:** a post id never changes. `words = 'walker'` rows change their words only inside a
  transaction that set `metatube.words_writer = 'walker'`.
- **Compat stays 2** (Studio 1.1 needs compat == 2, version at least 3). Schema version 4.
- **Version:** 2.1.0, set in Task 7. README and SKILL.md say: update every machine to 2.1.0 first.

## Review Focus

- Every branch that reaches YouTube has passed `choose_path()` and `refusal()`; no branch reaches today's code after
  Walker answered anything but `words: "none"` with the store read, or for a `words = 'walker'` row.
- Approvals `null` count as ungated only when Walker read the store.
- `update`: the "last sent" rule (`cutover` is unknown); unchanged means no call, any change sends all three;
  the transaction order write_metadata, set_words, record_applied.
- The trigger: Walker's words in a row cannot be changed by `write-sidecar` or by MetaTube 2.0.0.
- Staging: sha256 checked before ytstudio sees the file; the sidecar never written next to a cut in a subfolder.
- Windows: the tree kill on timeout, the `walker.cmd` shim, UTF-8 decoding, the case-insensitive repo name, the
  `REPO` stand-in under `METATUBE_CACHE`.

---

### Task 1: `walker_publish.py`: find, ask, parse

**Files:**
- Create: `skills/metatube/helper/src/metatube_helper/walker_publish.py`
- Create: `skills/metatube/helper/tests/test_walker_publish.py`
- Modify: `skills/metatube/helper/tests/conftest.py` (the `fake_walker` fixture)
- Modify: `skills/metatube/helper/src/metatube_helper/config.py` (`walker_timeout: int = 180`)

**Interfaces:**

```python
MIN_VERSION = (2, 7, 0)
NEW_KEYS = ("words", "store", "problems_by")   # an answer without them is an older Walker

@dataclass(frozen=True)
class WalkerCli:
    path: str
    version: tuple[int, int, int]

@dataclass(frozen=True)
class Located:
    cli: WalkerCli | None
    note: str | None          # why not usable; None when usable
    def payload(self) -> dict  # {"usable", "version", "note"}

class WalkerPublishError(Exception): ...   # message is the refusal text
class OlderWalker(Exception): ...           # the answer lacks NEW_KEYS: treated as not usable

@dataclass(frozen=True)
class Cut:
    rel: str
    sha256: str

@dataclass(frozen=True)
class Words:
    run: str
    lang: str
    words: str                         # "ok" | "none" | "unreadable" | "store_unread"
    store_configured: bool
    store_read: bool
    cut: Cut | None
    video: dict | None                 # {title, description, tags}
    shorts: dict[int, dict]            # number -> {rel, title, description, tags}
    playlist: dict | None
    approved: dict                     # words, final (final falls back to shorts)
    problems: list[str]
    problems_by: dict | None           # {"run", "video", "playlist", "shorts": {N: [...]}}; None only via fallback
    warnings: list[str]

def locate(timeout: float = 30) -> Located              # cached per process
def walker_args(source: Path, key) -> tuple[Path, Path]  # (REPO, --walker folder); raises WalkerPublishError
def ask(cli: WalkerCli, *, source: Path, key, timeout: float) -> Words   # cached by (walker folder, lang, run)
def parse(doc: object, *, run: str, lang: str) -> Words
def _run(argv: list[str], timeout: float) -> tuple[int, str, str]   # Popen; on timeout kill the tree
```

`walker_args`: `load_source(source)` must be a series whose `series_name == key.series` and with `key.episode` in
its episodes (walker folder `source / key.episode`, which must exist), or a single walker with `key.series == ""`
(walker folder `source`). REPO: the repo holding `source` (`.walker`'s parent) when its name equals `key.subject`
(`os.path.normcase` on both, so case-insensitive on Windows), else `cache_dir() / "walker-repo" / key.subject`,
created empty. `ask` runs `[cli.path, "publish", str(repo), "--walker", str(folder), "--lang", key.lang, "--run",
key.run_id, "--json"]`. `_run`: `Popen(argv, stdout=PIPE, stderr=PIPE, encoding="utf-8", errors="replace",
env={**os.environ, "PYTHONIOENCODING": "utf-8"})`, `communicate(timeout=...)`; on `TimeoutExpired`:
`subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)])` on Windows, `p.kill()` elsewhere, then
`communicate()` and raise `WalkerPublishError("walker publish did not answer in N s")`.

- [ ] **Step 1: the fixture.** `fake_walker(tmp_path, monkeypatch)` returns a callable
  `make(version="2.7.0", doc=None, code=0, stderr="", sleep=0.0) -> Path` that writes `bin/walker.py` (prints
  `walker, version {version}` for `--version`; appends argv to `bin/calls.jsonl`; sleeps; writes stderr; prints
  `json.dumps(doc)`; exits `code`). On Windows it writes `bin/walker.cmd` (`@"{sys.executable}" "%~dp0walker.py"
  %*`) and no extensionless file; on POSIX only `bin/walker` (shebang `sys.executable`, chmod 755). It prepends
  `bin` to `PATH` and clears `locate`'s and `ask`'s caches. Also `walker_doc(**over) -> dict`: a valid answer (run
  `20261218-101500`, lang `en`, `words: "ok"`, `store: {configured: true, read: true}`, a cut, a video, Shorts 1
  and 2, a playlist, approvals true, empty `problems`, `problems_by` with empty buckets).
- [ ] **Step 2: failing tests.**
  - `test_locate_not_on_path`: PATH without walker → `cli is None`, note `"walker is not on the PATH"`.
  - `test_locate_old_version`: `2.6.1` → `cli is None`, note names `2.6.1` and `2.7.0`.
  - `test_locate_unreadable_version`: `walker, version dev` → not usable.
  - `test_locate_ok`: `2.7.0` → `version == (2, 7, 0)`; `2.10.0` passes (numeric compare).
  - `test_answer_without_new_keys_is_older`: a doc without `problems_by` → `OlderWalker`.
  - `test_args_series_real_repo`: source `<tmp>/AEVIS/.walker/series/s1` → REPO `<tmp>/AEVIS`, walker
    `<source>/ep1`.
  - `test_args_repo_name_case_insensitive_on_windows` (skipped elsewhere): folder `aevis`, subject `AEVIS` → real.
  - `test_args_series_stand_in`: source under `examples/` → REPO `<METATUBE_CACHE>/walker-repo/AEVIS`, exists, empty.
  - `test_args_wrong_series_refused`, `test_args_unknown_episode_refused`, `test_args_missing_folder_refused`,
    `test_args_single_walker`.
  - `test_ask_argv`: calls.jsonl holds exactly the argv above.
  - `test_ask_timeout_kills_tree`: `sleep=30`, timeout 1 → `WalkerPublishError` "did not answer in 1 s" within
    10 s; on Windows `taskkill` was called (monkeypatched spy wrapping the real call).
  - `test_ask_exit_1_abort`, `test_ask_exit_2_quotes_stderr` (message holds stderr's last line),
    `test_ask_unknown_run` (exit 2, "a render in en"): each refuses.
  - `test_ask_not_json`, `test_ask_wrong_run_refused`, `test_parse_type_errors` (parametrized: `video.tags` not a
    list, `cut.sha256` missing, `shorts[0].number` not int, `words` not one of the four, `store.read` not bool),
    `test_parse_unknown_keys_ignored`, `test_parse_final_falls_back_to_shorts`, `test_ask_cached_once` (two asks,
    one line in calls.jsonl), `test_ask_utf8` (a Devanagari title round-trips).
- [ ] **Step 3: implement**, run `uv run pytest -q tests/test_walker_publish.py`: pass.
- [ ] **Step 4: commit** `walker_publish: find walker, ask publish --json, parse its answer`.

### Task 2: the `words` marker, its trigger and the send log (migration 0004)

**Files:**
- Create: `skills/metatube/helper/src/metatube_helper/store/migrations/0004_words.sql`
- Modify: `skills/metatube/helper/src/metatube_helper/store/publications.py`
- Modify: `skills/metatube/helper/src/metatube_helper/store/walker_read.py`
- Modify: `docs/reference/store-schema.md` (column, trigger and its message, version 4, compat 2, changelog line)
- Create: `skills/metatube/helper/tests/test_store_words.py` (docker)

**Interfaces:**

```sql
ALTER TABLE metatube.publication ADD COLUMN words text NOT NULL DEFAULT 'metatube'
  CHECK (words IN ('metatube', 'walker'));
CREATE FUNCTION metatube.publication_walker_words() RETURNS trigger ...
  -- BEFORE UPDATE: when OLD.words = 'walker' or NEW.words = 'walker', and title, description or tags change
  -- (IS DISTINCT FROM), raise 'metatube: post % publishes Walker''s words; change them in Walker' unless
  -- current_setting('metatube.words_writer', true) = 'walker'
CREATE TRIGGER publication_walker_words BEFORE UPDATE ON metatube.publication FOR EACH ROW ...;
UPDATE metatube.schema_version SET version = 4;   -- compat stays 2
```

```python
WALKER_WRITER = "SELECT set_config('metatube.words_writer', 'walker', true)"
def words_of(cur, dest: int, key) -> str | None          # None: no row
def set_words(cur, dest: int, key, words: str) -> None   # 'metatube' | 'walker'; StoreError when no row
def last_sent(cur, dest: int, key) -> dict | None
    # newest 'applied' revision; else, when the row's platform_meta has uploaded_at, newest 'posted';
    # else None ('cutover' counts as unknown). Returns {"title", "description", "tags"} with tags as a list.
def has_publish_doc(store, key) -> bool                   # walker_read: a synced run with run_doc 'publish'
```

`record_applied` is unchanged (every Walker-path update sends all three fields).

- [ ] **Step 1: failing tests.** `test_0004_on_2_0_0_store` (seed 0001-0003 and a live row via `store_seed`,
  migrate: version 4, compat 2, the row `words = 'metatube'`); `test_words_change_writes_no_revision`;
  `test_set_words_on_live_row_passes_guard`; `test_set_words_bad_value_refused` (CHECK);
  `test_trigger_refuses_words_change_on_walker_row` (as `write_metadata` without the setting: the message above);
  `test_trigger_allows_walker_writer`; `test_trigger_ignores_metatube_rows`; `test_trigger_allows_privacy_change`
  (platform_meta only); `test_last_sent_prefers_applied`; `test_last_sent_posted_when_uploaded`;
  `test_last_sent_none_for_hand_upload` (an id from set-video-id, no `uploaded_at`); `test_last_sent_none_for_cutover`;
  `test_has_publish_doc` (seeded `run_doc` named `publish`; and none).
- [ ] **Step 2: implement**; `uv run pytest -q -m docker tests/test_store_words.py tests/test_store_schema.py
  tests/test_store_cutover.py`: pass.
- [ ] **Step 3: commit** `store: publication.words, its trigger, last_sent (0004, version 4, compat 2)`.

### Task 3: path, refusals, the sidecar and "unchanged" (pure)

**Files:**
- Modify: `skills/metatube/helper/src/metatube_helper/walker_publish.py`
- Modify: `skills/metatube/helper/tests/test_walker_publish.py`

**Interfaces:**

```python
SHORT_PROBLEM = re.compile(r"^Short (\d+)\b")   # fallback only, when problems_by is absent

def choose_path(w: Words, *, store_mode: bool) -> str           # "walker" | "today"; raises WalkerPublishError
def item_problems(w: Words, item: str | int) -> list[str]        # item: "video" | "playlist" | Short number
def refusal(w: Words, item: str | int) -> str | None             # spec 5's message, or None
def item_words(w: Words, item: str | int) -> dict | None         # {title, description, tags}
def build_sidecar(words: dict, *, lang: str, row: dict | None, defaults: dict,
                  privacy: str | None = None, publish_at: str | None = None) -> dict
def unchanged(new: dict, last: dict | None) -> bool              # last None -> False
```

`item_problems`: from `problems_by`: `run` plus `video` (video), `run` plus `playlist` (playlist), `run` plus
`shorts[str(N)]` (Short N). Fallback without `problems_by`: `SHORT_PROBLEM` names a Short, the rest are the run's.

- [ ] **Step 1: failing tests.** Path (spec 4.4's table): `test_path_ok_store_read_is_walker`,
  `test_path_none_store_read_is_today`, `test_path_none_gated_series_is_today` (approvals false, words none),
  `test_store_unread_refuses` (`store.read` false), `test_store_not_configured_refuses_in_store_mode`,
  `test_unreadable_words_refuses`, `test_store_unread_words_refuses`, `test_file_mode_without_store_goes_on`.
  Refusals, one per row of spec 5: `test_run_problem_blocks_video_and_shorts`, `test_video_problem_blocks_only_video`,
  `test_playlist_problem_blocks_only_playlist`, `test_short_problem_blocks_only_that_short`,
  `test_fallback_short_prefix_without_problems_by`, `test_words_false_refuses_video_not_shorts`,
  `test_final_false_refuses_video_and_shorts`, `test_null_approvals_pass_when_store_read`, `test_no_cut_refuses_video`,
  `test_short_without_entry_refused`, `test_no_playlist_refused`, `test_warnings_never_refuse`. Sidecar:
  `test_sidecar_defaults_from_config`, `test_sidecar_settings_from_draft_row` (privacy, category_id, made_for_kids,
  publish_at kept; title replaced), `test_sidecar_flags_override`, `test_sidecar_hindi_and_chinese_codes` (`hi`,
  `zh-Hans`), `test_sidecar_lints_clean`. Unchanged: `test_unchanged_none_last_is_false`, `test_unchanged_same`,
  `test_unchanged_tags_order_matters`.
- [ ] **Step 2: implement**; `uv run pytest -q tests/test_walker_publish.py`: pass.
- [ ] **Step 3: commit** `walker_publish: path, refusal rules, sidecar from Walker's words`.

### Task 4: `upload` through Walker

**Files:**
- Modify: `skills/metatube/helper/src/metatube_helper/cli.py` (`_upload_store`, new `_walker_for`,
  `_upload_walker`; parser: `--privacy`, `--publish-at` on `upload`)
- Modify: `skills/metatube/helper/src/metatube_helper/store/source.py` (`stage_upload`, `stored_file_at`)
- Create: `skills/metatube/helper/tests/test_store_walker_publish.py` (docker)

**Interfaces:**

```python
def _walker_for(a, key, ctx) -> tuple[Located, Words | None]
    # not usable: (located, None), unless has_publish_doc -> _SourceError "install Walker >= 2.7.0";
    # usable without --source -> _SourceError; else ask + choose_path (raises refuse)
def _upload_walker(a, folder: Path, key, ctx, w: Words) -> int
def stage_upload(ctx, key, video: Path, stored, sidecar: dict, into: Path, *,
                 thumbs_from: Path | None = None, sha256: str | None = None) -> Path
def stored_file_at(ctx, key, rel: str) -> walker_read.StoredFile | None
```

`_upload_store` calls `_walker_for` after the live-row check; path `walker` → `_upload_walker`; else today's code with
`payload["walker"]`. `_upload_walker`: `refusal(w, "video")`; build the sidecar (row's settings, flags); lint; cut path
`folder / cut.rel.removeprefix("video/")`; `stage_upload(..., thumbs_from=folder / f"{stem}.mp4",
sha256=cut.sha256)` (stored file's sha must equal it before download; a local copy is hashed after the copy; a
mismatch deletes the copy and raises); `--execute` writes the row (`WALKER_WRITER`, `put_sidecar`, `set_words(...,
'walker')`) in one transaction before the existing lock/upload/record code.

- [ ] **Step 1: failing tests** (`fake_walker` + `configured_store` + the `yt` fixture of `test_store_publish.py`):
  `test_upload_walker_dry_run_shows_words_and_cut`, `test_upload_walker_from_store` (pruned run; `would_download`
  names `cut.rel`), `test_upload_walker_presenter_cut_staged_with_thumbnail`, `test_upload_walker_sha_mismatch_refused`
  (no ytstudio call), `test_upload_walker_refused_when_final_false`, `test_store_unread_refuses`,
  `test_unreadable_words_refuses`, `test_upload_walker_replaces_draft_row` (`replaced_draft: true`),
  `test_upload_walker_records_what_was_sent` (row `words = 'walker'`; `posted` revision equals the built sidecar's
  title/description/tags), `test_upload_walker_flags_override_privacy`,
  `test_upload_without_source_refused_when_walker_usable`, `test_upload_old_walker_is_today` (no publish doc),
  `test_upload_publish_doc_without_walker_refused` (no walker on PATH; "install Walker >= 2.7.0"; no ytstudio
  call), `test_upload_words_none_is_today_with_hint`, `test_upload_walker_error_refuses` (exit 2: no ytstudio call).
- [ ] **Step 2: implement**; `uv run pytest -q -m docker tests/test_store_walker_publish.py tests/test_store_publish.py`:
  pass (the second file unchanged and green).
- [ ] **Step 3: commit** `upload: Walker's cut and words through walker publish --json`.

### Task 5: `update`, adoption, `set-video-id`, `write-sidecar`

**Files:**
- Modify: `skills/metatube/helper/src/metatube_helper/cli.py` (`_update_store`, new `_update_walker`,
  `_set_video_id_store`, `_write_sidecar_store`'s message for the trigger; parser: `--adopt-walker-words` and
  `--resend` on `update`)
- Modify: `skills/metatube/helper/tests/test_store_walker_publish.py`

**Interfaces:**

```python
def _update_walker(a, key, ctx, channel: str, row: dict, video_id: str, w: Words, *, adopt: bool) -> int
```

Order in `_update_store` (spec 7.2): `words_of` the row; `'walker'` → Walker path or refuse (no walker, or
`words: "none"`); `'metatube'` → today's code plus `walker_words_available`, unless `--adopt-walker-words`.
`_update_walker`: `refusal(w, item)`; `item_words`; lint; `unchanged(new, last_sent(...))` and not `--resend` and not
adopting → `{"unchanged": true}`, no ytstudio call; else send all three (`update_argv` as today). Dry run shows
last sent (or "unknown") and new, with the differing fields marked. Execute, ytstudio exit 0, one transaction:
`WALKER_WRITER`, `write_metadata`, `set_words('walker')`, `record_applied(sent)`. `_set_video_id_store`: no row or a
draft row, `--source`, path `walker`, `item_words` present → write the row from them (`WALKER_WRITER`, `words =
'walker'`, no approval check, a warning when not approved), then record the id as today.

- [ ] **Step 1: failing tests:** `test_update_walker_unchanged_no_call`, `test_update_walker_change_sends_all_three`,
  `test_update_walker_resend_sends_all_three`, `test_update_walker_cutover_only_sends_all_three`,
  `test_update_walker_transaction_order` (spy on `publications`: write_metadata, set_words, record_applied, in that
  order, one transaction), `test_update_walker_records_applied`, `test_update_walker_ytstudio_fails_writes_nothing`,
  `test_update_walker_row_walker_gone_refuses` (no walker on PATH), `test_update_walker_row_words_none_refuses`,
  `test_update_metatube_row_ignores_walker` (`walker_words_available: true`, MetaTube's words sent),
  `test_adopt_dry_run_shows_live_and_walker`, `test_adopt_execute_sends_all_three_and_marks_row`,
  `test_adopt_without_walker_words_refused`, `test_update_short_uses_short_words`,
  `test_update_short_refused_by_its_problem_only`, `test_hand_upload_sends_all_three` (set-video-id then update),
  `test_set_video_id_writes_walker_row`, `test_set_video_id_live_row_untouched`,
  `test_write_sidecar_on_walker_row_refused` (the trigger's message, said plainly).
- [ ] **Step 2: implement**; `uv run pytest -q -m docker tests/test_store_walker_publish.py tests/test_store_publish.py
  tests/test_store_mode.py`: pass.
- [ ] **Step 3: commit** `update: unchanged or all three; --resend, --adopt-walker-words; set-video-id writes Walker's row`.

### Task 6: `walker-status`, `playlist-draft --walker`, file mode

**Files:**
- Modify: `skills/metatube/helper/src/metatube_helper/cli.py` (`cmd_walker_status`, `_lang_status`,
  `cmd_playlist_draft`, `cmd_update`/`cmd_upload` file-mode warning; parser: `--walker` on `playlist-draft`)
- Modify: `skills/metatube/helper/tests/test_store_walker_publish.py`, `tests/test_cli.py`

**Interfaces:**

```python
def _walker_view(a, src: WalkerSource, st: EpisodeState, lang: str, words_by_key) -> dict
    # per chosen run and per Short: words_from, walker_words_available, walker_sent,
    # walker{cut, approved, problems (item_problems), warnings}
```

`walker_sent`: false when the row is `words = 'walker'` and `last_sent` is None (set-video-id wrote Walker's words,
nothing sent yet); the skill shows "Walker's words not yet sent".

- [ ] **Step 1: failing tests:** `test_status_top_level_walker_block` (usable, version; and not on PATH),
  `test_status_words_from_walker_for_new_run`, `test_status_live_metatube_row_offers_adoption`,
  `test_status_problems_scoped_per_short`, `test_status_not_yet_sent_after_set_video_id`,
  `test_status_one_call_per_run` (calls.jsonl), `test_playlist_draft_walker_uses_walker_playlist` (privacy from
  `defaults.privacy`), `test_playlist_draft_walker_playlist_problem_refused`, `test_file_mode_warns_and_is_unchanged`.
- [ ] **Step 2: implement**; `uv run pytest -q` and `uv run pytest -q -m docker`: all pass.
- [ ] **Step 3: commit** `walker-status shows whose words and what is unsent; playlist-draft --walker; file mode warns`.

### Task 7: the skill, the docs, 2.1.0

**Files:**
- Modify: `skills/metatube/SKILL.md` (a "Walker's words (Walker 2.7.0 or later)" section; generate and publish
  steps; three guardrails; the update-every-machine note)
- Modify: `skills/metatube/references/cli-contract.md` (new flags and payload keys, refusals)
- Modify: `commands/generate.md`, `commands/publish.md` (only if they restate the steps)
- Modify: `README.md` (the three sources; update every machine; the roadmap line)
- Modify: `skills/metatube/helper/pyproject.toml`, `.claude-plugin/plugin.json`, `skills/metatube/helper/uv.lock`
  (2.1.0)

- [ ] **Step 1:** SKILL.md: in Generate, Walker source, after the episode table: "`words_from: walker` → don't
  draft; show Walker's words read-only; edits go to Walker's `publish.yaml`"; a refusal naming "install Walker"
  means install it, never draft. Publish: `--source` on every `upload`/`update`/`set-video-id`; refusals shown with
  their fix; `walker_sent: false` items get an `update`; adoption per video only on the maintainer's yes after the
  dry run. Guardrails: "Never draft for an item whose `words_from` is `walker`, or that Walker refused"; "Never
  `--adopt-walker-words` without the maintainer's yes for that video"; "Never `--resend` without a reason the
  maintainer gave". No new allowed tool: `walker-status` is already read-only and allowed; writes keep asking.
- [ ] **Step 2:** versions to 2.1.0; `uv lock` in `skills/metatube/helper`.
- [ ] **Step 3: verify:** `uv run pytest -q`, `uv run pytest -q -m docker`, `uvx ruff@0.15.0 check src tests`, and
  by hand with the real Walker 2.7.0 worktree on the PATH: `metatube-helper walker-status <a 2.7.0 series>`, then
  `upload <run folder> --source <series>` (dry run only).
- [ ] **Step 4: commit** `skill, docs: Walker's words; MetaTube 2.1.0`.

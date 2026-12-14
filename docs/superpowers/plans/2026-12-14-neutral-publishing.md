# MetaTube's neutral publishing layer: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** MetaTube's `metatube` schema stops assuming YouTube. Destinations, publications (with revisions),
collections and per-post analytics replace `channel` and `yt_*`. One migration moves every existing row over in one
transaction (the cutover), MetaTube becomes the only writer of the new tables, and YouTube becomes the first platform
adapter. Walker Studio reads the new tables in its untagged 1.1.0.

**Architecture:** Two migrations:
- `0002_neutral_schema.sql` creates the neutral tables that no other tool reads (destination, pin, collection,
  analytics) and `ts_or_null`, empty, beside `yt_*`. Compat stays 1, so 0.7.1 keeps working.
- `0003_cutover.sql` locks `yt_*`, creates `publication` and `publication_revision` (the tables Walker and Studio
  read), copies every row, checks the counts, drops the old tables, leaves a read-only
  `yt_video` view and moves `metatube.schema_version` to `(3, 2)`.

`PgStore.migrate` runs every pending file in one transaction under the existing advisory lock, so a 0.7.1 store takes
0002 and 0003 at once. `store migrate --dry-run` takes no locks: it reads `yt_*` and reports what each row would
become.

All SQL on publications goes through one new module, `store/publications.py`, so the key, the destination join and
`status <> 'removed'` are written once. The YouTube adapter (`platforms/youtube.py`) owns what is YouTube's: how a
sidecar splits into neutral columns and `platform_meta` and joins back, the time and status rules, the post URL,
account identity and "is the post gone". The CLI, `metatube.yaml`, sidecar files and every command's arguments stay
as they are.

**Tech Stack:** Python >= 3.12, psycopg 3, Postgres 16 (15 or later: `NULLS NOT DISTINCT`), pytest, uv; Walker's
`walker-store` compose stack (Postgres on 127.0.0.1:55432, Azurite on 51000) for the `docker` tests.

**Spec:** Walker's `docs/design/specs/2026-12-13-one-record-design.md` (in `C:/2026/rkumar/Walker`):
- §2: publishing is one layer.
- §3: goal 4, and the anti-goals "two tables in the store holding the same fact as truth" and "a second set of tables
  for each new platform".
- §8: the publishing layer, and renditions.
- §9: MetaTube cuts over in one step.
- §10, step 3.
- §13: "MetaTube's cutover is read as `metatube.publication` exists".

Contracts:
- This repo's `docs/reference/store-schema.md` (rewritten in Task 6).
- Walker's `docs/reference/store-schema.md` lines 17-40: what Walker reads from `metatube.publication`, already
  written for this plan.

## For the maintainer to confirm

1. MetaTube 2.0.0 with `metatube` compat 2. Studio 1.1.0 then needs `metatube` version 3, compat 2, and MetaTube >=
   2.0.0 for Review, Publish and Channels (Decisions 1, 2; Task 7).
2. The read-only `metatube.yt_video` view stays for Walker 1.0.x until the next compat move (Decision 2).
3. Analytics are keyed by `(platform, post_id)`, with no foreign key (Decision 9).
4. A replaced video becomes a `removed` row plus a new row (Decision 6).
5. `update --execute` writes an `applied` revision with the values it sent (Decision 10).
6. `posted_at` is the upload time, not the go-live time of a scheduled video (Decision 5).
7. Thumbnails are not revisioned for now (Decision 10).

## Global Constraints

- **Branch:** `feat/neutral-publishing` from `origin/main`, in its own worktree under `C:/2026/rkumar/Metatube-wt/`.
  Never switch branches in `C:/2026/rkumar/Metatube`. Commit messages end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push without the maintainer.
- **Tests:** in `skills/metatube/helper/`, `uv run pytest -q` (the docker tests skip when Postgres on 55432 is down)
  and `uv run pytest -q -m docker` (start the stack with `walker store init-local`). Lint: `uvx ruff check src tests`
  if the repo's CI runs it, else none.
- **Tasks 2-5 are one batch.** From Task 2 on, the store-mode docker tests of modules not yet moved fail. Each task
  runs the test files it names; the whole suite is green from Task 5 on and stays green.
- **No commit destroys data.** 0002 only creates. 0003, written whole in Task 3, is the only file that moves or
  drops. A store migrated at any commit can always be migrated forward to the same end state (Task 3 tests it).
  `metatube.publication` is created only inside 0003. Walker reads the cutover as "`publication` exists" (§13),
  so a store at `(2, 1)` looks to Walker and Studio exactly like one before the cutover, and is harmless. As belt and
  braces, still migrate only test databases from the branch between Task 2 and Task 3.
- **Every migration file sets its own version** (`UPDATE metatube.schema_version SET version = N` at its end; 0003
  also sets `compat = 2`). Verbatim copies applied by another tool (Studio's fixtures) then leave the right row. The
  runner's own update after the last file stays and is harmless.
- **What Walker reads:** `metatube.publication(subject, series, episode, lang, run_id, rendition_id, status)`.
  - A run is published when a row of its natural key has `status IN ('scheduled', 'live')`.
  - `rendition_id` is NULL for today's uploads and for every migrated `yt_video` row.
  - Keep those names and meanings exactly (Walker's `src/walker/store/rows.py` `published()`).
- **Keys:** `''`, never NULL, in `subject`, `series`, `episode`, `lang`, `run_id`. `run_id = ''` means "run unknown"
  and may be filled once.
- **The guard:** a publication that holds a post id is never deleted, its `post_id` never changes, and its key never
  changes. Nothing truncates `publication` or `publication_revision`. This is the `yt_video` guard, carried over and
  tightened.
- **One writer:** MetaTube is the only writer of `metatube`. Studio and Walker read it; no foreign key crosses
  schemas.
- **Without `store:`** nothing here runs, and psycopg/azure are never imported (the existing subprocess test keeps
  passing).
- **No echoes:** a Postgres message is never echoed (it can carry the URL). Refusals name a SQLSTATE class or say a
  plain sentence.
- **Times** are UTC; orderings by time break ties on `id`.
- **Version:** 2.0.0, set in Task 6 (`skills/metatube/helper/pyproject.toml` and `.claude-plugin/plugin.json`).

## Decisions

1. **Version 2.0.0.** This repo's `store-schema.md` says "Within MetaTube 0.x and 1.x `compat` stays 1". The cutover
   drops and renames tables, so compat moves to 2, and by that sentence the major version moves past 1. 2.0.0 also
   lines up with Walker 2.0.0, the same milestone. 1.0.0 would need that sentence rewritten after the fact; 0.8.0
   breaks it.

2. **Studio: option (a), plus one narrow view for Walker 1.0.x only.** 0003 drops every `yt_*` table and `channel`
   and sets compat 2. Studio 1.1.0 (untagged) reads only the neutral tables and declares `Need("metatube", 3, 2,
   ...)`. A store not yet cut over shows Studio's store page: "run metatube-helper store migrate".
   - **Why not (b), `yt_*` views for compat-1 readers:** keeping a promise to compat-1 readers needs compat to stay
     1. A MetaTube 0.7.1 would then still pass its own check and write. Postgres views over one table are updatable,
     so 0.7.1 would write through them into the new tables, past the new rules. Compat 2 is the only thing that stops
     0.7.1 before it writes: its `metatube_problem` refuses another compat, and so does its `migrate`. Studio must
     change anyway, because the sidecar, the analytics key and the playlist privacy change shape.
   - **Why not "Studio reads whichever exists", as Walker does:** Studio has eight queries on MetaTube's tables, not
     one. Two code paths, each with its tests, to save one `store migrate` on a store whose owner runs both tools is a
     bad trade.
   - **The one view:** MetaTube's published contract promised Walker that `yt_video(subject, series, episode, lang,
     run_id, video_id)` "keeps its name and columns in every migration". Walker 1.0.1 (tagged, on the laptop) reads
     it through `to_regclass` for `store.footage: published`. Dropping it would make 1.0.1 think nothing is
     published, and it would stop storing the footage of published runs.
     - 0003 therefore creates `metatube.yt_video` as a **read-only view**: `SELECT DISTINCT subject, series,
       episode, lang, run_id, post_id AS video_id FROM metatube.publication WHERE platform = 'youtube' AND status IN
       ('scheduled', 'live')`. `DISTINCT` makes it not updatable.
     - It reads `publication`; it is not a second truth (anti-goal 3 is about two tables holding one fact).
     - Walker 2.0 never reads it: it finds `publication` first. The view is dropped at the next compat move.
     - Walker 1.0.1's query names `subject … run_id`, so the planner serves the view through `publication_run` and
       applies the platform and status filter to those few rows (Task 3 checks the plan).

3. **The schema.** This DDL is the contract Task 6 documents. 0002 creates `destination`, `pin`, `collection` and
   the three analytics tables, which no other tool reads. 0003 creates `publication` and `publication_revision`,
   with their indexes and their guard, no-truncate and frozen triggers, inside the cutover transaction and before the
   moves; `publication_revise` comes after the moves (Decision 10, Task 3). So `metatube.publication` exists only
   once the cutover has committed.

   ```sql
   CREATE TABLE metatube.destination (
     id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
     platform text NOT NULL CHECK (platform IN ('youtube', 'linkedin', 'x', 'instagram', 'facebook')),
     account_id text NOT NULL, title text NOT NULL, added_at timestamptz NOT NULL DEFAULT now(),
     UNIQUE (platform, account_id), UNIQUE (id, platform));

   CREATE TABLE metatube.publication (
     id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
     destination_id bigint NOT NULL, platform text NOT NULL,
     subject text NOT NULL, series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL,
     run_id text NOT NULL, short_number integer, rendition_id text CHECK (rendition_id ~ '^[0-9a-f]{64}$'),
     post_id text, url text,
     status text NOT NULL CHECK (status IN ('draft', 'scheduled', 'live', 'removed')),
     posted_at timestamptz,
     title text, description text, tags text[], platform_meta jsonb NOT NULL DEFAULT '{}',
     metadata_updated_at timestamptz NOT NULL DEFAULT now(), created_at timestamptz NOT NULL DEFAULT now(),
     FOREIGN KEY (destination_id, platform) REFERENCES metatube.destination (id, platform),
     CONSTRAINT publication_draft_iff_no_post CHECK ((post_id IS NULL) = (status = 'draft')),
     UNIQUE (platform, post_id));
   CREATE UNIQUE INDEX publication_key ON metatube.publication
     (destination_id, subject, series, episode, lang, run_id, short_number, rendition_id) NULLS NOT DISTINCT
     WHERE status <> 'removed';
   CREATE INDEX publication_run ON metatube.publication (subject, series, episode, lang, run_id);
   CREATE INDEX publication_scheduled ON metatube.publication (platform) WHERE status = 'scheduled';

   CREATE TABLE metatube.publication_revision (
     id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
     publication_id bigint NOT NULL REFERENCES metatube.publication,
     kind text NOT NULL CHECK (kind IN ('cutover', 'posted', 'edited', 'applied')), post_id text NOT NULL,
     title text, description text, tags text[], platform_meta jsonb NOT NULL, changed text[] NOT NULL,
     at timestamptz NOT NULL DEFAULT now(), by text NOT NULL);

   CREATE TABLE metatube.pin (
     destination_id bigint NOT NULL REFERENCES metatube.destination, subject text NOT NULL,
     series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL, pin_run text,
     blank_caption boolean NOT NULL DEFAULT false, PRIMARY KEY (destination_id, subject, series, episode, lang));

   CREATE TABLE metatube.collection (
     id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, destination_id bigint NOT NULL, platform text NOT NULL,
     subject text NOT NULL, series text NOT NULL, lang text NOT NULL,
     kind text NOT NULL CHECK (kind IN ('episodes', 'shorts')), platform_id text,
     title text NOT NULL, description text NOT NULL, platform_meta jsonb NOT NULL DEFAULT '{}',
     added jsonb NOT NULL DEFAULT '[]',
     FOREIGN KEY (destination_id, platform) REFERENCES metatube.destination (id, platform),
     UNIQUE (destination_id, subject, series, lang, kind), UNIQUE (platform, platform_id));

   CREATE TABLE metatube.publication_daily (platform text NOT NULL, post_id text NOT NULL, day date NOT NULL,
     views bigint, engaged_views bigint, minutes double precision, avd_s double precision, avp double precision,
     likes bigint, shares bigint, comments bigint, subs_gained bigint,
     fetched_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (platform, post_id, day));
   CREATE TABLE metatube.publication_traffic (platform text NOT NULL, post_id text NOT NULL, source text NOT NULL,
     views bigint NOT NULL, start_day date NOT NULL, end_day date NOT NULL,
     fetched_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (platform, post_id, source));
   CREATE TABLE metatube.publication_retention (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
     platform text NOT NULL, post_id text NOT NULL, fetched_at timestamptz NOT NULL DEFAULT now(),
     views_at_fetch bigint, points jsonb NOT NULL);
   ```

   **Column map:**
   - `channel(channel_id, title, added_at)` -> `destination('youtube', account_id, title, added_at)`.
   - `yt_video`:
     - `channel_id` -> `destination_id`, with `platform` 'youtube'.
     - `video_id` -> `post_id`, with `url` = `https://www.youtube.com/watch?v=<id>`.
     - The key columns as they are; `rendition_id` NULL.
     - `sidecar` -> `title`, `description`, `tags`, `platform_meta` (Decision 4).
     - `sidecar_updated_at` -> `metadata_updated_at`; `published_at` -> `posted_at`; `first_seen_at` -> `created_at`.
     - `status` from Decision 5.
   - `yt_pin` -> `pin`, through the destination.
   - `yt_playlist`: `playlist_id` -> `platform_id`, `privacy` -> `platform_meta.privacy`, the rest as they are.
   - `yt_daily/_traffic/_retention` -> `publication_daily/_traffic/_retention`, with `platform` 'youtube' and
     `video_id` -> `post_id`.

   **Why `platform` sits on `publication`:** post ids are unique only per platform. The composite foreign key keeps
   it equal to the destination's, so it is one fact, enforced, not two.

   **Indexes:**
   - `publication_key` is the key among rows not removed.
   - `publication_run` serves Walker's `published()` and the `yt_video` view.
   - `publication_scheduled` serves `promote_due`. It is a partial index, so it holds only scheduled rows, usually
     none.

4. **The sidecar splits; it never sits whole in the row.**
   - **Columns:** `title` and `description` go to their columns when they are strings, `tags` when it is a list of
     strings.
   - **Wrong types:** any of the three of another type stays in `platform_meta` under its own key, so a malformed
     imported sidecar still round-trips.
   - **NULL** in a column means "the sidecar had no such key".
   - **`video_id`** is dropped: `post_id` is the truth.
   - **Every other key** stays in `platform_meta` verbatim, as `sidecar_json` wrote it: `privacy`, `publish_at`,
     `category_id`, `default_language`, `default_audio_language`, `made_for_kids`, `uploaded_at`. `uploaded_at` stays
     as ytstudio wrote it (its UTC offset as written), so the file beside a video still equals its row; `posted_at` is
     the queryable time (Decision 5).
   - **Joining back:** `platform_meta`, plus each non-NULL column, plus `video_id: post_id` when there is a post.
   - **Comparisons** of sidecars ignore `video_id`. The id is compared on its own, as every caller already does,
     because a draft file may say `video_id: null` and the row cannot.

5. **Times and status.**
   - **One time rule for both sides.** A time counts only when it matches
     `\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})`, which requires an explicit offset.
     - Python's `youtube.offset_time(text) -> datetime | None` calls `PUBLISH_AT_RE.fullmatch`, then
       `datetime.fromisoformat`. It uses `fullmatch`, never `match` or `search` with `$`: `$` also matches before a
       trailing newline.
     - SQL's `metatube.ts_or_null(text)` checks `text ~ '^…$'` with the same pattern, then casts, with an exception
       handler for an impossible date such as `2027-02-30`.
     - Anything else is NULL/None: naive times, bare dates, `tomorrow`, `now`, `infinity`, `soon`. So Postgres's own
       readings (a naive time in the session's TimeZone, `tomorrow`) never reach a status or a `posted_at`.
   - **Statuses:**
     - `draft`: no post id.
     - `scheduled`: a post id, and `offset_time(platform_meta.publish_at)` later than now.
     - `live`: a post id otherwise.
     - `removed`: the post was replaced after YouTube said it is gone (Decision 6).
     - The cutover maps `video_id` NULL to draft, and otherwise to scheduled or live by this rule.
   - **Promotion.** `publications.promote_due(store)` moves a scheduled row whose time has passed to `live`.
     - It runs at the start of every store-mode command (`mode.open_context`). That includes `walker-status`, which
       Studio polls, so it runs often.
     - It is one UPDATE served by the partial index `publication_scheduled`. It usually finds no scheduled row and
       writes nothing.
     - The `_metatube_store()` commands (`store status`, `channel list|register`) and `store migrate` do not promote.
     - A promotion writes no revision: status is not metadata.
     - Walker treats both statuses as published, so a late promotion changes nothing for it.
   - **Not detected:** a video deleted by hand in YouTube Studio stays `live` until someone runs `set-video-id
     --replace-deleted`. This is as today, where its `yt_video` row kept its id. The contract says so.
   - **`posted_at`** is the upload time, not the go-live time of a scheduled video. It comes from `offset_time` of
     the sidecar's `uploaded_at`, or else from YouTube's `published_at` (`videos show`); naive, date-only or words
     leave it NULL. The cutover copies `published_at` as it is. The contract says so.

6. **Replacing a deleted video makes a new publication.**
   - **When:** `set-video-id --replace-deleted`, after the channel check and YouTube's answer that the old video is
     gone.
   - **One transaction, in this order:**
     1. `set_config('metatube.remove_post_id', <old>, true)`.
     2. The old row goes to `removed`.
     3. A new row is inserted with the same key and metadata and the new `post_id`.
   - **The order is load-bearing:** the partial unique index only frees the key once the old row is `removed`. Done
     the other way round, the insert fails with a unique violation. A SQL comment in `publications.replace` says so,
     and a test pins it.
   - **What follows from it:**
     - `post_id` never changes at all.
     - A removed row keeps its revisions and its analytics.
     - The unique key holds only among rows not removed.
     - A removed row is frozen: the guard refuses any update to it.
   - **Reads:** every MetaTube read of "the row of a key", the video ids of a source, and the export filter on
     `status <> 'removed'`. `claimed` (the ids held, for import) includes removed rows, since their ids stay unique.

7. **Pins stay their own table, per destination** (`metatube.pin`). A pin says which run MetaTube publishes for an
   episode and language on one account. It is about choosing, not about a post, so it is not a publication.
   `blank_caption` stays a column: captions are not YouTube's alone.

8. **Collections keep `added` as a JSON list of post ids**, in order.
   - **Why not a join table:** the list's ids include posts no publication holds (a video added by hand, a replaced
     one), and the playlist code compares lists. A join table would lose both, for no reader.
   - **A playlist planned but not created** has `platform_id` NULL. Several may; the unique key ignores NULLs.
   - **`privacy`** moves to `platform_meta`: it is a YouTube playlist's setting.

9. **Analytics are keyed by `(platform, post_id)`, with no foreign key.**
   - The numbers are the platform's, about one post, fetched by its id.
   - Keyed by publication id, every old `yt_daily` row would need to find its row. But the rows of replaced videos
     match no `yt_video` row today.
   - Keyed by post id, every row migrates as it is, and a removed post's numbers stay with it.
   - A reader joins `publication` on `(platform, post_id)`.

10. **Revisions: a trigger for the record, plus one row when YouTube gets the change.**
    - **The vocabulary of `changed`:** the names, among `title`, `description`, `tags` and `platform_meta`, of the
      columns concerned. `platform_meta` is one entry, whichever of its keys changed. The list is in that order.
    - **The trigger** (`AFTER INSERT OR UPDATE ON publication`, `publication_revise`):
      - **`posted`:** a row that gets a post id writes one `posted` revision. That covers an insert with a post id,
        and an update from NULL to an id. A single statement that sets the post id and also changes metadata writes
        only this one revision, with no `edited` beside it. `changed` is `'{}'`: a baseline, compared with nothing.
      - **`edited`:** a row that already had a post id and whose title, description, tags or `platform_meta` changed
        writes `edited`. `changed` holds the columns that differ (`IS DISTINCT FROM`).
      - **Nothing else writes a revision:** a change to `status` (promotion, removal), `posted_at`, `url` or
        `metadata_updated_at` alone writes none.
      - **Values:** each revision holds the row's four values after the change.
    - **`applied`** is not written by the trigger.
      - When `update --execute` in store mode gets exit 0 from ytstudio, `publications.record_applied(cur, dest, key,
        sent)` inserts it. It holds the values sent and the row's `post_id`.
      - `changed` holds the columns the update sent, in the same vocabulary: `title`, and `description` and `tags`
        when sent. `update` never sends `platform_meta`.
      - It dates when YouTube got the change. That is what spec §8 wants revisions for: reading analytics against
        them. `edited` dates MetaTube's decision.
    - **`cutover`:** 0003 writes one per migrated row that has a post id. `at` = `sidecar_updated_at`, `by` =
      `'metatube 0003 cutover'` written literally, and `changed` = `'{}'`. 0003 creates the `publication_revise`
      trigger after its moves, so the moved rows write no `posted`. `PgStore.migrate` runs the files on its
      own connection's `conn.transaction()`, not `PgStore.transaction()`, so `metatube.by` is not set during a
      migration. Nothing overrides the cutover's `by`.
    - **`by`:** `coalesce(nullif(current_setting('metatube.by', true), ''), session_user)`.
      - With `missing_ok`, a custom setting never defined in the session reads NULL.
      - Once `set_config(..., true)` has defined it in a session, it reads `''` after that transaction ends, not NULL.
        Hence the `nullif`: a pooled or reused session that wrote before still falls back to `session_user`.
      - `PgStore.transaction()` sets `metatube.by` to `metatube-helper <version> on <hostname>` in every write
        transaction.
    - **Append-only:** a trigger refuses update, delete and truncate on revisions; inserts are allowed.
    - **Thumbnails are not revisioned for now.** MetaTube keeps no record of a thumbnail (it uploads the file beside
      the video). Deferred until one is stored.

11. **The cutover.**
    - **Running the files:** `PgStore.migrate(lock_timeout: str = "30s") -> dict` takes
      `pg_advisory_lock(hashtext('metatube.migrate'))` and reads the version. In **one transaction** it runs `SET
      LOCAL lock_timeout = <lock_timeout>` (from Python, a parameter: the SQL files hold none) and every pending file
      in order.
    - **Starting points:**
      - A fresh store runs 0001+0002+0003.
      - A 0.7.1 store at `(1, 1)` runs 0002+0003.
      - A store left at `(2, 1)` (migrated at Task 2's commit, or by a run of 0002 alone) runs 0003.
      - At `(3, 2)` nothing runs: a second machine waiting on the advisory lock finds the work done.
    - **Compat checks:** a compat newer than 2 is refused ("update MetaTube"). Compat 1 is allowed only while 0003 is
      pending. A store at `(2, 1)` is still a compat-1 store, so 0.7.1 keeps working there and writes `yt_*` (nothing
      has moved yet).
    - **No write lost to a concurrent 0.7.1.**
      - Under READ COMMITTED, each `INSERT ... SELECT`, the count check and the drops take a fresh snapshot. A 0.7.1
        on another machine passed its compat check before the migrate began. If it committed between the copy and
        the `DROP`, its write would be lost, and the counts would still match.
      - So 0003 begins with `LOCK TABLE metatube.channel, metatube.yt_video, metatube.yt_pin, metatube.yt_playlist,
        metatube.yt_daily, metatube.yt_traffic, metatube.yt_retention IN EXCLUSIVE MODE`.
      - The lock waits for writes in flight to commit, then blocks new ones until the transaction ends, so every later
        statement sees them. Reads still pass. The `DROP`s at the end take ACCESS EXCLUSIVE anyway.
      - **Why not REPEATABLE READ:** it gives one snapshot, but it does not stop a write committed after it, which the
        drop would then destroy. SERIALIZABLE does not cover DDL.
    - **Timeouts and deadlocks:**
      - `lock_timeout` bounds each lock request, not the whole migration. The seven table locks and the `DROP`s'
        ACCESS EXCLUSIVE can each wait up to the timeout, and while a `DROP` waits, new readers of that table queue
        behind it.
      - A lock not granted in time fails with `lock_not_available` (55P03).
      - `LOCK TABLE` with a list takes its locks one table at a time. A 0.7.1 transaction that holds `channel` or
        `yt_video` and then waits on `yt_daily` can deadlock with the migrate. Postgres then aborts one side with
        `deadlock_detected` (40P01) after `deadlock_timeout`.
      - `migrate` maps both 55P03 and 40P01 to "another MetaTube is writing to the store; try again". The store is
        left as it was.
    - **Idempotence and refusals:**
      - 0003 is idempotent by the version check, not by `IF NOT EXISTS`.
      - A store where a `metatube.publication` already exists before the cutover (made by hand) fails on 0003's
        `CREATE TABLE`, rolls back, and is reported with its SQLSTATE class.
    - **The count check:** inside 0003, before the drops, a `DO` block compares counts. It checks destinations =
      channels, publications = `yt_video` rows, `cutover` revisions = rows with a video id, pins, collections, and
      each analytics table. A difference raises `metatube cutover: <table> has <n> rows, expected <m>`, and nothing is
      kept.
    - **The report:** a real migrate returns `{"applied": [...], "cutover": {"before": {...}, "after": {...}, "notes":
      [...]}}`. The `cutover` block is present when 0003 ran.
    - **The dry run takes no locks.** `store migrate --dry-run` calls `PgStore.preview() -> dict` and never runs a
      migration file. In one REPEATABLE READ, read-only snapshot (plain SELECTs, nothing held after), it reports:
      - `would_apply`: the pending files;
      - when 0003 is pending, `before`: the count of every `yt_*` table and `channel`;
      - `would_become`: publications per status, computed in Python with `youtube.status_of` over `(video_id,
        sidecar->>'publish_at')`, so it needs no SQL function that may not exist yet; drafts; rows with `run_id =
        ''`; Shorts; playlists with no id; analytics rows whose video id no row holds;
      - `notes`: sidecars whose `video_id` differs from the row's (the row's wins), unparseable `publish_at` or
        `uploaded_at`, sidecar fields of the wrong type kept in `platform_meta`, playlists with no id, orphan
        analytics, and rows with `run_id = ''`.
      The real migrate proves the moves and rolls back on a mismatch.
    - **Recording the cutover:** 0003 ends with `UPDATE metatube.schema_version SET version = 3, compat = 2,
      applied_at = now()`. Readers tell the cutover by `to_regclass('metatube.publication') IS NOT NULL` (§13), and
      MetaTube's own tools by the version.

12. **The guard's messages.**
    - Refusals on a row with a post id start `metatube: post <post_id> …`, the same words as `yt_video`'s guard:
      `cannot be deleted`, `cannot be changed or removed`, `cannot be moved to another destination, key or run`,
      `was removed and cannot change`, `can be removed only by replace-deleted`.
    - A draft (no post id) is never refused by the guard, with one exception. An update that gives it a status other
      than `draft` raises `metatube: draft <publication id> has no post id, so its status stays draft`.
    - On insert, the same condition is the named constraint `publication_draft_iff_no_post`. `plain_error` maps it to
      `a publication without a post id is a draft, and one with a post id is not`.
    - `plain_error` passes on the `metatube: ` messages without the prefix, as it does today.

13. **The adapter boundary.**
    - `platforms/youtube.py` takes what the store layer itself asks of YouTube: the sidecar split and join, the time
      and status rules, the post URL, the account (`channel.live_channel`), and "is this post gone"
      (`ytstudio.video_exists`).
    - `platforms.get(name)` finds an adapter by platform name.
    - The publishing verbs (upload, update, playlists, captions, analytics queries) stay in `ytstudio.py` and the
      YouTube-only commands that call them. Their shape for a second platform is unknown until its tool is (spec §2),
      and an interface guessed from one implementation would be rewritten for LinkedIn.

14. **What the user sees: only `store migrate` and `store status`.**
    - Commands, arguments, `metatube.yaml` (still keyed by channel), sidecar files and messages stay.
    - The CLI and the code keep calling a YouTube destination a channel (`--channel`, `YtKey`, `channel
      list/register`). Renaming would be churn with no reader.
    - `store status` adds `destinations: [{platform, account_id, title}]` beside `channels`.
    - `store migrate` adds `cutover` to its output, and gains `--dry-run`.

## Review Focus

1. **A store half-migrated or hand-touched:**
   - A store migrated at Task 2's files, then migrated with 0003, ends identical (schema and rows) to one migrated
     straight through.
   - A count that does not match rolls everything back.
   - A `publication` made by hand is refused.
   - A released helper never commits 0002 without 0003: `test_two_machines_cut_over_once` asserts `applied == [2, 3]`
     in one transaction.
   - Tests in Task 3.
2. **Two machines migrating a seeded 0001 store at once:** one cutover, one `applied == []`, no count doubled. Test in
   Task 3.
3. **A 0.7.1 helper, Studio 1.0.x, or Walker 1.0.1 after the cutover:**
   - 0.7.1 and Studio refuse at compat 2 before any write.
   - 0.7.1 still works at `(2, 1)`.
   - A write into the `yt_video` view fails.
   - Walker 1.0.1's exact `published()` query reads the view and finds scheduled and live runs.
   - Tests in Tasks 2 and 3.
4. **The awkward rows:** each maps to its own row and round-trips to an equal sidecar. Seeded in Task 3; the
   round-trip is pinned in Task 1.
   - `run_id = ''` (filled once later).
   - Shorts (`short_number`) beside their episode's cut.
   - One run on two channels.
   - A playlist with no id.
   - A draft sidecar with `video_id: null`.
   - `tags` that is not a list.
5. **A replaced (deleted) video:** a removed row and a new row. Test in Task 4.
   - The old id's analytics remain readable by post id.
   - `walker-status`, export and import see only the new id.
   - An import naming the old id is a conflict.
   - Done in the wrong order, the insert fails on the key.
6. **A 0.7.1 writing while the cutover runs** (`write-sidecar` on a posted row, an analytics upsert, in a transaction
   open on another connection):
   - The migrate waits for it, and the write is in `publication` (or `publication_daily`) afterwards.
   - A lock not granted in time, or a deadlock, says "try again" and leaves the store as it was.
   - Tests in Task 3.
7. **Times that Python and Postgres read differently** (naive, `Z`, `+05:30`, `tomorrow`, `soon`, date-only, a
   trailing newline) for `publish_at` and `uploaded_at`: `offset_time` and `ts_or_null` agree on every one. Test in
   Task 2.

---

## File Structure

- `skills/metatube/helper/src/metatube_helper/platforms/__init__.py` (new): the `Platform` protocol, `Metadata`, `get`.
- `.../platforms/youtube.py` (new): the YouTube adapter.
- `.../store/migrations/0002_neutral_schema.sql` (new): `destination`, `pin`, `collection`, the analytics tables,
  `ts_or_null`, `version = 2`.
- `.../store/migrations/0003_cutover.sql` (new): the lock, `publication` and `publication_revision` with their
  indexes and triggers, the moves, the count check, the drops, the view, `(3, 2)`.
- `.../store/rows.py`: `COMPAT` 2, `metatube_problem`, `migrate(lock_timeout)` (one transaction, the lift, the
  counts), `preview()`, destinations, `metatube.by`, and `plain_error` for composite keys and the new messages.
- `.../store/cutover.py` (new): `counts(cur)`, `preview(cur)`, `notes(cur)`, read-only SQL plus Python's status rule.
- `.../store/publications.py` (new): every statement on `publication`, `pin` and `collection`; `promote_due`;
  `record_applied`.
- `.../store/source.py`, `transfer.py`, `analytics.py`, `mode.py`, `channel.py`, `cli.py`: moved onto the above.
- Tests:
  - `tests/store_seed.py`: `apply_files`, `seed_v1`, `seed_publication`, `fingerprint`.
  - New: `tests/test_platform_youtube.py`, `tests/test_store_cutover.py`.
  - Ported: the existing `test_store_*.py` and `test_analytics*.py`.
- Docs: `docs/reference/store-schema.md`, `skills/metatube/SKILL.md`, `README.md`.
- walker-studio (Task 7):
  - `backend/src/studio/store/{schemas,gate,metatube_read}.py`, `backend/src/studio/review/channel.py`.
  - `backend/tests/pg.py`, `backend/tests/fixtures/store/metatube_000{2,3}.sql`, and five test files.

---

### Task 1: The YouTube adapter (pure)

**Files:**
- Create: `skills/metatube/helper/src/metatube_helper/platforms/__init__.py`, `.../platforms/youtube.py`
- Test: `skills/metatube/helper/tests/test_platform_youtube.py`

**Interfaces:**
- Produces:
  - **`platforms.Metadata`** (a frozen dataclass): `title: str | None`, `description: str | None`,
    `tags: list[str] | None`, `platform_meta: dict`.
  - **`platforms.Platform`** (a Protocol):
    - `NAME: str`
    - `split(sidecar: dict) -> Metadata`
    - `join(meta: Metadata, post_id: str | None) -> dict`
    - `status_of(post_id: str | None, platform_meta: dict, now: datetime) -> str`
    - `url_of(post_id: str) -> str`
    - `account(profile: str) -> tuple[str, str]`: the account's id and title.
    - `post_gone(post_id: str, profile: str) -> bool | None`: None when it could not tell.
  - **`platforms.get(name: str) -> Platform`**: a ValueError `no adapter for platform <name>` when unknown.
  - **`youtube`'s constants and helpers:**
    - `youtube.NAME = "youtube"`, `youtube.MOVED = ("title", "description", "tags")`.
    - `youtube.same_metadata(a: dict, b: dict) -> bool`: `split(a) == split(b)`.
    - `youtube.PUBLISH_AT_RE`: Decision 5's pattern, unanchored, used with `fullmatch`. Task 2's SQL copies it
      between `^` and `$`.
    - `youtube.offset_time(text) -> datetime | None`.
    - `youtube.posted_at_of(platform_meta: dict) -> datetime | None`: `offset_time` of `uploaded_at`.
    - `youtube.TIME_CASES`: the shared list for Task 2's agreement test:
      `["2027-01-01T00:00:00", "2027-01-01T00:00:00Z", "2027-01-01T00:00:00+05:30", "2027-01-01 00:00+0530",
      "2027-01-01T00:00:00+00:00\n", "2027-02-30T00:00:00+00:00", "tomorrow", "now", "infinity", "soon",
      "2027-01-01", ""]`.
  - **`youtube.account`** wraps `channel.live_channel`. **`youtube.post_gone`** returns `not exists` from
    `ytstudio.video_exists`, or None when that is None. Both import lazily.

- [ ] **Step 1: Write the failing tests**

```python
def test_split_moves_text_and_tags_and_drops_video_id():
    m = youtube.split({"title": "T", "description": "D", "tags": ["a", "b"], "privacy": "public",
                       "category_id": "28", "video_id": "abc", "uploaded_at": "2026-12-11T10:00:00+05:30"})
    assert m == Metadata("T", "D", ["a", "b"], {"privacy": "public", "category_id": "28",
                                                "uploaded_at": "2026-12-11T10:00:00+05:30"})
def test_join_round_trips_every_fixture_sidecar()   # each tests/fixtures/**/*.yaml sidecar: sidecar_json(load) == join(split(x), x.get("video_id")) minus a None video_id
def test_empty_sidecar_round_trips(): assert youtube.join(youtube.split({}), "vid") == {"video_id": "vid"}
def test_wrong_types_stay_in_platform_meta():
    m = youtube.split({"title": 7, "tags": "a,b"}); assert m.title is None and m.tags is None
    assert m.platform_meta == {"title": 7, "tags": "a,b"} and youtube.join(m, None) == {"title": 7, "tags": "a,b"}
def test_same_metadata_ignores_video_id(): assert youtube.same_metadata({"title": "T", "video_id": None}, {"title": "T", "video_id": "x"})
def test_status_rule():   # now = 2026-12-14T00:00Z
    assert youtube.status_of(None, {"publish_at": "2027-01-01T00:00:00+00:00"}, now) == "draft"
    assert youtube.status_of("v", {"publish_at": "2027-01-01T00:00:00+00:00"}, now) == "scheduled"
    assert youtube.status_of("v", {"publish_at": "2026-01-01T00:00:00+00:00"}, now) == "live"
    assert youtube.status_of("v", {}, now) == "live"
def test_offset_time_reads_only_explicit_offsets():
    assert [youtube.offset_time(c) is not None for c in youtube.TIME_CASES] == \
        [False, True, True, True, False, False, False, False, False, False, False, False]
def test_posted_at_of_uses_the_same_rule(): assert youtube.posted_at_of({"uploaded_at": "2026-12-11"}) is None
def test_url_of(): assert youtube.url_of("abc") == "https://www.youtube.com/watch?v=abc"
def test_get_unknown_platform(): pytest.raises(ValueError, platforms.get, "myspace")
def test_post_gone_maps_video_exists(monkeypatch)   # video_exists False -> True, True -> False, None -> None
```

- [ ] **Step 2:** `uv run pytest -q tests/test_platform_youtube.py`: FAIL (no module).
- [ ] **Step 3:** Write the two modules. `offset_time` calls `PUBLISH_AT_RE.fullmatch`, then `datetime.fromisoformat`
  (a `Z` read as `+00:00`; a ValueError means None). `status_of` and `posted_at_of` both use it.
- [ ] **Step 4:** Same command: PASS; `uv run pytest -q` stays green.
- [ ] **Step 5:** Commit `platforms: the YouTube adapter (sidecar split and join, times, status, url)`.

### Task 2: Migration 0002 (the neutral schema), the version rule, destinations

**Files:**
- Create: `skills/metatube/helper/src/metatube_helper/store/migrations/0002_neutral_schema.sql`. It holds Decision
  3's DDL for `destination`, `pin`, `collection` and the analytics tables, plus `ts_or_null`, and ends with `UPDATE
  metatube.schema_version SET version = 2, applied_at = now()` (compat stays 1). It does not create `publication` or
  `publication_revision`, and it locks, moves and drops nothing.
- Modify: `.../store/rows.py`, `.../channel.py` (`ensure_registered` through `store.destinations`)
- Test: `skills/metatube/helper/tests/test_store_schema.py` (ported), `tests/store_seed.py`

**Interfaces:**
- Consumes: `platforms.youtube.NAME`, `PUBLISH_AT_RE`, `TIME_CASES`, `offset_time`.
- Produces:
  - **SQL in 0002:**
    - `metatube.ts_or_null(text) RETURNS timestamptz` (Decision 5; `IMMUTABLE` not claimed).
  - **The version rule in `rows.py`:**
    - In this task `rows.COMPAT` stays 1 and `NEEDS` becomes 2: a store this task migrates is `(2, 1)` with nothing
      pending, and this task's suite is green on its own. `metatube_problem` is unchanged (compat other than 1 ->
      "update MetaTube"). `COMPAT = 2` and the compat-1 message come with 0003 in Task 3.
    - `PgStore.migrate(lock_timeout: str = "30s") -> dict` per Decision 11: one transaction for every pending file,
      `SET LOCAL lock_timeout` from Python. The files run through `PgStore._apply_pending(conn, files, lock_timeout)
      -> None`; `migrate`'s own `except psycopg.Error` turns 55P03 and 40P01 into `StoreError("another MetaTube is
      writing to the store; try again")` (through `rows.migrate_error(e) -> StoreError`), and releases the advisory
      lock in its `finally` as today.
  - **Destinations:**
    - `PgStore.register_destination(platform: str, account_id: str, title: str) -> int`.
    - `PgStore.destinations() -> list[tuple[str, str, str]]`: (platform, account_id, title).
    - `PgStore.register_channel(channel_id, title)` and `channels() -> dict[str, str]` stay, as YouTube wrappers.
  - **`metatube.by`:** `PgStore.transaction()` runs `SELECT set_config('metatube.by', %s, true)` with `rows.BY` =
    `f"metatube-helper {importlib.metadata.version('metatube-helper')} on {socket.gethostname()}"`.
  - **`plain_error`:**
    - `_KEY_DETAIL` also reads composite keys (`Key (platform, post_id)=(youtube, X)`).
    - A unique violation on `post_id` -> `video X is already recorded for another video`.
    - A unique violation on `platform_id` -> `playlist X is already recorded for another series`.
    - `publication_draft_iff_no_post` -> Decision 12's sentence.
  - **`tests/store_seed.py`:**
    - `apply_files(url, numbers)`: executes the named migration files in one transaction, as Studio's fixtures do.
      `apply_files(url, [1])` is a 0.7.1 store.
    - `seed_publication(url, channel, *, subject, series="", episode="", lang="en", run_id, short=None, post_id=None,
      sidecar=None) -> int`.

- [ ] **Step 1: Write the failing tests.** Here the store fixture is migrated through 0002 only, so the store is `(2,
  1)` with empty neutral tables and no `publication`. The `yt_video` guard tests are ported to `publication` in Task 3,
  not dropped.

```python
def test_needs_counts_the_migration_files(): assert NEEDS == 2           # 3 after Task 3
def test_0002_creates_beside_yt(pg_url)                  # apply_files [1]; migrate()["applied"] == [2]; schema == (2, 1); yt_video is still a table; destination, pin, collection, publication_daily/_traffic/_retention exist and are empty; to_regclass('metatube.publication') and to_regclass('metatube.publication_revision') are NULL (Walker and Studio see a store before the cutover)
def test_0_7_1_still_works_at_2_1(pg_url)                # at (2, 1): 0.7.1's metatube_problem (COMPAT 1, NEEDS 1, copied into the test as it was) returns None; an INSERT into yt_video with 0.7.1's SQL succeeds
def test_times_python_and_sql_agree(store)               # for c in youtube.TIME_CASES: SELECT metatube.ts_or_null(c) == youtube.offset_time(c) (both None, or equal instants); again under SET TimeZone = 'Asia/Kolkata'
def test_compat_2_says_update(store, pg_url)             # schema_version set to compat 2: "update MetaTube" (in this task COMPAT is 1)
def test_two_migrates_at_once_apply_each_file_once(pg_url)  # the existing test: one thread "applied" [1, 2], the other []; schema (2, 1)
def test_migrate_maps_deadlock_and_lock_timeout(pg_url, monkeypatch)  # monkeypatch PgStore._apply_pending to raise psycopg.errors.DeadlockDetected, then LockNotAvailable: migrate() raises StoreError "another MetaTube is writing to the store; try again"; afterwards pg_try_advisory_lock(hashtext('metatube.migrate')) succeeds on another connection (the lock was released) and schema is unchanged
def test_register_destination_upserts_title(store)
def test_channels_are_youtube_destinations(store)        # register_destination('linkedin', ...) is not in channels()
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_schema.py`: FAIL.
- [ ] **Step 3:** Write 0002. Change `rows.py` (`migrate` per Decision 11, `lock_timeout` set from Python) and
  `channel.ensure_registered`.
- [ ] **Step 4:** Same command: PASS.
- [ ] **Step 5:** Commit `store: migration 0002, the unread neutral tables beside yt_* (compat 1)`.

### Task 3: Migration 0003 (the cutover), its check, the dry run

**Files:**
- Create: `.../store/migrations/0003_cutover.sql` (written whole here), `.../store/cutover.py`
- Modify: `.../store/rows.py` (`NEEDS` 3, `COMPAT = 2`; `metatube_problem`: None at `(>= NEEDS, 2)`, compat 1 ->
  `("the metatube schema is from before MetaTube 2.0's cutover (compat 1)", MIGRATE)`, compat > 2 -> "update
  MetaTube"; `migrate` allows compat 1 while 0003 is pending; `preview()`), `.../cli.py` (`cmd_store_migrate`,
  `--dry-run`)
- Test also: `skills/metatube/helper/tests/test_store_schema.py` gets the `publication` guard and revision tests
  (moved from Task 2's plan, run on a store at `(3, 2)`)
- Test: `skills/metatube/helper/tests/test_store_cutover.py`, `tests/store_seed.py` (`seed_v1`, `fingerprint`)

**Interfaces:**
- Consumes: Task 2's tables, `ts_or_null`, `migrate(lock_timeout)`.
- Produces:
  - **0003, in this order:**
    1. The `LOCK TABLE ... IN EXCLUSIVE MODE` of Decision 11.
    2. `CREATE TABLE metatube.publication` and `metatube.publication_revision`, their indexes (Decision 3), and the
       guard, no-truncate and revision-frozen triggers:
        - `metatube.publication_guard()`, `BEFORE UPDATE OR DELETE`. On `OLD.post_id IS NOT NULL` it refuses:
          - a delete;
          - any change of `post_id`, `destination_id`, `platform`, `subject`, `series`, `episode`, `lang`,
            `short_number` or `rendition_id`;
          - a `run_id` change, unless it was `''`;
          - any update of a row whose `OLD.status = 'removed'`;
          - `NEW.status = 'removed'`, unless `current_setting('metatube.remove_post_id', true) = OLD.post_id`.

          On a draft it refuses only `NEW.status <> 'draft'` while `NEW.post_id IS NULL`. Messages are Decision 12's.
        - `publication_no_truncate`, `publication_revise()` (Decision 10), and `publication_revision_frozen()`
          (refuses update, delete and truncate).
       `publication_revise` is created after the moves (step 4).
    3. The moves, into the tables of Decision 3:
       - destinations;
       - publications, `ORDER BY yt_video.id`, so the ids follow the old order;
       - `cutover` revisions;
       - pins;
       - collections;
       - analytics.
    4. `CREATE TRIGGER publication_revise` (Decision 10).
    5. The `DO` count check.
    6. The drops: the `yt_*` tables, `channel`, `yt_video_guard()` and `yt_video_no_truncate()`.
    7. The view `metatube.yt_video` (Decision 2).
    8. `UPDATE metatube.schema_version SET version = 3, compat = 2, applied_at = now()`.

    How the moves compute their values:
    - The split is Decision 4 in SQL: `jsonb_typeof` decides whether `title`, `description` and `tags` move, and
      `platform_meta` = `sidecar - 'video_id'` minus the moved keys.
    - Status is Decision 5, with `ts_or_null(sidecar->>'publish_at') > now()`.
  - **`cutover.py`:**
    - `counts(cur) -> dict[str, int]`. Before the cutover (the tables present): `channel`, `yt_video`,
      `yt_video_with_id`, `yt_pin`, `yt_playlist`, `yt_daily`, `yt_traffic`, `yt_retention`. After: `destination`,
      `publication` (and per status), `publication_revision`, `pin`, `collection`, `publication_daily`,
      `publication_traffic`, `publication_retention`. Missing tables are left out.
    - `preview(cur, now) -> dict`: Decision 11's `before`, `would_become` and `notes`, from plain SELECTs on `yt_*`.
      The statuses come from `youtube.status_of` in Python.
    - `notes(cur) -> list[str]`: each line only when its count is non-zero.
  - **`rows.py`:**
    - `PgStore.preview() -> dict`: `{"would_apply": [...], "cutover": {...} when 0003 is pending}`, read in
      `snapshot()` (REPEATABLE READ, read-only). It takes no `LOCK` and runs no file.
    - `PgStore.migrate` adds `"cutover": {"before", "after", "notes"}` when 0003 ran. `cmd_store_migrate` emits it
      with `version`; `--dry-run` emits `preview()`.
  - **`tests/store_seed.py`:**
    - `seed_v1(url) -> dict`. It applies files [1] and writes, through 0.7.1's own SQL:
      - two channels;
      - on channel A, an episode cut and Shorts 1 and 2 of one run;
      - the same run's cut on channel B;
      - a draft with `video_id: null` in its sidecar;
      - a row with `run_id = ''`;
      - a scheduled row (`publish_at` next year);
      - a row whose `tags` is a string;
      - a row whose `uploaded_at` is a bare date;
      - pins, one with `blank_caption`;
      - an episodes playlist with an id, and a shorts playlist without;
      - daily, traffic and retention rows for two ids, one of them held by no row.

      It returns the expected counts.
    - `fingerprint(url) -> dict`. Over `metatube` it collects:
      - columns: `information_schema.columns`, with name, type, nullability and default;
      - constraints: `pg_constraint`, via `pg_get_constraintdef`;
      - indexes: `pg_indexes.indexdef`;
      - triggers: `pg_trigger`, not internal, via `pg_get_triggerdef`;
      - functions: `pg_get_functiondef`;
      - the view's definition (`pg_get_viewdef`);
      - every table's rows ordered by primary key, leaving out `schema_version.applied_at`.

- [ ] **Step 1: Write the failing tests**

```python
def test_post_id_never_changes_or_goes(store)            # UPDATE post_id -> "metatube: post <id> cannot be changed or removed"; DELETE -> "... cannot be deleted"
def test_draft_is_free_but_stays_a_draft(store)          # a row without post_id: update title, delete: allowed; UPDATE status 'live' -> "metatube: draft <id> has no post id, so its status stays draft"; an INSERT of a draft with status 'live' -> plain_error's publication_draft_iff_no_post sentence
def test_publication_cannot_be_truncated(store)
def test_key_cannot_move(store)                          # destination, subject, series, episode, lang, short_number, rendition_id each refused
def test_unknown_run_may_be_filled_once(store)
def test_removed_only_with_setting_and_then_frozen(store) # status 'removed' refused; with set_config('metatube.remove_post_id', id, true) allowed; any later UPDATE refused
def test_key_unique_among_rows_not_removed(store)        # a second live row of the key -> UniqueViolation; after the first is removed, allowed
def test_post_id_unique_per_platform(store)
def test_rendition_id_must_be_a_sha256(store)
def test_revision_kinds_and_changed(store)               # insert draft: 0 revisions; one UPDATE setting post_id and title: exactly 1 'posted', changed == []; title only: 'edited', changed == ['title']; platform_meta.privacy only: one 'edited', changed == ['platform_meta']; title + platform_meta in one UPDATE: one 'edited', changed == ['title', 'platform_meta']; posted_at only, url only: none
def test_promotion_writes_no_revision(store)             # a scheduled row set to 'live': revision count unchanged
def test_revision_by(store)                              # through PgStore.transaction(): by == rows.BY; then, on that same session, whose metatube.by was defined and now reads '', an autocommit UPDATE of description: by == session_user (the nullif), never ''
def test_revisions_are_append_only(store)                # UPDATE, DELETE, TRUNCATE on publication_revision refused; INSERT allowed
def test_unique_post_id_becomes_plain_message(store)
def test_compat_1_says_migrate(pg_url)                   # apply_files [1], and apply_files [1, 2]: metatube_problem(schema) step == MIGRATE, reason names the cutover
def test_compat_3_says_update(store, pg_url)
def test_two_migrates_at_once_apply_each_file_once(pg_url)  # now: one thread "applied" [1, 2, 3], the other []; schema (3, 2)
# test_store_cutover.py:
def test_stepwise_equals_straight_through(pg_url, pg_url_2)  # A: seed_v1, apply_files [2] (store at (2, 1)), then migrate() applies [3]; B: seed_v1, migrate() applies [2, 3]; fingerprint(A) == fingerprint(B)
def test_old_tables_gone_view_left(pg_url)       # after the cutover: to_regclass of channel, yt_pin, yt_playlist, yt_daily, yt_traffic, yt_retention None; metatube.yt_video is a view (pg_class.relkind 'v'); schema == (3, 2)
def test_yt_video_view_is_read_only(pg_url)      # INSERT INTO metatube.yt_video -> psycopg.Error
def test_walker_1_0_1_query_reads_the_view(pg_url)  # Walker 1.0.1's exact SQL (`SELECT 1 FROM metatube.yt_video WHERE subject = %s ... AND video_id IS NOT NULL LIMIT 1`) finds a live and a scheduled run, not a draft's or a removed one's; with enable_seqscan off, its EXPLAIN names publication_run
def test_promote_due_uses_its_index(pg_url)      # with enable_seqscan off, EXPLAIN of promote_due's UPDATE names publication_scheduled
def test_0_7_1_refuses_after_cutover(pg_url)     # 0.7.1's metatube_problem (copied into the test) refuses the (3, 2) store with "compat 2"
def test_write_in_flight_is_not_lost(pg_url)     # seed_v1; connection B (0.7.1's SQL) opens a transaction, UPDATEs a posted row's sidecar title and upserts a yt_daily row, does not commit; migrate() in a thread blocks (still running after 1 s); B commits; migrate finishes; the new title is publication.title and the daily row is in publication_daily
def test_lock_timeout_says_try_again(pg_url)     # B holds an open write on yt_pin; migrate(lock_timeout="1s") -> StoreError "another MetaTube is writing to the store; try again"; schema still (2, 1) or (1, 1) as before; yt_* rows unchanged
def test_reverse_order_locks_smoke(pg_url)       # smoke test, not a proof of the mapping (that is Task 2's unit test): B takes LOCK yt_retention ... channel in reverse order, one table each, while migrate(lock_timeout="5s") locks in order with deadlock_timeout lowered; whichever side Postgres aborts, the store ends either untouched or fully cut over, with no row lost
def test_every_row_accounted_for(pg_url)         # seed_v1; migrate()["cutover"]: after["destination"] == before["channel"], publication == yt_video, publication_revision == yt_video_with_id, pin == yt_pin, collection == yt_playlist, each analytics table equal
def test_rows_map_column_by_column(pg_url)       # for every seeded yt_video row: same key, platform 'youtube', post_id == video_id, url, rendition_id IS NULL, posted_at == published_at, created_at == first_seen_at, youtube.join(row) equals the old sidecar except a None video_id
def test_status_from_video_id_and_publish_at(pg_url)  # draft / scheduled / live as seeded; none 'removed'
def test_walker_published_query_after_cutover(pg_url) # Walker 2.0's exact SQL from rows.py published(): True for the live and the scheduled run, False for the draft's run and for run_id ''
def test_playlist_without_id_and_privacy(pg_url) # platform_id NULL; platform_meta == {"privacy": ...}; added unchanged
def test_orphan_analytics_kept(pg_url)           # the daily rows of the id no row holds are in publication_daily
def test_cutover_revisions_are_the_baseline(pg_url)  # one 'cutover' revision per post, values == the row's, changed == [], by == 'metatube 0003 cutover'; no 'posted' revision exists
def test_dry_run_takes_no_lock_and_changes_nothing(pg_url)  # seed_v1; connection B holds an open write on yt_video; preview() returns at once (B still open) with would_apply == [2, 3], before == seed's counts, would_become's statuses equal what migrate() later reports, and the notes; afterwards schema == (1, 1) and no metatube.publication exists; pg_locks shows no lock of preview's backend
def test_notes_name_the_awkward_rows(pg_url)     # the string `tags`, the bare-date uploaded_at, the orphan analytics, the playlist without id, run_id '' each reported
def test_count_mismatch_rolls_back(pg_url)       # two cases, both seed_v1 + apply_files [2], both ending with schema still (2, 1), publication absent, yt_* rows unchanged:
                                                 #  (a) a test BEFORE INSERT trigger on metatube.pin RETURNs NULL for the blank_caption pin -> StoreError naming "metatube cutover: pin"
                                                 #  (b) a test AFTER INSERT trigger on metatube.pin inserts one extra yt_video row (pins move after publications, so publication is one short) -> StoreError naming "metatube cutover: publication"
def test_hand_made_publication_refuses(pg_url)   # apply_files [1]; CREATE TABLE metatube.publication (x int); migrate -> StoreError naming SQLSTATE class 42; schema (1, 1)
def test_two_machines_cut_over_once(pg_url)      # seed_v1; two threads migrate: one has "applied" [2, 3], the other []; counts equal seed's, not doubled
def test_second_migrate_is_a_no_op(pg_url)       # after the cutover, migrate() == {"applied": []} with no "cutover"
def test_store_migrate_cli_dry_run(walker_dir_with, pg_url, capsys)  # `store migrate --dry-run` prints would_apply and cutover; exit 0; the schema is unchanged
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_cutover.py tests/test_store_schema.py`: FAIL.
- [ ] **Step 3:** Write 0003 and `cutover.py`. Add `preview()` and `--dry-run`. `migrate` reads `counts` before and
  after the files, and `notes` before.
- [ ] **Step 4:** Same command: PASS; then `tests/test_store_schema.py` again (its fixture now migrates to `(3, 2)`;
  `NEEDS == 3`): PASS.
- [ ] **Step 5:** Commit `store: migration 0003, the cutover, its count check and a lock-free dry run`.

### Task 4: Publications in the store-mode commands

**Files:**
- Create: `.../store/publications.py`
- Modify:
  - `.../store/source.py`, `.../store/mode.py`
  - `.../cli.py`:
    - the replace path of `_set_video_id_store`;
    - the sidecar comparison in `_upload_store` (about line 433) and in `write-sidecar` (about line 288);
    - `update`'s store path, for the `applied` revision.
- Test: `tests/test_store_sidecars.py`, `tests/test_store_publish.py`, `tests/test_store_mode.py`,
  `tests/test_store_playlists.py`. They are ported: their direct SQL on `yt_*` goes through
  `store_seed.seed_publication` or `publications`.

**Interfaces:**
- Consumes: `platforms.youtube` (`split`, `join`, `status_of`, `posted_at_of`, `url_of`, `same_metadata`), and Task
  2's `PgStore.destinations`.
- Produces, in `publications.py` (`cur` is a psycopg cursor, `key` a `YtKey`, `channel` a YouTube account id):
  - `destination_id(cur, channel: str, platform: str = "youtube") -> int`: a StoreError `channel <id> is not
    registered; run channel register --profile <profile>`, the old foreign-key message.
  - `KEY_WHERE`: the destination, the key, `rendition_id IS NULL` and `status <> 'removed'`. Every statement below
    uses it.
  - `get(cur, dest: int, key, *, lock: bool = False) -> tuple[dict, str | None] | None`: the joined sidecar and the
    post id.
  - `write_metadata(cur, dest: int, key, sidecar: dict, post_id: str | None) -> None`: inserts or updates. It sets
    `status`, `url` and `metadata_updated_at`, and sets `posted_at` from `youtube.posted_at_of` when that is NULL.
  - `replace(cur, dest: int, key, old: str, new: str, sidecar: dict) -> None`: Decision 6. It removes first, then
    inserts, with the SQL comment saying why.
  - `ids_of(cur, dest: int, subject, series, episode, lang) -> dict[tuple[str, int | None], str | None]`.
  - `channels_with_row(cur, key) -> list[str]`; `claimed(cur) -> dict[str, tuple]` (removed rows included).
  - `pins(cur, dest, subject, series, lang)`, `save_pin(...)`, `collections(cur, dest, subject, series, lang)` and
    `save_collection(...)`, with the same values `load_manifest_store` and `save_manifest_store` use today.
  - `record_applied(cur, dest: int, key, sent: dict) -> None`: inserts an `applied` revision (Decision 10) with the
    values `update_argv` sent and the row's other values. `changed` is the sent columns, in Decision 10's
    vocabulary. `update --execute` calls it in store mode after ytstudio exits 0, never on a dry run or a failure.
  - `promote_due(store) -> int`: Decision 5. It is one `UPDATE ... WHERE platform = 'youtube' AND status =
    'scheduled' AND metatube.ts_or_null(platform_meta->>'publish_at') <= now()`, called in `mode.open_context`
    after `check`.
  - `source.get_sidecar`, `put_sidecar`, `set_row_video_id`, `video_rows`, `load_manifest_store`,
    `save_manifest_store` and `channels_with_row` keep their signatures and return shapes. Their SQL moves to the
    functions above.

- [ ] **Step 1: Write the failing tests** (beyond the ported ones)

```python
def test_put_sidecar_splits_into_columns(configured_store)   # write-sidecar then SELECT title, tags, platform_meta: as youtube.split; get_sidecar returns the joined dict
def test_draft_file_with_null_video_id_still_mirrors(configured_store)  # a file with `video_id: null`: write-sidecar, then upload's file-vs-row check passes (same_metadata)
def test_replace_deleted_makes_removed_and_new_row(configured_store)    # set-video-id --replace-deleted: old row status 'removed', new row same key/title with the new post_id; get_sidecar returns the new id
def test_replace_in_the_wrong_order_hits_the_key(configured_store)      # inserting the new row before removing the old one -> UniqueViolation on publication_key; nothing changed
def test_removed_row_is_invisible_to_status_and_export(configured_store)  # walker-status lists the new id only; store export `videos` has only the new id
def test_removed_post_keeps_its_analytics(configured_store)  # publication_daily rows of the old id still join its removed row
def test_import_of_a_removed_id_is_a_conflict(configured_store)
def test_posted_at_from_uploaded_at_is_strict(configured_store)  # set-video-id with uploaded_at "2026-12-11T10:00:00+05:30" -> that instant; with "2026-12-11" -> posted_at NULL
def test_scheduled_is_promoted_when_due(configured_store)    # a scheduled row with publish_at in the past becomes 'live' on the next store-mode command, with no revision
def test_promote_due_not_on_store_status(configured_store)   # a due scheduled row stays 'scheduled' after `store status` and `channel list`
def test_unregistered_channel_message_is_unchanged(configured_store)  # write-sidecar --channel UCnot -> "channel UCnot is not registered; run channel register --profile"
def test_upload_sets_post_and_posted_revision(configured_store)  # the existing fake-ytstudio upload test: status 'live', url set, one 'posted' revision, changed == []
def test_update_execute_writes_applied_revision(configured_store) # fake ytstudio exit 0: one 'applied' revision, title/description/tags == the argv sent, changed == ['title', 'description', 'tags']; dry run or exit 1: none
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_sidecars.py tests/test_store_publish.py
  tests/test_store_mode.py tests/test_store_playlists.py`: FAIL.
- [ ] **Step 3:** Write `publications.py` and move `source.py` onto it. Replace each sidecar equality with
  `youtube.same_metadata`: `grep -n "sidecar_json(" src` lists them (`cli.py` upload and write-sidecar, `transfer.py`
  import and check). This task does `cli.py`; Task 5 does `transfer.py`. The replace path calls
  `publications.replace`; the update path calls `record_applied`.
- [ ] **Step 4:** Same command: PASS.
- [ ] **Step 5:** Commit `store: sidecars, ids, pins and playlists on publications`.

### Task 5: Import, export, the check, analytics

**Files:**
- Modify: `.../store/transfer.py`, `.../store/analytics.py`
- Test: `tests/test_store_transfer.py`, `tests/test_analytics.py`, `tests/test_analytics_report.py` (ported)

**Interfaces:**
- Consumes: Task 4's `publications` (`claimed`, `get`, `write_metadata`, `save_pin`, `save_collection`), and Task 1's
  `same_metadata`.
- Produces:
  - `apply_import` inserts through `publications`. `plan_import` and `check` compare with `same_metadata`.
  - `ImportItem.table` values stay `yt_video`, `yt_pin` and `yt_playlist`: they are printed, and the skill doc names
    them, so renaming would change the output.
  - `analytics.video_rows` keeps its dict keys (`channel_id`, `video_id`, `episode`, `lang`, `run_id`,
    `short_number`, `sidecar`, `published_at`) and reads `status IN ('scheduled', 'live')` only.
  - `fetch_one` and `_video_report` read and write `publication_daily/_traffic/_retention` with `platform =
    'youtube'`.
  - `_published` updates `posted_at` by `(platform, post_id)`. Its time goes through `youtube.offset_time`, never a
    `::timestamptz` cast.

- [ ] **Step 1: Write the failing tests** (beyond the ported ones)

```python
def test_export_bytes_unchanged_by_the_cutover(configured_store, tmp_path)  # seed through 0.7.1 SQL (apply_files [1] + seed), export; migrate; export again: identical text
def test_import_into_neutral_tables(configured_store)  # a 0.6.1 metatube.yaml + sidecar files: rows in publication, pin, collection; a second import all 'unchanged'
def test_analytics_keyed_by_post(configured_store)     # fetch with the fake ytstudio: publication_daily rows have platform 'youtube', post_id == video id
def test_removed_post_not_fetched(configured_store)
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_transfer.py tests/test_analytics.py
  tests/test_analytics_report.py`: FAIL.
- [ ] **Step 3:** Move the SQL. `grep -rn "yt_\|metatube\.channel" src` must then list only `0001_metatube.sql`,
  `0003_cutover.sql`, `cutover.py` and the `ImportItem.table` strings.
- [ ] **Step 4:** `uv run pytest -q` and `uv run pytest -q -m docker`: all PASS.
- [ ] **Step 5:** Commit `store: import, export and analytics on the neutral tables`.

### Task 6: `store status`, docs, version

**Files:**
- Modify: `.../cli.py` (`cmd_store_status`), `docs/reference/store-schema.md`, `skills/metatube/SKILL.md`,
  `README.md`, `skills/metatube/helper/pyproject.toml`, `.claude-plugin/plugin.json`
- Test: `tests/test_store_schema.py` (`test_store_status_json`), and `tests/test_examples.py` if it pins the docs

**Interfaces:**
- Produces, in `store status` JSON:
  - `destinations: [{"platform", "account_id", "title"}]`;
  - `metatube` shows `version 3, compat 2`;
  - a store at compat 1 shows `usable: false` and `next_step: "run metatube-helper store migrate"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_store_status_json(configured_store, capsys)   # the existing test; plus payload["destinations"] == [] and payload["metatube"] == {..., "version": 3, "compat": 2}
def test_store_status_on_a_compat_1_store(walker_dir_with, pg_url, capsys)  # apply_files [1], and again [1, 2]: usable False, next_step names store migrate, exit 1
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_schema.py -k status`: FAIL.
- [ ] **Step 3:** Change `cmd_store_status`, then rewrite `store-schema.md`:
  - **The header:** version 3, compat 2 (MetaTube 2.0.0).
  - **"Who writes what":** Walker reads `publication`, as its own contract says; Walker 1.0.x reads the `yt_video`
    view; Studio reads every table.
  - **The version rule:**
    - compat 2 since 2.0.0;
    - 0002 is the empty neutral schema at compat 1, 0003 the cutover; pending files run in one transaction;
    - readers tell the cutover by `to_regclass('metatube.publication')` existing (§13). Only 0003 creates it, so a
      store at `(2, 1)` (which a released MetaTube never leaves, since pending files run in one transaction) reads
      as a store before the cutover;
    - the cutover's locks, the per-lock timeout and "try again".
  - **Identity:** the destination, plus the key, plus `rendition_id`.
  - **The tables:** each table of Decision 3 with its columns, keys, guard and the guard's messages (Decision 12).
  - **The sidecar join rule** of Decision 4.
  - **Status:** Decision 5's time rule and `fullmatch`, promotion and where it runs, `posted_at` = upload time, and a
    video deleted by hand stays `live`.
  - **Revisions:** the four kinds, `changed` and its vocabulary, `by`, and thumbnails not revisioned.
  - **Analytics** by `(platform, post_id)`.
  - **"Sidecar files and Walker's prune", restated on `publication`:** a sidecar file beside a run's video or Short is
    held in the store when:
    - a `publication` row of that run and Short (any destination, `platform = 'youtube'`, `status <> 'removed'`) has
      a `post_id` equal to the file's `video_id`;
    - and the joined sidecar equals `sidecar_json(load_sidecar(file))`, with `video_id` left out of both.

  Then the other files:
  - **SKILL.md:** one paragraph under **Shared store**, saying:

    > After updating to 2.0.0, once per store, before Walker Studio 1.1:
    > 1. Close Walker Studio on both computers and pick a quiet time.
    > 2. Take `pg_dump --schema=metatube` and run `store export` for every source.
    > 3. Run `store migrate --dry-run`: it reads only, locks nothing, and shows what each row will become.
    > 4. Run `store migrate`. It waits for MetaTube writes in flight (up to 30 s for each lock it takes; readers may
    >    queue behind its last step), then blocks other MetaTube writes while it runs. If it cannot get its locks, it
    >    says to try again and changes nothing.
    >
    > A machine still on 0.7.1 then refuses every store command, and its `store status` says the store refused a
    > read: update it to 2.0.0.
  - **README:** the store paragraph (line ~236) names the new tables, and the roadmap gets `- [x] Platform-neutral
    publishing; YouTube as its first adapter (2.0.0)`.
  - **Version:** 2.0.0 in both files.
- [ ] **Step 4:** `uv run pytest -q` and `uv run pytest -q -m docker`: PASS.
- [ ] **Step 5:** Commit `2.0.0: neutral publishing; docs and store status`.

### Task 7 (walker-studio repo): Studio 1.1.0 reads the neutral tables

Branch `feat/metatube-neutral` from `origin/main` (3e5b9ca or later), in a worktree under
`C:/2026/rkumar/walker-studio-wt/`. The version stays 1.1.0 (untagged). Tests: `cd backend && uv run ruff check src
tests && uv run pytest -q`.

**Files:**
- Create: `backend/tests/fixtures/store/metatube_0002.sql` and `metatube_0003.sql`.
  - They are verbatim copies of MetaTube's `0002_neutral_schema.sql` and `0003_cutover.sql`.
  - Each opens with the two-line provenance header `metatube_0001.sql` already has: `-- Copied verbatim from MetaTube
    (github.com/rkumar-bengaluru/Metatube), skills/metatube/helper/src/metatube_helper/store/migrations/<file>,
    commit <sha> (branch <branch>).` then `-- Do not edit: copy it again when the contract moves.`
  - Refresh `metatube_0001.sql`'s copy and header from the same commit.
- Modify:
  - `backend/tests/pg.py`: `FIXTURE_FILES = ("walker_0001.sql", "walker_0002.sql", "metatube_0001.sql",
    "metatube_0002.sql", "metatube_0003.sql")`, plus the helpers below.
  - `backend/src/studio/store/schemas.py`, `backend/src/studio/store/gate.py:36`,
    `backend/src/studio/store/metatube_read.py`, `backend/src/studio/review/channel.py:119`.
- Test: `backend/tests/test_metatube_read.py`, `test_channels.py`, `test_review_channel.py` and
  `test_review_channels.py` (ported to the helpers), plus `test_store_schema.py` and `test_store_gate.py`.

The fixtures are applied in that order after `metatube_0001.sql`, into the session's template database:
- 0002 creates the empty tables no reader uses.
- 0003 creates `publication` and `publication_revision`.
- 0003 then runs on empty `yt_*` tables: it moves zero rows, passes its count check, drops them and creates the view.

That is exactly the cut-over shape Studio reads, at `(3, 2)`.

**Interfaces:**
- Produces:
  - `schemas.METATUBE = Need("metatube", 3, 2, "run metatube-helper store migrate (MetaTube 2.0.0 or later)")`.
  - `gate.METATUBE_MIN = (2, 0, 0)`. A helper older than 2.0.0 is the store page's "tools" state, "update MetaTube to
    2.0.0 or later", never a helper error from Review, Publish or Channels.
  - Test helpers in `pg.py`:
    - `pg.add_destination(conn, account_id, title) -> int`;
    - `pg.add_publication(conn, account_id, *, subject, series, episode, lang, run_id, short=None, post_id=None,
      status=None, title=None, description=None, tags=None, platform_meta=None, posted_at=None) -> int` (when
      `status` is None, it is derived as MetaTube does);
    - `pg.add_daily(conn, post_id, day, views, minutes)`.
  - `metatube_read`'s public functions and dataclasses keep their names and fields:
    - `YtVideo.sidecar` is the joined sidecar, by the contract's rule; `published_at` is `posted_at`.
    - `YtPlaylist.playlist_id` is `platform_id`; `privacy` is `platform_meta->>'privacy'`, or `''`.
    - Every read has `platform = 'youtube'`, and the video reads add `status <> 'removed'`.
    - `views` reads `publication_daily` by post id.
  - `holder` looks up `publication` by `(platform, post_id)`, in any status.

- [ ] **Step 1: Write the failing tests**

```python
def test_metatube_before_cutover_is_the_store_page(pgconn)  # schema_version set to (1, 1), and to (2, 1): problem(conn, METATUBE).next_step names store migrate
def test_metatube_0_7_1_is_too_old()                   # StoreGate with metatube_version -> "0.7.1" against a cut-over store: _tools().state == "tools", reason has "0.7.1", next_step has "2.0.0"
def test_template_is_the_cut_over_shape(pgconn)        # version (3, 2); metatube.yt_video is a view; metatube.channel absent
def test_sidecar_is_joined_from_columns(pgconn)        # add_publication(title="T", tags=["a"], platform_meta={"privacy": "public"}, post_id="v"): videos(...)[0].sidecar == {"title": "T", "tags": ["a"], "privacy": "public", "video_id": "v"}
def test_removed_publication_is_not_listed(pgconn)
def test_holder_finds_a_publication_by_post_id(pgconn)
```

- [ ] **Step 2:** `uv run pytest -q tests/test_metatube_read.py tests/test_store_schema.py tests/test_store_gate.py`:
  FAIL.
- [ ] **Step 3:** Copy the fixtures with their headers and add the helpers. Change `Need`, `METATUBE_MIN` and the
  SQL. Port the four test files' `INSERT INTO metatube.yt_*` to the helpers; `grep -rn "metatube\.\(yt_\|channel\)"
  backend` then lists nothing outside the fixtures.
- [ ] **Step 4:** `uv run ruff check src tests && uv run pytest -q`: PASS.
- [ ] **Step 5:** Commit `store: read MetaTube's neutral tables (metatube version 3, compat 2)`.

## Rollout (for the maintainer)

1. **Tag in order:** MetaTube 2.0.0, Studio 1.1.0 (with Task 7), Walker's `studio` extra pin, Walker 2.0.0.
2. **On the Azure store,** from one machine with MetaTube 2.0.0 installed:
   1. Close Walker Studio on both computers, and pick a quiet time.
   2. Take `pg_dump --schema=metatube` (the `metatube` schema only), and run `metatube-helper store export` for every
      source. With these, a cutover bug can be undone table by table, without rewinding Walker's writes since.
   3. Run `store migrate --dry-run` (no locks) and read `would_become` and the notes.
   4. Run `store migrate`. A "try again" means a MetaTube was writing: wait and run it again.
   5. Check `store status` (`version 3, compat 2`) and one `walker-status`.
3. **The way back:** point-in-time restore of the database (35 days) is the last resort; it also rewinds Walker's and
   Studio's writes.
4. **Walker needs no change:** 2.0.0 already reads `publication`, and 1.0.1 reads the view.

## Self-review

- **Spec coverage:**
  - §8 tables -> Decision 3, Tasks 2-3.
  - Renditions (`rendition_id` NULL) -> Decision 3, and a Task 3 test.
  - Revisions -> Decision 10, Task 3.
  - §9 one-step cutover, the only writer, `schema_version` -> Decision 11, Task 3. 0003 is the one step; 0002
    changes nothing anyone reads.
  - §13 `publication` exists -> Task 3's Walker query test.
  - §3 no table per platform -> a `platform` column everywhere.
  - No fact twice -> Decisions 2, 3 and 4. `uploaded_at` stays the sidecar's text and `posted_at` is the time,
    derived by one strict rule.
  - §10 step 3, the YouTube adapter -> Task 1, Decision 13.
  - Studio -> Task 7.
- **Divergence:** a store migrated at any commit of this branch is moved forward by later files to the same end state
  (`test_stepwise_equals_straight_through`). The version and compat are set by each file itself. A store at `(2, 1)`
  has no `publication`, so Walker and Studio read it as before the cutover.
- **Types:**
  - `YtKey` is used in Tasks 4-5 as today.
  - `publications.get` returns `(dict, str | None)`, as `get_sidecar` did.
  - `migrate(lock_timeout)` and `preview()` return dicts. `cmd_store_migrate` is their only caller besides the tests
    and `configured_store` (which ignores the value).
  - `NEEDS` is 2 in Task 2 and 3 from Task 3 on.
- **Review Focus:** seven lines, each with its tests in Tasks 2, 3 or 4.
- **Determinism:** the timeouts are parameters (`lock_timeout="1s"` in the tests). The 40P01/55P03 mapping is unit
  tested with fakes. The two-connection reverse-order run is a smoke test only. The count mismatch is made by a test
  trigger, not by editing SQL text.

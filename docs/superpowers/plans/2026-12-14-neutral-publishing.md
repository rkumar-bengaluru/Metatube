# MetaTube's neutral publishing layer: Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** MetaTube's `metatube` schema stops assuming YouTube: destinations, publications (with revisions),
collections and per-post analytics replace `channel` and `yt_*`. One migration moves every existing row over in one
transaction (the cutover), MetaTube becomes the only writer of the new tables, and YouTube becomes the first platform
adapter. Walker Studio reads the new tables in its untagged 1.1.0.

**Architecture:** Migration `0002_neutral.sql` creates the neutral tables, copies `channel`/`yt_*` into them, checks
the counts, drops the old tables and moves `metatube.schema_version` to `(2, 2)`; `PgStore.migrate` runs every
pending file in one transaction under the existing advisory lock and can do so as a dry run (rolled back, with
counts). All SQL on publications goes through one new module, `store/publications.py`, so the key, the destination
join and `status <> 'removed'` are written once. The YouTube adapter (`platforms/youtube.py`) owns what is YouTube's:
how a sidecar splits into neutral columns and `platform_meta` and joins back, the status rule, the post URL, account
identity and "is the post gone". The CLI, `metatube.yaml`, sidecar files and every command's arguments stay as they
are.

**Tech Stack:** Python >= 3.12, psycopg 3, Postgres 16 (15 or later: `NULLS NOT DISTINCT`), pytest, uv; Walker's
`walker-store` compose stack (Postgres on 127.0.0.1:55432, Azurite on 51000) for the `docker` tests.

**Spec:** Walker's `docs/design/specs/2026-12-13-one-record-design.md` (in `C:/2026/rkumar/Walker`): section 2
(publishing is one layer), 3 (goal 4; anti-goals "two tables in the store holding the same fact as truth" and "a
second set of tables for each new platform"), 8 (the publishing layer, renditions), 9 (MetaTube cuts over in one
step), 10 step 3, 13 ("MetaTube's cutover is read as `metatube.publication` exists"). Contracts: this repo's
`docs/reference/store-schema.md` (rewritten in Task 6) and Walker's `docs/reference/store-schema.md` lines 17-40
(what Walker reads from `metatube.publication`; already written for this plan).

## For the maintainer to confirm

1. MetaTube 2.0.0 with `metatube` compat 2. Studio 1.1.0 then needs compat 2 and MetaTube >= 2.0.0 for Review,
   Publish and Channels (Decisions 1, 2; Task 7).
2. The read-only `metatube.yt_video` view stays for Walker 1.0.x until the next compat move (Decision 2).
3. Analytics are keyed by `(platform, post_id)`, with no foreign key (Decision 9).
4. A replaced video becomes a `removed` row plus a new row (Decision 6).
5. `update --execute` writes an `applied` revision with the values it sent (Decision 10).
6. `posted_at` is the upload time, not the go-live time of a scheduled video (Decision 5).
7. Thumbnails are not revisioned for now (Decision 10).

## Global Constraints

- Branch `feat/neutral-publishing` from `origin/main` in its own worktree under `C:/2026/rkumar/Metatube-wt/`; never
  switch branches in `C:/2026/rkumar/Metatube`. Commit messages end with
  `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. Do not push without the maintainer.
- Tests in `skills/metatube/helper/`: `uv run pytest -q` (docker tests skip when Postgres on 55432 is down) and
  `uv run pytest -q -m docker` (start the stack with `walker store init-local`). Lint: `uvx ruff check src tests` if
  the repo's CI runs it, else none.
- Tasks 2-5 are one batch: from Task 2 on, store-mode docker tests of modules not yet moved fail. Each task runs the
  test files it names; the whole suite is green from Task 5 on and stays green. No commit destroys data: 0002 drops
  nothing until Task 3, which adds the drops together with the moves.
- Walker reads `metatube.publication(subject, series, episode, lang, run_id, rendition_id, status)`; a run is
  published when a row of its natural key has `status IN ('scheduled', 'live')`; `rendition_id` is NULL for today's
  uploads and for every migrated `yt_video` row. Keep those names and meanings exactly (Walker
  `src/walker/store/rows.py` `published()`).
- `''`, never NULL, in `subject`, `series`, `episode`, `lang`, `run_id`; `run_id = ''` is "run unknown" and may be
  filled once.
- A publication that holds a post id is never deleted, its `post_id` never changes, its key never changes, and
  nothing truncates `publication` or `publication_revision` (the `yt_video` guard, carried over and tightened).
- MetaTube is the only writer of `metatube`. Studio and Walker read it; no foreign key crosses schemas.
- Without `store:` nothing here runs, and psycopg/azure are never imported (the existing subprocess test keeps
  passing).
- A Postgres message is never echoed (it can carry the URL); refusals name a SQLSTATE class or a plain sentence.
- Times UTC; orderings by time break ties on `id`.
- The version moves to 2.0.0 in Task 6 (`skills/metatube/helper/pyproject.toml`, `.claude-plugin/plugin.json`).

## Decisions

1. **Version 2.0.0.** This repo's `store-schema.md` says "Within MetaTube 0.x and 1.x `compat` stays 1"; the cutover
   drops and renames tables, so compat moves to 2 and, by that sentence, the major moves past 1. It also lines up with
   Walker 2.0.0, the same milestone. (1.0.0 would need that sentence rewritten after the fact; 0.8.0 breaks it.)

2. **Studio: option (a), plus one narrow view for Walker 1.0.x only.** The cutover drops every `yt_*` table and
   `channel` and sets compat 2. Studio 1.1.0 (untagged) reads only the neutral tables and declares
   `Need("metatube", 2, 2, ...)`: a store still at compat 1 is Studio's store page, "run metatube-helper store
   migrate". *Why not (b), `yt_*` views for compat-1 readers:* a compat-1 promise needs compat to stay 1, and then a
   MetaTube 0.7.1 still passes its own check and writes. Postgres views over one table are updatable, so 0.7.1 would
   write through them into the new tables, past the new rules. Compat 2 is the only thing that stops 0.7.1 before it
   writes (its `metatube_problem` refuses another compat; its `migrate` refuses too). Studio must change anyway,
   because the sidecar, the analytics key and the playlist privacy change shape. *Why not "Studio reads whichever
   exists" as Walker does:* Studio reads eight queries' worth of MetaTube's tables, not one; two code paths with their
   tests to save one `store migrate` on a store whose owner runs both tools is a bad trade.
   *The one view:* MetaTube's published contract promised Walker that `yt_video(subject, series, episode, lang,
   run_id, video_id)` "keeps its name and columns in every migration", and Walker 1.0.1 (tagged, on the laptop)
   reads it with `to_regclass` for `store.footage: published`. Dropping it would make 1.0.1 think nothing is
   published, so it would stop storing footage of published runs. 0002 therefore creates
   `metatube.yt_video` as a **read-only view**: `SELECT DISTINCT subject, series, episode, lang, run_id, post_id AS
   video_id FROM metatube.publication WHERE platform = 'youtube' AND status IN ('scheduled', 'live')`. `DISTINCT`
   makes it not updatable. It is a reading of `publication`, not a second truth (anti-goal 3 is about two tables
   holding one fact). Walker 2.0 never reads it (it finds `publication` first). It is dropped at the next compat move.

3. **The schema** (all in `0002_neutral.sql`; this DDL is the contract Task 6 documents):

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
     CHECK ((post_id IS NULL) = (status = 'draft')),
     UNIQUE (platform, post_id));
   CREATE UNIQUE INDEX publication_key ON metatube.publication
     (destination_id, subject, series, episode, lang, run_id, short_number, rendition_id) NULLS NOT DISTINCT
     WHERE status <> 'removed';
   CREATE INDEX publication_run ON metatube.publication (subject, series, episode, lang, run_id);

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

   Column map: `channel(channel_id, title, added_at)` -> `destination('youtube', account_id, title, added_at)`.
   `yt_video`: `channel_id` -> `destination_id` (+ `platform` 'youtube'); `video_id` -> `post_id`, `url` =
   `https://www.youtube.com/watch?v=<id>`; the key columns as they are; `rendition_id` NULL; `sidecar` -> `title`,
   `description`, `tags`, `platform_meta` (Decision 4); `sidecar_updated_at` -> `metadata_updated_at`;
   `published_at` -> `posted_at`; `first_seen_at` -> `created_at`; `status` from Decision 5. `yt_pin` -> `pin` (via
   the destination). `yt_playlist`: `playlist_id` -> `platform_id`, `privacy` -> `platform_meta.privacy`, the rest
   as they are. `yt_daily/_traffic/_retention` -> `publication_daily/_traffic/_retention` with `platform` 'youtube'
   and `video_id` -> `post_id`.
   *Why `platform` on `publication`:* post ids are unique only per platform; the composite foreign key keeps it equal
   to the destination's, so it is one fact, enforced, not two.

4. **The sidecar splits; it never sits whole in the row.** `title` and `description` go to their columns when they
   are strings, `tags` when it is a list of strings; any of them of another type stays in `platform_meta` under its
   own key (so a malformed imported sidecar still round-trips). NULL in a column means "the sidecar had no such key".
   `video_id` is dropped (`post_id` is the truth). Every other key stays in `platform_meta` verbatim, as
   `sidecar_json` wrote it: `privacy`, `publish_at`, `category_id`, `default_language`, `default_audio_language`,
   `made_for_kids`, `uploaded_at`. `uploaded_at` stays verbatim (ytstudio's text, its UTC offset as written), so the
   file beside a video still equals its row; `posted_at` is the queryable time, set from it (or from YouTube).
   Joining back: `platform_meta` plus each non-NULL column, plus `video_id: post_id` when there is a post. Sidecar
   comparisons ignore `video_id` (the id is compared on its own, as every caller already does), because a draft file
   may say `video_id: null` and the row cannot.

5. **Status.** `draft`: no post id. `scheduled`: a post id and `platform_meta.publish_at` later than now. `live`: a
   post id otherwise. `removed`: the post was replaced after YouTube said it is gone (Decision 6). The cutover maps
   `video_id` NULL -> draft, else scheduled/live by that rule.
   *One parser for both sides.* A `publish_at` counts only when it matches
   `^\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$` (an explicit offset); anything else
   (naive, a bare date, `tomorrow`, `now`, `infinity`, `soon`) counts as none. Python's `status_of` checks the regex
   and then calls `datetime.fromisoformat`. SQL's `metatube.ts_or_null` checks the same regex and then casts, so
   Postgres's own readings (naive in the session's TimeZone, `tomorrow`) never reach a status.
   *Promotion.* A scheduled row whose time has passed is moved to `live` by `publications.promote_due(store)` at the
   start of every store-mode command (`mode.open_context`). That includes `walker-status`, which Studio polls, so it
   writes often (one indexed UPDATE, usually 0 rows). The `_metatube_store()` commands (`store status`, `channel
   list|register`) and `store migrate` do not promote. Walker treats both statuses as published, so a late promotion
   changes nothing for it.
   *Not detected:* a video deleted by hand in YouTube Studio stays `live` until someone runs `set-video-id
   --replace-deleted` (as today, where its `yt_video` row kept its id). The contract says so.
   *`posted_at`* is the upload time (the sidecar's `uploaded_at`, else YouTube's `published_at` from `videos show`),
   not the go-live time of a scheduled video. The contract says so.

6. **Replacing a deleted video makes a new publication.** `set-video-id --replace-deleted` (after the channel check
   and YouTube's answer that the old video is gone) runs one transaction: `set_config('metatube.remove_post_id',
   <old>, true)`, the old row to `removed`, a new row with the same key and metadata and the new `post_id`. So
   `post_id` never changes at all, a removed row keeps its revisions and its analytics, and the unique key holds only
   among rows not removed (the partial index). A removed row is frozen: the guard refuses any update to it. Every
   MetaTube read of "the row of a key", the video ids of a source and the export filter `status <> 'removed'`;
   `_claimed` (ids held, for import) includes removed rows, since their ids stay unique.

7. **Pins stay their own table, per destination** (`metatube.pin`). A pin says which run MetaTube publishes for an
   episode and language on one account; it is about choosing, not about a post, so it is not a publication.
   `blank_caption` stays a column (captions are not YouTube's alone).

8. **Collections keep `added` as a JSON list of post ids**, in order. Its ids include posts no publication holds (a
   video added by hand, a replaced one) and the playlist code compares lists; a join table would lose both for no
   reader. A playlist planned but not created has `platform_id` NULL (several may; the unique key ignores NULLs).
   `privacy` moves to `platform_meta` (a YouTube playlist's setting).

9. **Analytics are keyed by `(platform, post_id)`, with no foreign key.** The numbers are the platform's, about one
   post, fetched by its id. Keyed by publication id they would need every old `yt_daily` row to find its row, but rows
   of replaced videos match no `yt_video` row today; keyed by post id, every row migrates as it is and a removed
   post's numbers stay with it. A reader joins `publication` on `(platform, post_id)`.

10. **Revisions: a trigger for the record, plus one row when YouTube gets the change.**
    `AFTER INSERT OR UPDATE ON publication`:
    - A row that gets a post id writes one `posted` revision. That covers an insert with a post id, and an update
      from NULL to an id even when the same statement also changes metadata (no `edited` beside it).
    - A row that already had a post id and whose `title`, `description`, `tags` or `platform_meta` changed writes
      `edited`.
    - Each revision holds the values after the change.
    - `changed`: for `edited`, the names of the columns that changed. For `posted` and `cutover`, `'{}'` (a
      baseline, compared with nothing). For `applied`, the fields `update` sent (`title`, and `description` and
      `tags` when sent).

    `applied` is not written by the trigger. When `update --execute` in store mode gets exit 0 from ytstudio,
    `publications.record_applied(cur, dest, key, sent)` inserts it with the values sent and the row's `post_id`. It
    dates when YouTube got the change, which is what spec §8 wants revisions for: reading analytics against them.
    `edited` dates MetaTube's decision.

    `by` = `coalesce(nullif(current_setting('metatube.by', true), ''), session_user)`. After a
    `set_config(..., true)` expires, the setting reads `''` for the rest of the session, not NULL.
    `PgStore.transaction()` sets `metatube.by` to `metatube-helper <version> on <hostname>` in every write
    transaction.

    The cutover writes one `cutover` revision per migrated row that has a post id (`at` = `sidecar_updated_at`, `by` =
    `metatube 0002 cutover`) as the baseline, before the trigger exists. Revisions are append-only (a trigger refuses
    update, delete and truncate; inserts are allowed). Thumbnails are not revisioned for now: MetaTube keeps no
    record of a thumbnail (it uploads the file beside the video). Deferred until one is stored.

11. **The cutover.** `PgStore.migrate` takes `pg_advisory_lock(hashtext('metatube.migrate'))`, reads the version and
    runs **every pending file in one transaction**, then sets `version` to the last file's number. A fresh store
    therefore goes from nothing to `(2, 2)` in one transaction, and no compat-1 state is ever visible. A store at
    `(1, 1)` runs 0002 alone. A store at `(2, 2)` runs nothing (a second machine waiting on the lock finds it done).
    A compat newer than 2 is refused ("update MetaTube"). Compat 1 below 2 is allowed only while 0002 is pending.
    *No write lost to a concurrent 0.7.1.* Under READ COMMITTED each `INSERT ... SELECT`, the count check and the
    drops take a fresh snapshot. A 0.7.1 on another machine passed its compat check before the migrate began; if it
    committed between the copy and the `DROP`, its write would be lost, and the counts would still match. So 0002
    begins with `SET LOCAL lock_timeout = '30s'` and
    `LOCK TABLE metatube.channel, metatube.yt_video, metatube.yt_pin, metatube.yt_playlist, metatube.yt_daily,
    metatube.yt_traffic, metatube.yt_retention IN EXCLUSIVE MODE`. The lock waits for writes in flight to commit and
    then blocks new ones until the transaction ends, so every later statement sees them. Reads still pass, and the
    `DROP`s at the end take ACCESS EXCLUSIVE anyway.
    *Why not REPEATABLE READ:* it gives one snapshot but does not stop a write committed after it, which the drop
    would then destroy. SERIALIZABLE does not cover DDL.
    `lock_timeout` bounds each lock request, not the whole migration: the seven table locks and the `DROP`s' ACCESS
    EXCLUSIVE can each wait up to 30 s, and while a `DROP` waits, new readers of that table queue behind it. A lock
    not granted in time fails with `lock_not_available` (55P03). `LOCK TABLE` with a list takes its locks one table
    at a time, so a 0.7.1 transaction that holds `channel` or `yt_video` and then waits on `yt_daily` can deadlock
    with the migrate; Postgres then aborts one side with `deadlock_detected` (40P01) after `deadlock_timeout`.
    `migrate` maps both 55P03 and 40P01 to "another MetaTube is writing to the store; try again"; the store is left
    as it was. The dry run takes the same locks (and ACCESS EXCLUSIVE on
    `yt_*` from the drops) until its rollback, under the same timeout. Say so in its output (`"locked": "yt_* for
    the dry run's length"`).
    0002 is idempotent by the version check, not by `IF NOT EXISTS`. A store where `metatube.publication` exists at
    version 1 (made by hand, or by a broken run) fails on `CREATE TABLE`, rolls back, and is reported with its
    SQLSTATE class. Inside 0002, before the drops, a `DO` block compares counts: destinations = channels,
    publications = `yt_video` rows, `cutover` revisions = rows with a video id, pins, collections, and each analytics
    table. A difference raises `metatube cutover: <table> has <n> rows, expected <m>`, and nothing is kept.
    `store migrate --dry-run` does the same under the lock and rolls back. It reports `would_apply` and, when 0002 is
    pending, `cutover: {"before": {...}, "after": {...}, "notes": [...]}`. The notes count: sidecars whose `video_id`
    differs from the row's (the row's wins), unparseable `publish_at`, sidecar fields of the wrong type kept in
    `platform_meta`, analytics rows whose video id no row holds, playlists with no id, and rows with `run_id = ''`.
    A real migrate prints the same `cutover` block. 0002 ends with `UPDATE metatube.schema_version SET version = 2,
    compat = 2, applied_at = now()`: this records the cutover, and since §13 readers tell it by
    `to_regclass('metatube.publication')`.

12. **The adapter boundary.** `platforms/youtube.py` takes what the store layer itself asks of YouTube: the sidecar
    split and join, the status rule, the post URL, the account (`channel.live_channel`), and "is this post gone"
    (`ytstudio.video_exists`). `platforms.get(name)` finds an adapter by platform name. The publishing verbs
    (upload, update, playlists, captions, analytics queries) stay in `ytstudio.py` and the YouTube-only commands that
    call them: their shape for a second platform is unknown until its tool is (spec §2), and an interface guessed
    from one implementation would be rewritten for LinkedIn.

13. **What the user sees: only `store migrate` and `store status`.** Commands, arguments, `metatube.yaml` (still
    keyed by channel), sidecar files and messages stay. The CLI and code keep calling a YouTube destination a channel
    (`--channel`, `YtKey`, `channel list/register`): renaming would be churn with no reader. `store status` adds
    `destinations: [{platform, account_id, title}]` beside `channels`; `store migrate` adds `cutover` and
    `--dry-run`.

## Review Focus

1. **A store half-made or hand-touched before the cutover** (a `metatube.publication` already there at version 1, or
   a count that does not match): the cutover refuses and the store stays exactly at `(1, 1)` with every `yt_*` row.
   Test in Task 3.
2. **Two machines migrating a seeded 0001 store at once:** one cutover, one `applied == []`, counts doubled nowhere.
   Test in Task 3.
3. **A 0.7.1 helper, Studio 1.0.x, or Walker 1.0.1 after the cutover:** 0.7.1 and Studio refuse at compat 2 before any
   write. A write into the `yt_video` view fails. Walker 1.0.1's exact `published()` query reads the view and finds
   scheduled and live runs. Tests in Task 2.
4. **The awkward rows:** `run_id = ''` (filled once later), Shorts (`short_number`) beside their episode's cut, one run
   on two channels, a playlist with no id, a draft sidecar with `video_id: null`, `tags` not a list. Each maps to its
   own row and round-trips to an equal sidecar. Seeded in Task 3; the round-trip pinned in Task 1.
5. **A replaced (deleted) video:** a removed row and a new row; the old id's analytics remain readable by post id;
   `walker-status`, export and import see only the new id; an import naming the old id is a conflict. Test in Task 4.
6. **A 0.7.1 writing while the cutover runs** (`write-sidecar` on a posted row, an analytics upsert, in a transaction
   open on another connection): the migrate waits for it, and the write is in `publication` (or
   `publication_daily`) afterwards. Nothing is lost silently. Test in Task 3.
7. **`publish_at` values Python and Postgres read differently** (naive, `Z`, `+05:30`, `tomorrow`, `soon`,
   date-only): `status_of` and `ts_or_null` agree on every one. Test in Task 2.

---

## File Structure

- `skills/metatube/helper/src/metatube_helper/platforms/__init__.py` (new): `Platform` protocol, `Metadata`, `get`.
- `.../platforms/youtube.py` (new): the YouTube adapter.
- `.../store/migrations/0002_neutral.sql` (new): neutral DDL, the cutover's moves, count check, drops, view,
  triggers, version.
- `.../store/rows.py`: COMPAT 2, `metatube_problem`, `migrate(dry_run=False)` (one transaction, lift, counts),
  destinations, `metatube.by`, `plain_error` for composite keys.
- `.../store/cutover.py` (new): `counts(cur)`, `notes(cur)`: read-only SQL for the dry run and the report.
- `.../store/publications.py` (new): every statement on `publication`, `pin`, `collection`; `promote_due`.
- `.../store/source.py`, `transfer.py`, `analytics.py`, `mode.py`, `channel.py`, `cli.py`: moved onto the above.
- Tests: `tests/store_seed.py` (`apply_0001`, `seed_v1`, `seed_publication`), `tests/test_platform_youtube.py`
  (new), `tests/test_store_cutover.py` (new), the existing `test_store_*.py` and `test_analytics*.py` ported.
- Docs: `docs/reference/store-schema.md`, `skills/metatube/SKILL.md`, `README.md`.
- walker-studio (Task 7): `backend/src/studio/store/{schemas,metatube_read}.py`, `backend/src/studio/review/channel.py`,
  `backend/tests/{pg.py,fixtures/store/metatube_0002.sql}` and four test files.

---

### Task 1: The YouTube adapter (pure)

**Files:**
- Create: `skills/metatube/helper/src/metatube_helper/platforms/__init__.py`, `.../platforms/youtube.py`
- Test: `skills/metatube/helper/tests/test_platform_youtube.py`

**Interfaces:**
- Produces:
  - `platforms.Metadata` (frozen dataclass): `title: str | None`, `description: str | None`,
    `tags: list[str] | None`, `platform_meta: dict`.
  - `platforms.Platform` (Protocol): `NAME: str`; `split(sidecar: dict) -> Metadata`;
    `join(meta: Metadata, post_id: str | None) -> dict`; `status_of(post_id: str | None, platform_meta: dict,
    now: datetime) -> str`; `url_of(post_id: str) -> str`; `account(profile: str) -> tuple[str, str]` (id, title);
    `post_gone(post_id: str, profile: str) -> bool | None` (None: could not tell).
  - `platforms.get(name: str) -> Platform` (ValueError `no adapter for platform <name>`).
  - `youtube.NAME = "youtube"`, `youtube.same_metadata(a: dict, b: dict) -> bool` (`split(a) == split(b)`),
    `youtube.MOVED = ("title", "description", "tags")`.
  - `youtube.account` wraps `channel.live_channel`; `youtube.post_gone` returns `not exists` from
    `ytstudio.video_exists`, None when that is None. Both import lazily.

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
    assert youtube.status_of("v", {"publish_at": "soon"}, now) == "live" and youtube.status_of("v", {}, now) == "live"
def test_url_of(): assert youtube.url_of("abc") == "https://www.youtube.com/watch?v=abc"
def test_get_unknown_platform(): pytest.raises(ValueError, platforms.get, "myspace")
def test_post_gone_maps_video_exists(monkeypatch)   # video_exists False -> True, True -> False, None -> None
```

- [ ] **Step 2:** `uv run pytest -q tests/test_platform_youtube.py`: FAIL (no module).
Also `youtube.PUBLISH_AT_RE` (the regex of Decision 5, a module constant Task 2's SQL copies) and
`youtube.PUBLISH_AT_CASES` (the shared list for Task 2's agreement test:
`["2027-01-01T00:00:00", "2027-01-01T00:00:00Z", "2027-01-01T00:00:00+05:30", "2027-01-01 00:00+0530",
"tomorrow", "now", "infinity", "soon", "2027-01-01", ""]`), with
`def test_status_reads_only_explicit_offsets(): assert [youtube.status_of("v", {"publish_at": c}, now) for c in
PUBLISH_AT_CASES] == ["live", "scheduled", "scheduled", "scheduled", "live", "live", "live", "live", "live", "live"]`.

- [ ] **Step 3:** Write the two modules. `status_of` checks `PUBLISH_AT_RE.fullmatch` (never `match`/`search`: `$` also matches before a trailing
  newline), then parses with
  `datetime.fromisoformat` (a `Z` read as `+00:00`); anything else counts as absent.
- [ ] **Step 4:** Same command: PASS; `uv run pytest -q` stays green.
- [ ] **Step 5:** Commit `platforms: the YouTube adapter (sidecar split and join, status, url)`.

### Task 2: Migration 0002's schema, the version rule, destinations

**Files:**
- Create: `skills/metatube/helper/src/metatube_helper/store/migrations/0002_neutral.sql` (DDL of Decision 3, the
  helper function, triggers, version). It does not lock, move, drop or create the view yet: Task 3 adds all of
  those in one commit, so no commit on the branch can drop a `yt_*` row.
- Modify: `.../store/rows.py`, `.../channel.py` (`ensure_registered` via `store.destinations`)
- Test: `skills/metatube/helper/tests/test_store_schema.py` (ported), `tests/store_seed.py`

**Interfaces:**
- Consumes: `platforms.youtube.NAME`.
- Produces:
  - SQL: `metatube.ts_or_null(text) RETURNS timestamptz` (NULL unless the text matches Decision 5's regex, then the
    cast, with an exception handler for an impossible date; `IMMUTABLE` not claimed); `metatube.publication_guard()` (`BEFORE UPDATE OR DELETE`):
    on `OLD.post_id IS NOT NULL` refuses delete, any change of `post_id`, `destination_id`, `platform`, `subject`,
    `series`, `episode`, `lang`, `short_number`, `rendition_id`, a `run_id` change unless it was `''`, any update of a
    row whose `OLD.status = 'removed'`, and `NEW.status = 'removed'` unless
    `current_setting('metatube.remove_post_id', true) = OLD.post_id`; messages start `metatube: ` and name only the
    post id. `publication_no_truncate`; `publication_revise()` (Decision 10); `publication_revision_frozen()`
    (refuses update, delete, truncate).
  - `rows.COMPAT = 2`; `metatube_problem(found)`: None at `(>= NEEDS, 2)`; compat 1 ->
    `("the metatube schema is from before MetaTube 2.0's cutover (compat 1)", MIGRATE)`; compat > 2 -> "update
    MetaTube".
  - `PgStore.register_destination(platform: str, account_id: str, title: str) -> int`,
    `PgStore.destinations() -> list[tuple[str, str, str]]` (platform, account_id, title),
    `PgStore.register_channel(channel_id, title)` and `channels() -> dict[str, str]` kept as YouTube wrappers.
  - `PgStore.transaction()` runs `SELECT set_config('metatube.by', %s, true)` with `rows.BY` =
    `f"metatube-helper {importlib.metadata.version('metatube-helper')} on {socket.gethostname()}"`.
  - `plain_error`: `_KEY_DETAIL` also reads composite keys (`Key (platform, post_id)=(youtube, X)`); a unique
    violation on `post_id` -> `video X is already recorded for another video`; on `platform_id` -> `playlist X is
    already recorded for another series`.
  - `tests/store_seed.py`: `apply_0001(url)` (executes `0001_metatube.sql` alone, as a 0.7.1 store),
    `seed_publication(url, channel, *, subject, series="", episode="", lang="en", run_id, short=None, post_id=None,
    sidecar=None) -> int`.

- [ ] **Step 1: Write the failing tests** (the `yt_video` guard tests are ported to `publication`, not dropped)

```python
def test_needs_counts_the_migration_files(): assert NEEDS == 2
def test_fresh_store_migrates_to_2_2_in_one_go(pg_url)   # migrate()["applied"] == [1, 2]; schema == (2, 2); publication, destination, pin, collection, publication_* exist (the drops are Task 3's)
def test_post_id_never_changes_or_goes(store)            # UPDATE post_id -> RaiseException "metatube: "; DELETE -> refused; status 'draft' with post -> CheckViolation
def test_draft_is_free(store)                            # a row without post_id: update anything, delete
def test_publication_cannot_be_truncated(store)
def test_key_cannot_move(store)                          # destination, subject, series, episode, lang, short_number, rendition_id each refused
def test_unknown_run_may_be_filled_once(store)
def test_removed_only_with_setting_and_then_frozen(store) # status 'removed' refused; with set_config('metatube.remove_post_id', id, true) allowed; any later UPDATE refused
def test_key_unique_among_rows_not_removed(store)        # a second live row of the key -> UniqueViolation; after the first is removed, allowed
def test_post_id_unique_per_platform(store)
def test_rendition_id_must_be_a_sha256(store)
def test_revision_on_posting_and_on_each_edit(store)     # insert draft: 0 revisions; one UPDATE setting post_id and title: exactly 1 'posted', changed == []; change title: 'edited' with changed == ['title']; change posted_at only: none; by == rows.BY; then, on the same (used) session, an autocommit UPDATE of description outside transaction(): its 'edited' revision has by == session_user, not ''
def test_revisions_are_append_only(store)                # UPDATE, DELETE, TRUNCATE on publication_revision refused; INSERT allowed
def test_status_python_and_sql_agree(store)              # for c in youtube.PUBLISH_AT_CASES: (SELECT metatube.ts_or_null(c) > now()) is True exactly where status_of("v", {"publish_at": c}, now()) == "scheduled"; run with SET TimeZone = 'Asia/Kolkata' too
def test_0_7_1_rule_refuses_after_cutover(store, pg_url) # schema("metatube") == (2, 2); 0.7.1's metatube_problem (COMPAT 1, copied into the test as it was) returns a "compat 2" refusal
def test_compat_1_says_migrate(pg_url)                   # apply_0001; metatube_problem(schema) step == MIGRATE
def test_compat_3_says_update(store, pg_url)
def test_two_migrates_at_once_apply_each_file_once(pg_url)  # existing test, now [1, 2] and []
def test_unique_post_id_becomes_plain_message(store)
def test_register_destination_upserts_title(store)
def test_channels_are_youtube_destinations(store)        # register_destination('linkedin', ...) not in channels()
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_schema.py`: FAIL.
- [ ] **Step 3:** Write 0002's DDL, functions and triggers, ending with the version update; change `rows.py`
  (`migrate` per Decision 11, without `dry_run` yet) and `channel.ensure_registered`.
- [ ] **Step 4:** Same command: PASS.
- [ ] **Step 5:** Commit `store: migration 0002, neutral tables, compat 2`.

### Task 3: The cutover: moving every row, its check, the dry run

**Files:**
- Modify: `.../store/migrations/0002_neutral.sql` (the lock, the moves, the count check, the drops and the view, in
  one commit), `.../store/rows.py`
  (`migrate(dry_run)`), `.../cli.py` (`cmd_store_migrate`, `--dry-run`)
- Create: `.../store/cutover.py`
- Test: `skills/metatube/helper/tests/test_store_cutover.py`, `tests/store_seed.py` (`seed_v1`)

**Interfaces:**
- Consumes: Task 2's tables and `ts_or_null`.
- Produces:
  - 0002 first runs `SET LOCAL lock_timeout = '30s'` and the `LOCK TABLE ... IN EXCLUSIVE MODE` of Decision 11
    (before any DDL). It then moves, in this order, into the tables of Decision 3: destinations; publications `ORDER BY yt_video.id` (ids
    follow the old order); `cutover` revisions; pins; collections; analytics; the count check; drops of `yt_*`,
    `channel`, `yt_video_guard()`, `yt_video_no_truncate()`; then the view `metatube.yt_video` (Decision 2) and the
    triggers. `migrate` maps SQLSTATE 55P03 and 40P01 to `StoreError("another MetaTube is writing to the store; try
    again")`. The split is
    Decision 4 in SQL: `jsonb_typeof` decides whether `title`, `description`, `tags` move; `platform_meta` =
    `sidecar - 'video_id'` minus the moved keys. Status is Decision 5 with `ts_or_null(sidecar->>'publish_at') >
    now()`.
  - `cutover.counts(cur) -> dict[str, int]`: before (tables present): `channel`, `yt_video`, `yt_video_with_id`, `yt_pin`,
    `yt_playlist`, `yt_daily`, `yt_traffic`, `yt_retention`; after: `destination`, `publication`
    (and per status), `publication_revision`, `pin`, `collection`, `publication_daily`, `publication_traffic`,
    `publication_retention`. Missing tables are left out.
  - `cutover.notes(cur) -> list[str]` (Decision 11's six counts, each line only when non-zero), read from the `yt_*`
    tables.
  - `PgStore.migrate(dry_run: bool = False) -> dict`: `{"applied": [...]}` or `{"would_apply": [...]}`, plus
    `"cutover": {"before", "after", "notes"}` when 0002 is among them. `cmd_store_migrate` emits it with `version`.
- `seed_v1(url) -> dict`: applies 0001 and writes, through 0.7.1's own SQL: two channels; on channel A an episode
  cut and Shorts 1 and 2 of one run; the same run's cut on channel B; a draft with `video_id: null` in its sidecar; a
  row with `run_id = ''`; a scheduled row (`publish_at` next year); a row whose `tags` is a string; pins (one with
  `blank_caption`); an episodes playlist with id and a shorts playlist without; daily, traffic and retention for two
  ids, one of them held by no row. Returns the expected counts.

- [ ] **Step 1: Write the failing tests**

```python
def test_old_tables_gone_view_left(pg_url)       # after the cutover: to_regclass of channel, yt_pin, yt_playlist, yt_daily, yt_traffic, yt_retention None; metatube.yt_video is a view (pg_class.relkind 'v')
def test_yt_video_view_is_read_only(pg_url)       # INSERT INTO metatube.yt_video -> psycopg.Error
def test_walker_1_0_1_query_reads_the_view(pg_url)  # Walker 1.0.1's exact SQL (`SELECT 1 FROM metatube.yt_video WHERE subject = %s ... AND video_id IS NOT NULL LIMIT 1`) finds a live and a scheduled run, not a draft's or a removed one's
def test_write_in_flight_is_not_lost(pg_url)      # seed_v1; connection B (0.7.1's SQL) opens a transaction, UPDATEs a posted row's sidecar title and upserts a yt_daily row, does not commit; migrate() in a thread blocks (still running after 1 s); B commits; migrate finishes; the new title is publication.title and the daily row is in publication_daily
def test_lock_timeout_says_try_again(pg_url)      # B holds the transaction past the timeout (lock_timeout patched to 1 s for the test): StoreError "another MetaTube is writing", schema still (1, 1)
def test_deadlock_says_try_again(pg_url)          # B locks yt_retention, ..., channel in reverse order (one LOCK each) while migrate locks in order, deadlock_timeout patched low: if migrate is the side aborted, StoreError "another MetaTube is writing" and schema still (1, 1); otherwise B gets 40P01 and migrate completes; either way no row is lost
def test_every_row_accounted_for(pg_url)          # seed_v1; migrate()["cutover"]: after["destination"] == before["channel"], publication == yt_video, publication_revision == yt_video_with_id, pin == yt_pin, collection == yt_playlist, each analytics table equal
def test_rows_map_column_by_column(pg_url)        # for every seeded yt_video row: same key, platform 'youtube', post_id == video_id, url, rendition_id IS NULL, posted_at == published_at, created_at == first_seen_at, youtube.join(row) equals the old sidecar except a None video_id
def test_status_from_video_id_and_publish_at(pg_url)  # draft / scheduled / live as seeded; none 'removed'
def test_walker_published_query_after_cutover(pg_url) # Walker 2.0's exact SQL from rows.py published(): True for the live and the scheduled run, False for the draft's run and for run_id ''
def test_playlist_without_id_and_privacy(pg_url)  # platform_id NULL; platform_meta == {"privacy": ...}; added unchanged
def test_orphan_analytics_kept(pg_url)            # the daily rows of the id no row holds are in publication_daily
def test_cutover_revisions_are_the_baseline(pg_url)  # one 'cutover' revision per post, values == the row's, by == 'metatube 0002 cutover'
def test_dry_run_changes_nothing(pg_url)          # migrate(dry_run=True) has would_apply == [2], the same counts and notes, and "locked"; afterwards schema == (1, 1), publication absent, yt_video rows unchanged
def test_notes_name_the_awkward_rows(pg_url)      # the string `tags`, the orphan analytics, the playlist without id, run_id '' each reported
def test_count_mismatch_rolls_back(pg_url)        # monkeypatch the file text to drop one INSERT ... SELECT of yt_pin: StoreError, schema still (1, 1), yt_pin rows still there
def test_hand_made_publication_refuses(pg_url)    # apply_0001; CREATE TABLE metatube.publication (x int); migrate -> StoreError naming SQLSTATE class 42; schema (1, 1)
def test_two_machines_cut_over_once(pg_url)       # seed_v1; two threads migrate: one has "applied" [2], the other []; counts equal seed's, not doubled
def test_second_migrate_is_a_no_op(pg_url)        # after the cutover, migrate() == {"applied": []} with no "cutover"
def test_store_migrate_cli_dry_run(walker_dir_with, pg_url, capsys)  # `store migrate --dry-run` prints would_apply and cutover; exit 0
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_cutover.py`: FAIL.
- [ ] **Step 3:** Add the lock, the moves, the `DO` count check, the drops and the view to 0002; write `cutover.py`; `migrate(dry_run)` reads
  `counts` and `notes` before executing, `counts` after, and on a dry run rolls back (raise a private sentinel
  inside `conn.transaction()`, catch it outside). Add `--dry-run` to the `store migrate` parser.
- [ ] **Step 4:** Same command: PASS; then `tests/test_store_schema.py` again: PASS.
- [ ] **Step 5:** Commit `store: the cutover moves every yt_* row, checks the counts, dry run`.

### Task 4: Publications in the store-mode commands

**Files:**
- Create: `.../store/publications.py`
- Modify: `.../store/source.py`, `.../store/mode.py`, `.../cli.py` (`_set_video_id_store` replace path; the
  sidecar comparison at `_upload_store`, about line 433; `write-sidecar`'s, about line 288; `update`'s store path,
  for the `applied` revision)
- Test: `tests/test_store_sidecars.py`, `tests/test_store_publish.py`, `tests/test_store_mode.py`,
  `tests/test_store_playlists.py` (ported: their direct SQL on `yt_*` goes through `store_seed.seed_publication` or
  `publications`)

**Interfaces:**
- Consumes: `platforms.youtube` (`split`, `join`, `status_of`, `url_of`, `same_metadata`), Task 2's
  `PgStore.destinations`.
- Produces (`publications.py`; `cur` is a psycopg cursor, `key` a `YtKey`, `channel` a YouTube account id):
  - `destination_id(cur, channel: str, platform: str = "youtube") -> int` (StoreError `channel <id> is not
    registered; run channel register --profile <profile>`, the old FK message).
  - `KEY_WHERE` (destination, key, `rendition_id IS NULL`, `status <> 'removed'`), used by every statement below.
  - `get(cur, dest: int, key, *, lock: bool = False) -> tuple[dict, str | None] | None` (joined sidecar, post id).
  - `write_metadata(cur, dest: int, key, sidecar: dict, post_id: str | None) -> None` (insert or update; sets
    `status`, `url`, `metadata_updated_at`, and `posted_at` from `uploaded_at` when NULL).
  - `replace(cur, dest: int, key, old: str, new: str, sidecar: dict) -> None` (Decision 6).
  - `ids_of(cur, dest: int, subject, series, episode, lang) -> dict[tuple[str, int | None], str | None]`.
  - `channels_with_row(cur, key) -> list[str]`; `claimed(cur) -> dict[str, tuple]` (removed rows included).
  - `pins(cur, dest, subject, series, lang)`, `save_pin(...)`, `collections(cur, dest, subject, series, lang)`,
    `save_collection(...)` with the same values `load_manifest_store`/`save_manifest_store` use today.
  - `record_applied(cur, dest: int, key, sent: dict) -> None`: inserts an `applied` revision (Decision 10) with the
    values `update_argv` sent (`title`, and `description` and `tags` when sent), the row's other values, and
    `changed` = the sent field names. `update --execute` calls it in store mode after ytstudio exits 0, never on a
    dry run or a failure.
  - `promote_due(store) -> int` (Decision 5; one `UPDATE ... WHERE platform = 'youtube' AND status = 'scheduled'
    AND metatube.ts_or_null(platform_meta->>'publish_at') <= now()`), called in `mode.open_context` after `check`.
  - `source.get_sidecar`, `put_sidecar`, `set_row_video_id`, `video_rows`, `load_manifest_store`,
    `save_manifest_store`, `channels_with_row` keep their signatures and return shapes; their SQL moves to the
    functions above.

- [ ] **Step 1: Write the failing tests** (beyond the ported ones)

```python
def test_put_sidecar_splits_into_columns(configured_store)   # write-sidecar then SELECT title, tags, platform_meta: as youtube.split; get_sidecar returns the joined dict
def test_draft_file_with_null_video_id_still_mirrors(configured_store)  # a file with `video_id: null`: write-sidecar, then upload's file-vs-row check passes (same_metadata)
def test_replace_deleted_makes_removed_and_new_row(configured_store)    # set-video-id --replace-deleted: old row status 'removed', new row same key/title with the new post_id; get_sidecar returns the new id
def test_removed_row_is_invisible_to_status_and_export(configured_store)  # walker-status lists the new id only; store export `videos` has only the new id
def test_import_of_a_removed_id_is_a_conflict(configured_store)
def test_scheduled_is_promoted_when_due(configured_store)    # a scheduled row with publish_at in the past becomes 'live' on the next store-mode command
def test_unregistered_channel_message_is_unchanged(configured_store)  # write-sidecar --channel UCnot -> "channel UCnot is not registered; run channel register --profile"
def test_upload_sets_post_and_posted_revision(configured_store)  # the existing fake-ytstudio upload test: status 'live', url set, one 'posted' revision
def test_update_execute_writes_applied_revision(configured_store) # fake ytstudio exit 0: one 'applied' revision, title/description/tags == the argv sent, changed == ['title', 'description', 'tags']; dry run or exit 1: none
def test_promote_due_not_on_store_status(configured_store)       # a due scheduled row stays 'scheduled' after `store status` and `channel list`
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_sidecars.py tests/test_store_publish.py
  tests/test_store_mode.py tests/test_store_playlists.py`: FAIL.
- [ ] **Step 3:** Write `publications.py`; move `source.py` onto it; replace each sidecar equality with
  `youtube.same_metadata` (`grep -n "sidecar_json(" src` lists them: `cli.py` upload and write-sidecar,
  `transfer.py` import and check; this task does `cli.py`, Task 5 `transfer.py`); the replace path calls
  `publications.replace`.
- [ ] **Step 4:** Same command: PASS.
- [ ] **Step 5:** Commit `store: sidecars, ids, pins and playlists on publications`.

### Task 5: Import, export, the check, analytics

**Files:**
- Modify: `.../store/transfer.py`, `.../store/analytics.py`
- Test: `tests/test_store_transfer.py`, `tests/test_analytics.py`, `tests/test_analytics_report.py` (ported)

**Interfaces:**
- Consumes: Task 4's `publications` (`claimed`, `get`, `write_metadata`, `save_pin`, `save_collection`), Task 1's
  `same_metadata`.
- Produces: `apply_import` inserts through `publications`; `plan_import` and `check` compare with
  `same_metadata`; `ImportItem.table` values stay `yt_video`, `yt_pin`, `yt_playlist` (they are printed, and the
  skill doc names them; renaming would change output). `analytics.video_rows` keeps its dict keys (`channel_id`,
  `video_id`, `episode`, `lang`, `run_id`, `short_number`, `sidecar`, `published_at`), reading
  `status IN ('scheduled', 'live')` only; `fetch_one` and `_video_report` read and write
  `publication_daily/_traffic/_retention` with `platform = 'youtube'`; `_published` updates `posted_at` by
  `(platform, post_id)`.

- [ ] **Step 1: Write the failing tests** (beyond the ported ones)

```python
def test_export_bytes_unchanged_by_the_cutover(configured_store, tmp_path)  # seed through 0.7.1 SQL (apply_0001 + seed), export; migrate; export again: identical text
def test_import_into_neutral_tables(configured_store)  # a 0.6.1 metatube.yaml + sidecar files: rows in publication, pin, collection; a second import all 'unchanged'
def test_analytics_keyed_by_post(configured_store)     # fetch with the fake ytstudio: publication_daily rows have platform 'youtube', post_id == video id
def test_removed_post_not_fetched(configured_store)
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_transfer.py tests/test_analytics.py
  tests/test_analytics_report.py`: FAIL.
- [ ] **Step 3:** Move the SQL. `grep -rn "yt_\|metatube\.channel" src` must then list only `0001_metatube.sql`,
  0002's moves and drops, `cutover.py`, the view, and `ImportItem.table` strings.
- [ ] **Step 4:** `uv run pytest -q` and `uv run pytest -q -m docker`: all PASS.
- [ ] **Step 5:** Commit `store: import, export and analytics on the neutral tables`.

### Task 6: `store status`, docs, version

**Files:**
- Modify: `.../cli.py` (`cmd_store_status`), `docs/reference/store-schema.md`, `skills/metatube/SKILL.md`,
  `README.md`, `skills/metatube/helper/pyproject.toml`, `.claude-plugin/plugin.json`
- Test: `tests/test_store_schema.py` (`test_store_status_json`), `tests/test_examples.py` if it pins docs

**Interfaces:**
- Produces: `store status` JSON adds `destinations: [{"platform", "account_id", "title"}]`; `metatube` shows
  `version 2, compat 2`; a compat-1 store shows `usable: false`, `next_step: "run metatube-helper store migrate"`.

- [ ] **Step 1: Write the failing tests**

```python
def test_store_status_json(configured_store, capsys)   # existing; plus payload["destinations"] == [] and payload["metatube"]["compat"] == 2
def test_store_status_on_a_compat_1_store(walker_dir_with, pg_url, capsys)  # apply_0001: usable False, next_step names store migrate, exit 1
```

- [ ] **Step 2:** `uv run pytest -q -m docker tests/test_store_schema.py -k status`: FAIL.
- [ ] **Step 3:** Change `cmd_store_status`. Rewrite `store-schema.md`: version 2, compat 2 (MetaTube 2.0.0); "Who
  writes what" (Walker reads `publication` as its own contract says; Walker 1.0.x reads the `yt_video` view; Studio
  reads every table); the version rule (compat 2 since 2.0.0; the cutover is 0002, one transaction; readers tell it
  by `to_regclass('metatube.publication')`; the cutover's lock and its timeout); identity (destination + key +
  `rendition_id`); each table of Decision 3 with its columns, keys and guard; the sidecar join rule of Decision 4;
  status (Decision 5's regex, promotion, `posted_at` = upload time, a video deleted by hand stays `live`); revisions
  (the four kinds, `changed`, `by`, thumbnails not revisioned); analytics by `(platform, post_id)`. Restate "Sidecar
  files and Walker's prune" on `publication`: a sidecar file beside a run's video or Short is held in the store when
  a `publication` row of that run and Short (any destination, `platform = 'youtube'`, `status <> 'removed'`) has
  `post_id` equal to the file's `video_id`, and the joined sidecar equals `sidecar_json(load_sidecar(file))` with
  `video_id` left out of both. SKILL.md, one paragraph under **Shared store**: "after updating to 2.0.0 run `store
  migrate --dry-run`, then `store migrate`, once per store, before Walker Studio 1.1; it waits for MetaTube
  writes in flight (up to 30 s for each lock it takes; readers may queue behind its last step) and then blocks other
  MetaTube writes while it runs; if it cannot get its locks it says to try again and changes nothing. A machine still on 0.7.1 then refuses every store command, and
  its `store status` says the store refused a read: update it to 2.0.0." README's store paragraph (line ~236)
  names the new tables; the roadmap gets `- [x] Platform-neutral publishing; YouTube as its first adapter (2.0.0)`.
  Version 2.0.0 in both files.
- [ ] **Step 4:** `uv run pytest -q` and `uv run pytest -q -m docker`: PASS.
- [ ] **Step 5:** Commit `2.0.0: neutral publishing; docs and store status`.

### Task 7 (walker-studio repo): Studio 1.1.0 reads the neutral tables

Branch `feat/metatube-neutral` from `origin/main` (3e5b9ca or later) in a worktree under
`C:/2026/rkumar/walker-studio-wt/`; the version stays 1.1.0 (untagged). Tests: `cd backend && uv run ruff check src
tests && uv run pytest -q`.

**Files:**
- Create: `backend/tests/fixtures/store/metatube_0002.sql` (verbatim copy of MetaTube's `0002_neutral.sql`)
- Modify: `backend/tests/pg.py` (`FIXTURE_FILES = ("walker_0001.sql", "walker_0002.sql", "metatube_0001.sql",
  "metatube_0002.sql")`, helpers below), `backend/src/studio/store/schemas.py`, `backend/src/studio/store/gate.py:36`,
  `backend/src/studio/store/metatube_read.py`, `backend/src/studio/review/channel.py:119`
- Test: `backend/tests/test_metatube_read.py`, `test_channels.py`, `test_review_channel.py`,
  `test_review_channels.py` (ported to the helpers), `test_store_schema.py`

**Interfaces:**
- Produces: `schemas.METATUBE = Need("metatube", 2, 2, "run metatube-helper store migrate (MetaTube 2.0.0 or later)")`;
  `gate.METATUBE_MIN = (2, 0, 0)` (a helper older than 2.0.0 is the store page's "tools" state, "update MetaTube to
  2.0.0 or later", never a helper error from Review, Publish or Channels);
  `pg.add_destination(conn, account_id, title) -> int`; `pg.add_publication(conn, account_id, *, subject, series,
  episode, lang, run_id, short=None, post_id=None, status=None, title=None, description=None, tags=None,
  platform_meta=None, posted_at=None) -> int` (status derived as MetaTube does when None);
  `pg.add_daily(conn, post_id, day, views, minutes)`. `metatube_read`'s public functions and dataclasses keep their
  names and fields (`YtVideo.sidecar` is the joined sidecar by the contract's rule, `published_at` is `posted_at`,
  `YtPlaylist.playlist_id` is `platform_id`, `privacy` is `platform_meta->>'privacy'` or `''`). Every read is
  `platform = 'youtube'`, and video reads add `status <> 'removed'`. `views` reads `publication_daily` by post id.
  `holder` looks up `publication` by `(platform, post_id)` in any status.

- [ ] **Step 1: Write the failing tests**

```python
def test_metatube_compat_1_is_the_store_page(pgconn)   # schema_version set to (1, 1): problem(conn, METATUBE).next_step names store migrate
def test_metatube_0_7_1_is_too_old()                   # StoreGate with metatube_version -> "0.7.1" against a cut-over store: _tools().state == "tools", reason has "0.7.1", next_step has "2.0.0"
def test_sidecar_is_joined_from_columns(pgconn)        # add_publication(title="T", tags=["a"], platform_meta={"privacy": "public"}, post_id="v"): videos(...)[0].sidecar == {"title": "T", "tags": ["a"], "privacy": "public", "video_id": "v"}
def test_removed_publication_is_not_listed(pgconn)
def test_holder_finds_a_publication_by_post_id(pgconn)
```

- [ ] **Step 2:** `uv run pytest -q tests/test_metatube_read.py tests/test_store_schema.py tests/test_store_gate.py`:
  FAIL.
- [ ] **Step 3:** Copy the fixture, add the helpers, change `Need`, `METATUBE_MIN` and the SQL; port the four test files' `INSERT INTO
  metatube.yt_*` to the helpers (`grep -rn "metatube\.\(yt_\|channel\)" backend` then lists nothing outside
  `metatube_0001.sql`).
- [ ] **Step 4:** `uv run ruff check src tests && uv run pytest -q`: PASS.
- [ ] **Step 5:** Commit `store: read MetaTube's neutral tables (metatube compat 2)`.

## Rollout (for the maintainer)

Tags in order: MetaTube 2.0.0, Studio 1.1.0 (with Task 7), Walker's `studio` extra pin, Walker 2.0.0. On the Azure
store: install MetaTube 2.0.0 on one machine, run `store migrate --dry-run`, read the counts and notes, then run
`store migrate`. The database's point-in-time restore (35 days) is the way back. Walker needs no change: 2.0.0
already reads `publication`, and 1.0.1 reads the view.

## Self-review

- Spec coverage: §8 tables -> Decision 3, Tasks 2-3; renditions (`rendition_id` NULL) -> Decision 3, Task 3 test;
  revisions -> Decision 10, Task 2; §9 one-step cutover, only writer, schema_version -> Decision 11, Tasks 2-3;
  §13 `publication` exists -> Task 3 Walker query test; §3 no table per platform -> `platform` column everywhere;
  no fact twice -> Decisions 2, 3, 4 (`uploaded_at` kept as the sidecar's text, `posted_at` the time: noted as a
  question of reading, not a second truth); §10 step 3 YouTube adapter -> Task 1, Decision 12; Studio -> Task 7.
- Types: `YtKey` used in Tasks 4-5 as today; `publications.get` returns `(dict, str | None)` as `get_sidecar` did;
  `migrate` now returns a dict (Task 3) and `cmd_store_migrate` is its only caller besides tests and
  `configured_store` (which ignores the value).
- Review Focus: seven lines, each with its test in Tasks 2, 3 or 4.
- No data lost between commits: Task 2's 0002 only creates (it copies and drops nothing); Task 3 adds the lock,
  moves, check, drops and view together.

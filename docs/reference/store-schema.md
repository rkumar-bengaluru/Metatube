# The `metatube` schema: MetaTube's contract for the shared store

Version: schema version 4, compat 2 (MetaTube 2.1.0). Design: Walker's
`docs/design/specs/2026-12-11-shared-store-design.md` (section 5).

The shared store is Walker's Postgres database and Azure Blob container. MetaTube writes the Postgres schema
`metatube` and reads Walker's `walker` schema against Walker's own `docs/reference/store-schema.md`. Walker and
Walker Studio read `metatube` against this page, without importing MetaTube. A column, a value or a rule that is
not here is MetaTube's own and may change in any release. The source of truth is
`skills/metatube/helper/src/metatube_helper/store/migrations/`; when it and this page disagree, the page is wrong
and is fixed in the same change.

## Reaching the container

The helper opens the container named by `WALKER_BLOB_URL` (environment first, then Walker's `~/.walker/.env`), in
one of three ways:

- A SAS in the URL (a `sig=` in its query): the token signs every request and expires on its own date; the
  `AZURE_*` values are ignored.
- No SAS: service-principal mode. `AZURE_TENANT_ID`, `AZURE_CLIENT_ID` and `AZURE_CLIENT_SECRET` must all be set,
  and the principal needs Storage Blob Data Contributor on the container. There is no SAS token to renew, but the
  client secret has its own expiry. A missing value is an error that names the variable, never a value.
- `WALKER_BLOB_CONNECTION` (Azurite, local): unchanged.

```
WALKER_BLOB_URL=https://<account>.blob.core.windows.net/<container>
AZURE_TENANT_ID=...
AZURE_CLIENT_ID=...
AZURE_CLIENT_SECRET=...
```

`store status` shows `auth: "service principal (client id ending xxxx)"` in place of `sas_days_left`. The client
secret is replaced by `<hidden>` in any message; a failed sign-in says the service principal could not sign in.

## Who writes what

- Only `metatube-helper` writes the `metatube` schema (`store migrate` creates it).
- Walker 2.x reads `metatube.publication(subject, series, episode, lang, run_id, rendition_id, status)`, rows of any
  platform: a run is published when a row with its natural key has `status` `scheduled` or `live`. It finds
  `publication` with `to_regclass('metatube.publication')`. These names and meanings hold for as long as `compat` is 2.
- Walker 1.0.x reads `metatube.yt_video(subject, series, episode, lang, run_id, video_id)`. Since 0003 that name is
  a read-only view over `publication` (below), kept only for it; it is dropped at the next `compat` move.
- Walker Studio reads every table.
- No foreign key crosses schemas: a run is named by Walker's natural key, never by `walker.run.id`.

## The version rule

`metatube.schema_version(version integer, compat integer, applied_at timestamptz)` holds one row. Migration 0001
inserts `(1, 1, now())`; each later migration sets `version` to its own number and `applied_at` to its time (0003
also sets `compat`). Read it as `SELECT version, compat FROM metatube.schema_version ORDER BY version DESC LIMIT 1`.

- `version` counts MetaTube's migrations. A migration that only adds (a table, a nullable column, a value of a
  documented set) moves `version` and leaves `compat`.
- `compat` moves only with a migration that breaks readers: dropping or renaming a table or column, or changing
  what a value means. It was 1 through MetaTube 0.x and is **2 since 2.0.0**.
- **0002** creates the neutral schema empty, beside `yt_*`, at `(2, 1)`: nothing is moved or dropped and a MetaTube
  0.7.1 keeps working. **0003**, the cutover, moves every row, drops the old tables and sets `(3, 2)`. Pending files
  run in one transaction, so a released MetaTube never leaves a store at `(2, 1)`.
- A reader tells a store before the cutover by `to_regclass('metatube.publication')`: only 0003 creates that table.
  A store at `(2, 1)` therefore reads as a store before the cutover, whatever its `version` says.
- A reader declares the least `version` it needs and the `compat` it was written for. It refuses when the schema is
  missing, older than it needs, or of another `compat`, and names the command to run (`metatube-helper store
  migrate`, or "update"). A newer schema of the same `compat` is fine: there is no upper bound. Everything on this
  page is version 3, compat 2, except `publication.words` and its trigger, which are version 4.
- MetaTube itself needs `version >=` the number of its migration files and `compat == 2`, and reads `walker` at
  `version >= 1`, `compat == 1`. A compat 1 store is "from before MetaTube 2.0's cutover": `store status` shows
  `usable: false`, `next_step: "run metatube-helper store migrate"` and exits 1. A MetaTube 0.7.1 refuses a compat 2
  store before it writes, and its `store status` reports that the store refused a read (`UndefinedTable`, with a
  network next step): that means "update MetaTube", not a network problem. So update MetaTube to 2.0.0 on every
  computer first, then run `store migrate` once from one of them.
- Migrations run under `pg_advisory_lock(hashtext('metatube.migrate'))` (session-level), in **one transaction** for
  every pending file, so two machines migrating at once apply each file once.
- The cutover's locks: 0003 begins with `LOCK TABLE channel, yt_video, yt_pin, yt_playlist, yt_daily, yt_traffic,
  yt_retention IN EXCLUSIVE MODE`. It waits for writes in flight to commit, then blocks other writes until the
  transaction ends; reads still pass, until the `DROP`s take ACCESS EXCLUSIVE. `migrate` sets `lock_timeout` (30 s by
  default) with `SET LOCAL`, and it applies **to each lock request**, not the whole migration. A lock not granted in
  time (55P03), or a deadlock with another writer (40P01), fails the migration with "another MetaTube is writing to
  the store; try again", and the store is left as it was.
- `store migrate --dry-run` runs no migration file and takes no lock: it reads in one read-only snapshot and reports
  what each row will become.
- A count check inside 0003 compares the rows moved with the rows read (destinations, publications, `cutover`
  revisions, pins, collections, each analytics table); a difference raises `metatube cutover: <table> has <n> rows,
  expected <m>` and nothing is kept.

Postgres 15 or later is needed (`publication`'s unique key is `NULLS NOT DISTINCT`); Walker's compose stack and
Azure run 16.

## Identity

A post is named by its destination (a platform and an account), Walker's natural key `(subject, series, episode,
lang, run_id)` (Walker's `store-schema.md`), the Short's number, and a rendition: `(destination_id, subject, series,
episode, lang, run_id, short_number, rendition_id)`, unique among rows not `removed`, nulls not distinct.

- `''`, never null, in `subject`, `series`, `episode`, `lang` and `run_id`, so the unique keys hold.
- A single walker (outside a series) is `series = ''` and `episode = ''`.
- `run_id = ''` means "run unknown": an episode imported with a `post_id` whose run is no longer on any machine. It
  may be filled in once. A row with `run_id = ''` never matches Walker's `published()` (Walker asks for a real run
  id).
- `rendition_id` is Walker's rendition id (`walker.store.collect.rendition_id(descriptor)`, 64 lowercase hex
  characters). Null is the default rendition, which is every row the cutover migrated and every upload so far.
- A `post_id` is unique per platform (`UNIQUE (platform, post_id)`), including among removed rows.
- One render may have rows on several destinations.

## Tables

### `metatube.destination`

An account on a platform. MetaTube's CLI and `metatube.yaml` still call a YouTube destination a channel.

| Column | Type | Meaning |
|---|---|---|
| `id` | bigint, identity, primary key | MetaTube's own; another schema never stores it. |
| `platform` | text, not null | `youtube`, `linkedin`, `x`, `instagram` or `facebook` (only `youtube` is written so far). |
| `account_id` | text, not null | The platform's id of the account (a YouTube channel id, `UC...`). |
| `title` | text, not null | The account's title as the platform last gave it. |
| `added_at` | timestamptz, not null | When the account was first registered. |

**Unique** on `(platform, account_id)` and on `(id, platform)`. A destination is registered from a ytstudio profile
logged in to it (`metatube-helper channel register`).

### `metatube.publication`

One row per post MetaTube keeps metadata for: an episode's cut or one of its Shorts, on one destination.

| Column | Type | Meaning |
|---|---|---|
| `id` | bigint, identity, primary key | MetaTube's own. |
| `destination_id`, `platform` | bigint, text, not null | The destination; `(destination_id, platform)` references `destination (id, platform)`, so `platform` is the destination's. |
| `subject`, `series`, `episode`, `lang`, `run_id` | text, not null | The key above (`series` and `episode` default `''`). |
| `short_number` | integer, null | The Short's number (1, 2, ...); null for the episode's cut. |
| `rendition_id` | text, null | See Identity. |
| `post_id` | text, null | The platform's id once uploaded or matched; null for a draft. |
| `url` | text, null | The post's address (`https://www.youtube.com/watch?v=<post_id>`). |
| `status` | text, not null | `draft`, `scheduled`, `live` or `removed` (below). |
| `posted_at` | timestamptz, null | When the post was uploaded (below); null until known. |
| `title`, `description` | text, null | The sidecar's, when it had them as strings. |
| `tags` | text[], null | The sidecar's tags, when it had a list of strings. |
| `platform_meta` | jsonb, not null, default `{}` | Every other sidecar key (below). |
| `words` | text, not null, default `metatube` | Whose words the post publishes: `metatube` (MetaTube's drafts) or `walker` (Walker's `publish.yaml`, through `walker publish --json`); checked. Version 4. Not part of the sidecar. |
| `metadata_updated_at` | timestamptz, not null | When the metadata was last written. |
| `created_at` | timestamptz, not null | When the row was made. |

Constraints: `publication_draft_iff_no_post` (`(post_id IS NULL) = (status = 'draft')`); the unique index
`publication_key` (the key, among `status <> 'removed'`); `UNIQUE (platform, post_id)`. Indexes `publication_run`
(`subject, series, episode, lang, run_id`) and `publication_scheduled` (partial, `status = 'scheduled'`).

**The guard** (`metatube.publication_guard()`, `BEFORE UPDATE OR DELETE`). On a row whose `post_id` is not null it
refuses, with these messages (each starts `metatube: post <post_id> `):

- deleting it: `cannot be deleted`;
- any change to a row that is `removed`: `was removed and cannot change`;
- changing `post_id`: `cannot be changed or removed`;
- changing `destination_id`, `platform`, `subject`, `series`, `episode`, `lang`, `short_number` or `rendition_id`, or
  `run_id` unless it was `''` (which may be filled in once): `cannot be moved to another destination, key or run`;
- setting `status` to `removed`, unless the transaction ran `SELECT set_config('metatube.remove_post_id', <post
  id>, true)` (MetaTube does so only in `set-video-id --replace-deleted`, after the channel check and the
  platform's answer that the old post is gone): `can be removed only by replace-deleted`.

A draft (no post id) is free, except that an update giving it a status other than `draft` while it still has no post
id raises `metatube: draft <publication id> has no post id, so its status stays draft`; on insert the same rule is
the constraint `publication_draft_iff_no_post`. `publication_no_truncate` (`BEFORE TRUNCATE`) refuses `metatube:
publication cannot be truncated`.

**Walker's words** (`metatube.publication_walker_words()`, `BEFORE UPDATE`, version 4). On a row whose `words` is
`walker` before or after the update, a change to `title`, `description` or `tags` is refused with `metatube: post
<post_id> publishes Walker's words; change them in Walker` (`(draft)` in place of a post id the row does not have
yet), unless the transaction ran `SELECT set_config('metatube.words_writer', 'walker', true)` (only MetaTube's
Walker path does). `platform_meta`, `status` and the `words` marker itself are not guarded by it; changing `words`
alone writes no revision.

Replacing a deleted post makes a new publication: in one transaction the old row goes to `removed` (first, which
frees its key) and a row with the same key and metadata and the new `post_id` is inserted. A removed row keeps its
post id, its revisions and its analytics.

### `metatube.publication_revision`

The record of a post's metadata; append-only (a trigger refuses update, delete and truncate: `metatube: publication
revisions cannot be changed, deleted or truncated`).

| Column | Type | Meaning |
|---|---|---|
| `id` | bigint, identity, primary key | |
| `publication_id` | bigint, not null, references `publication` | |
| `kind` | text, not null | `cutover`, `posted`, `edited` or `applied` (below). |
| `post_id` | text, not null | The post's id. |
| `title`, `description`, `tags`, `platform_meta` | as on `publication` | The values after the change. |
| `changed` | text[], not null | The columns concerned, among `title`, `description`, `tags` and `platform_meta` (one entry for any key of it), in that order; `{}` for a baseline. |
| `at` | timestamptz, not null | When. |
| `by` | text, not null | The writer: `metatube-helper <version> on <host>` (set in `metatube.by` by every write transaction), else the session's user; `metatube 0003 cutover` for `cutover`. |

- `cutover`: one per migrated row that has a post id, `at` its last write, `changed` empty.
- `posted`: a row gets a post id (an insert with one, or an update from null); `changed` empty. A statement that also
  changes metadata writes only this revision.
- `edited`: a row that had a post id has its `title`, `description`, `tags` or `platform_meta` changed
  (`publication_revise`, `AFTER INSERT OR UPDATE`). A change of `status`, `posted_at`, `url` or
  `metadata_updated_at` alone writes none.
- `applied`: written by `update --execute` when ytstudio exits 0: the values sent, `changed` the columns sent
  (`title`, and `description` and `tags` when sent). It dates when the platform got the change.
- Thumbnails are not revisioned.

### `metatube.pin`

The run MetaTube publishes for an episode and language on a destination, when it is not simply the latest.

| Column | Type | Meaning |
|---|---|---|
| `destination_id` | bigint, not null, references `destination` | |
| `subject`, `series`, `episode`, `lang` | text, not null (`series`, `episode` default `''`) | The owner and language. |
| `pin_run` | text, null | The pinned run id; null for "the latest". |
| `blank_caption` | boolean, not null, default false | A one-cue blank caption track was added to hide auto-captions. |

**Primary key** `(destination_id, subject, series, episode, lang)`.

### `metatube.collection`

A series' collection (a YouTube playlist) on a destination, per language: its episodes', or its Shorts'.

| Column | Type | Meaning |
|---|---|---|
| `id` | bigint, identity, primary key | |
| `destination_id`, `platform` | bigint, text, not null | As on `publication`. |
| `subject`, `series`, `lang` | text, not null | The series and language. |
| `kind` | text, not null | `episodes` or `shorts`. |
| `platform_id` | text, null | The platform's id once created or adopted (YouTube's playlist id); null while planned. |
| `title`, `description` | text, not null | As drafted. |
| `platform_meta` | jsonb, not null, default `{}` | For YouTube, `{"privacy": ...}`. |
| `added` | jsonb, not null, default `[]` | The post ids MetaTube added (or found) in it, in order; they may include ids no publication holds. |

**Unique** on `(destination_id, subject, series, lang, kind)` and on `(platform, platform_id)` (nulls ignored).

### `metatube.publication_daily`, `publication_traffic`, `publication_retention`

The platform's analytics about one post, keyed by `(platform, post_id)` with **no foreign key**: every row of a
removed or unknown post stays. A reader joins `publication` on `(platform, post_id)`.

- `publication_daily(platform, post_id, day, views, engaged_views, minutes, avd_s, avp, likes, shares, comments,
  subs_gained, fetched_at)`, **primary key** `(platform, post_id, day)`: a later fetch replaces the day. `views` and
  `engaged_views`, `likes`, `shares`, `comments`, `subs_gained` are bigint (null allowed), `minutes` (minutes
  watched), `avd_s` (average view duration in seconds) and `avp` (average percentage viewed) double precision.
- `publication_traffic(platform, post_id, source, views, start_day, end_day, fetched_at)`, **primary key**
  `(platform, post_id, source)`: views by traffic source over the last fetch's window; each fetch replaces the
  post's rows.
- `publication_retention(id, platform, post_id, fetched_at, views_at_fetch, points)`: every fetch kept. `points` is
  the curve, 100 entries `[[elapsed_ratio, audience_watch_ratio, relative_retention], ...]`; `views_at_fetch`
  (bigint, null) is the sum of the post's `publication_daily.views` when it was fetched; `points` is jsonb, not null.

### `metatube.yt_video` (a view, for Walker 1.0.x)

`SELECT DISTINCT subject, series, episode, lang, run_id, post_id AS video_id FROM metatube.publication WHERE platform
= 'youtube' AND status IN ('scheduled', 'live')`. Read-only (`DISTINCT`); it holds nothing. `channel`, `yt_pin`,
`yt_playlist`, `yt_daily`, `yt_traffic` and `yt_retention` no longer exist after 0003.

### `metatube.ts_or_null(text)`

A helper: returns a timestamptz only for text that matches the time rule below, else null.

## The sidecar and its join rule

The sidecar is the YAML file MetaTube writes beside a video. It never sits whole in a row:

- `title` and `description` go to their columns when they are strings, `tags` when it is a list of strings. A key of
  another type stays in `platform_meta` under its own key, so a malformed imported sidecar still round-trips. Null in
  a column means the sidecar had no such key.
- `video_id` is dropped: `post_id` is the truth.
- Every other key stays in `platform_meta` as the sidecar's JSON wrote it: `privacy`, `publish_at`, `category_id`,
  `default_language`, `default_audio_language`, `made_for_kids`, `uploaded_at` (as ytstudio wrote it, its UTC offset
  kept).
- **Joining back:** `platform_meta`, plus each non-null column, plus `video_id: post_id` when there is a post.
- Comparisons of sidecars leave `video_id` out of both, and compare the ids on their own (a draft's file may say
  `video_id: null`).

## Status and times

- **A time counts** only when it matches `\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})`
  (ASCII digits) with `fullmatch`: an explicit offset is required. Anything else (a naive time, a bare date,
  `tomorrow`, `infinity`) is no time, in `ts_or_null` and in MetaTube's code alike.
- **Status:** `draft` has no post id; `scheduled` has one and `platform_meta.publish_at` is a time still ahead;
  `live` has one otherwise; `removed` is a post replaced after the platform said it is gone.
- **Promotion:** a YouTube post's `scheduled` row whose time has passed becomes `live`, in one update at the start of
  every store-mode command (including `walker-status`). It writes no revision. A promotion that fails is not a
  failure of the command: the command's output carries a `store_warnings` list naming it.
- **`posted_at`** is the upload time, not the go-live time of a scheduled video: the sidecar's `uploaded_at`, else
  the platform's own date, as a time by the rule above; otherwise null. The cutover (0003) takes the 0.7.1 row's
  `published_at`, else the sidecar's `uploaded_at` when it is a time by that rule; otherwise null.
- A post deleted by hand on the platform stays `live` until `set-video-id --replace-deleted`.

## Sidecar files and Walker's prune

The sidecar file `<stem>.yaml` beside a run's video or Short mirrors one destination's row. Walker may rely on this
rule to prune a run folder that holds sidecar files: a sidecar file beside a run's video or Short is held in the
store when:

- a `publication` row of that run and Short (any destination, `platform = 'youtube'`, `status <> 'removed'`) has a
  `post_id` equal to the file's `video_id`;
- and the joined sidecar equals `sidecar_json(load_sidecar(file))`, with `video_id` left out of both.

`sidecar_json(load_sidecar(file))` is the file read as YAML with each date or timestamp written as ISO 8601 text, its
UTC offset kept as written (`2026-12-11T10:00:00Z` stays `2026-12-11T10:00:00+00:00`, a bare date stays
`2026-12-11`), and compared as JSON.

## `metatube.yaml` in store mode

A Walker source's `metatube.yaml` is MetaTube's export of the store, for people and for git; a reader of the store
does not need it. The rules a reader of the file may rely on:

- It is generated: its first line is `# Generated by metatube-helper store export from the shared store; change it
  through MetaTube, not by hand.` MetaTube replaces a `metatube.yaml` without that line only through `store import
  --execute`: before a source is imported, no store-mode command rewrites it (each reports `export_error`).
- `store import` is all or nothing: one conflict (a record that differs from the store, a video id held elsewhere,
  a pin or playlist recorded between the plan and the apply ("recorded meanwhile"), or a sidecar file that fails
  MetaTube's lint) and nothing is inserted or exported. It inserts pins and playlists only; it never overwrites one.
  A sidecar that fails
  lint blocks the import until it is fixed.
- Its top-level `channel:` is the channel of the first import (the file's `channel:`, else the `--channel` given,
  else MetaTube's configured `channel_id`), and every later export keeps it. That channel's records sit at the top
  in 0.6.1's shape (English, other languages under `languages.<lang>`); every other channel's under
  `channels.<id>` in the same shape.
- `episodes.<key>` holds one `video_id` per episode, language and channel, and `shorts: {<lang>: {<episode>: {<n>:
  <video_id>}}}` one per Short number; `videos: {<lang>: {<episode>: [{run_id, short, video_id}, ...]}}` lists
  every row with a video id (sorted by language, episode, run, Short with the cut first, id), so an export never
  drops one. `store import` reads all three back; an id `videos` lists takes its run from there.
- `walker-sync` in store mode writes nothing: it compares the store with `metatube.yaml` and with the sidecar files
  of one language (`--lang`, default `en`).

## What a reader may rely on, and what is MetaTube's own

A reader may rely on: the tables, columns, types, keys and uniqueness above; `''` never null in the identity; the
trigger's rules; the version rule. MetaTube's own: the surrogate `id` values, and the inside of `sidecar` beyond
MetaTube's sidecar schema (`skills/metatube/references/sidecar-schema.md`).

## Changelog

- Version 4 (MetaTube 2.1.0, migration 0004, compat stays 2): `publication.words` (`metatube` or `walker`, default
  `metatube`, so every existing row keeps MetaTube's words) and the trigger `publication_walker_words`.

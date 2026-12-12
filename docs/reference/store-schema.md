# The `metatube` schema: MetaTube's contract for the shared store

Version: schema version 1, compat 1 (MetaTube 0.7.0). Design: Walker's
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
- Walker reads `metatube.yt_video(subject, series, episode, lang, run_id, video_id)` (whether a run has a
  `video_id`), only when the table exists. That table's name and those columns keep their names and meanings in
  every migration.
- Walker Studio reads every table.
- No foreign key crosses schemas: a run is named by Walker's natural key, never by `walker.run.id`.

## The version rule

`metatube.schema_version(version integer, compat integer, applied_at timestamptz)` holds one row. Migration 0001
inserts `(1, 1, now())`; each later migration sets `version` to its own number and `applied_at` to its time. Read it
as `SELECT version, compat FROM metatube.schema_version ORDER BY version DESC LIMIT 1`.

- `version` counts MetaTube's migrations. A migration that only adds (a table, a nullable column, a value of a
  documented set) moves `version` and leaves `compat`.
- `compat` moves only with a migration that breaks readers: dropping or renaming a table or column, or changing
  what a value means. Within MetaTube 0.x and 1.x `compat` stays 1.
- A reader declares the least `version` it needs (everything on this page is version 1) and the `compat` it was
  written for. It refuses when the schema is missing, older than it needs, or of another `compat`, and names the
  command to run (`metatube-helper store migrate`, or "update"). A newer schema of the same `compat` is fine: there
  is no upper bound.
- MetaTube itself needs `version >=` the number of its migration files and `compat == 1`, and reads `walker` at
  `version >= 1`, `compat == 1`.
- Migrations run under `pg_advisory_lock(hashtext('metatube.migrate'))` (session-level); each file runs in one
  transaction, so two machines migrating at once apply each file once.

Postgres 15 or later is needed (`yt_video`'s unique key is `UNIQUE NULLS NOT DISTINCT`); Walker's compose stack and
Azure run 16.

## Identity

A video is named by Walker's natural key `(subject, series, episode, lang, run_id)` (Walker's `store-schema.md`),
plus the YouTube channel it is on and, for a Short, its number.

- `''`, never null, in `subject`, `series`, `episode`, `lang` and `run_id`, so the unique keys hold.
- A single walker (outside a series) is `series = ''` and `episode = ''`.
- `run_id = ''` means "run unknown": an episode imported with a `video_id` whose run is no longer on any machine.
  It may be filled in once. A row with `run_id = ''` never matches Walker's `published()` (Walker asks for a real
  run id).
- `channel_id` is the YouTube channel id (`UC...`). One render may have rows on several channels.

## Tables

### `metatube.channel`

| Column | Type | Meaning |
|---|---|---|
| `channel_id` | text, primary key | The YouTube channel id (`UC...`). |
| `title` | text, not null | The channel's title as YouTube last gave it. |
| `added_at` | timestamptz, not null | When the channel was first registered. |

A channel is registered from a ytstudio profile logged in to it (`metatube-helper channel register`).

### `metatube.yt_video`

One row per video MetaTube keeps metadata for: an episode's cut, or one of its Shorts.

| Column | Type | Meaning |
|---|---|---|
| `id` | bigint, primary key | MetaTube's own; another schema never stores it. |
| `channel_id` | text, not null, references `channel` | The channel the video is (or will be) on. |
| `video_id` | text, null, **unique** | The YouTube video id once uploaded or matched; null for a draft. |
| `subject` | text, not null | Walker's subject (the repo's folder name). |
| `series` | text, not null, default `''` | The series' name; `''` for a single walker. |
| `episode` | text, not null, default `''` | The episode's folder name; `''` for a single walker. |
| `lang` | text, not null | The cut's language: `en`, `hi`, `zh`. |
| `run_id` | text, not null | Walker's render id (`YYYYMMDD-HHMMSS`); `''` when unknown. |
| `short_number` | integer, null | The Short's number (1, 2, ...); null for the episode's cut. |
| `sidecar` | jsonb, not null | The sidecar: the YAML file MetaTube writes beside the video, as JSON. |
| `sidecar_updated_at` | timestamptz, not null | When `sidecar` was last written. |
| `published_at` | timestamptz, null | When the video went up on YouTube (the sidecar's `uploaded_at`, else YouTube's own date); null until known. |
| `first_seen_at` | timestamptz, not null | When the row was made. |

**Unique** on `(channel_id, subject, series, episode, lang, run_id, short_number)`, nulls not distinct (one row
for an episode's cut per channel and run).

The guard trigger `metatube.yt_video_guard()` (`BEFORE UPDATE OR DELETE`) refuses, on a row whose `video_id` is
not null:

- deleting the row;
- changing or removing `video_id`, except to a new, non-null id inside a transaction that ran
  `SELECT set_config('metatube.replace_video_id', <old id>, true)` (MetaTube does so only in
  `set-video-id --replace-deleted`, after the channel check and YouTube's answer that the old video is gone);
- changing `channel_id`, `subject`, `series`, `episode`, `lang` or `short_number`;
- changing `run_id`, unless it was `''` (run unknown), which may be filled in once.

A row without a `video_id` (a draft) is not guarded. A second trigger, `metatube.yt_video_no_truncate()`
(`BEFORE TRUNCATE`, for each statement), refuses truncating `yt_video` at all.

### `metatube.yt_pin`

The run MetaTube publishes for an episode and language on a channel, when it is not simply the latest.

| Column | Type | Meaning |
|---|---|---|
| `channel_id` | text, not null, references `channel` | |
| `subject`, `series`, `episode`, `lang` | text, not null (`series`, `episode` default `''`) | The owner and language. |
| `pin_run` | text, null | The pinned run id; null for "the latest". |
| `blank_caption` | boolean, not null, default false | A one-cue blank caption track was added to hide YouTube's auto-captions. |

**Primary key** `(channel_id, subject, series, episode, lang)`.

### `metatube.yt_playlist`

A series' playlist on a channel, per language: its episodes', or its Shorts'.

| Column | Type | Meaning |
|---|---|---|
| `channel_id` | text, not null, references `channel` | |
| `subject`, `series`, `lang` | text, not null | The series and language. |
| `kind` | text, not null | `episodes` or `shorts`. |
| `playlist_id` | text, null, **unique** | YouTube's playlist id once created or adopted. |
| `title`, `description`, `privacy` | text, not null | The playlist's text and privacy as drafted. |
| `added` | jsonb, not null, default `[]` | The video ids MetaTube added (or found) in it, in order. |

**Primary key** `(channel_id, subject, series, lang, kind)`.

### `metatube.yt_daily`

YouTube Analytics per video and day, as last fetched.

| Column | Type | Meaning |
|---|---|---|
| `video_id` | text, not null | |
| `day` | date, not null | |
| `views`, `engaged_views` | bigint, null | Views, and engaged views. |
| `minutes` | double precision, null | Minutes watched. |
| `avd_s` | double precision, null | Average view duration, in seconds. |
| `avp` | double precision, null | Average percentage viewed. |
| `likes`, `shares`, `comments`, `subs_gained` | bigint, null | |
| `fetched_at` | timestamptz, not null | When the row was fetched. |

**Primary key** `(video_id, day)`: a later fetch replaces the day.

### `metatube.yt_traffic`

Views by traffic source per video, over the last fetch's window (each fetch replaces the video's rows).

| Column | Type | Meaning |
|---|---|---|
| `video_id` | text, not null | |
| `source` | text, not null | YouTube's traffic source type. |
| `views` | bigint, not null | |
| `start_day`, `end_day` | date, not null | The window the views were counted over. |
| `fetched_at` | timestamptz, not null | |

**Primary key** `(video_id, source)`.

### `metatube.yt_retention`

The audience retention curve of a video, every fetch kept.

| Column | Type | Meaning |
|---|---|---|
| `id` | bigint, primary key | |
| `video_id` | text, not null | |
| `fetched_at` | timestamptz, not null | |
| `views_at_fetch` | bigint, null | The sum of `yt_daily.views` stored for the video when the curve was fetched. |
| `points` | jsonb, not null | The curve, 100 entries: `[[elapsed_ratio, audience_watch_ratio, relative_retention], ...]`. |

## Sidecar files and Walker's prune

The sidecar file `<stem>.yaml` beside a run's video or Short mirrors one channel's row. Walker may rely on this rule
to prune a run folder that holds sidecar files: a sidecar file `<stem>.yaml` beside a run's video or Short is held in
the store when `yt_video` has a row for that run and Short (any channel) whose `video_id` equals the file's and
whose `sidecar` equals the file as MetaTube stores it: `sidecar_json(load_sidecar(file)) == yt_video.sidecar`. That
is the file read as YAML with each date or timestamp written as ISO 8601 text, its UTC offset kept as written
(`2026-12-11T10:00:00Z` stays `2026-12-11T10:00:00+00:00`, a bare date stays `2026-12-11`), and compared as JSON.

## `metatube.yaml` in store mode

A Walker source's `metatube.yaml` is MetaTube's export of the store, for people and for git; a reader of the store
does not need it. The rules a reader of the file may rely on:

- It is generated: its first line is `# Generated by metatube-helper store export from the shared store; change it
  through MetaTube, not by hand.` MetaTube replaces a `metatube.yaml` without that line only through `store import
  --execute`: before a source is imported, no store-mode command rewrites it (each reports `export_error`).
- `store import` is all or nothing: one conflict (a record that differs from the store, a video id held elsewhere,
  or a sidecar file that fails MetaTube's lint) and nothing is inserted or exported. A sidecar that fails lint
  blocks the import until it is fixed.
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

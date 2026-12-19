# ytstudio-cli contract (pinned 0.5.0)

Verified against the installed ytstudio-cli 0.5.0 from PyPI (diffed against the 0.4.2 wheel: the
commands below are unchanged; 0.5.0 adds `profile brand`, `videos captions` and `videos transcript`,
and drops duplicate entries across pages in `videos list` and `playlists items`). Re-verify everything
here before bumping the pin, against the released package, not the GitHub main branch.

## Install and auth

- `uv tool install ytstudio-cli==0.5.0` (Python >= 3.12). Works on Windows.
- `ytstudio init --client-secrets <path>` copies the OAuth client to
  `~/.config/ytstudio-cli/client_secrets.json`. MetaTube only checks that this file exists.
- `ytstudio login` runs a local OAuth server on port 9876 and opens the browser (one consent).
  `--headless` prints a URL and asks for the failed 127.0.0.1 redirect URL instead.
- Scopes: `youtube.readonly`, `youtube.force-ssl` (covers uploads and updates), YouTube Analytics
  read scopes.
- Profiles: one per channel. `YTSTUDIO_PROFILE=<name>` overrides the active profile per command.
- **`ytstudio status` exits 0 even when not authenticated or expired.** Don't use it as an auth
  check. Use `ytstudio videos list -n 1 -o json`, which exits 1 ("Session expired or revoked ...
  Run ytstudio login") on an expired token. The helper's `auth-check` does this.

## Reading

- `ytstudio videos list -n N -o json` returns `{"videos": [{id, title, description,
  published_at, privacy, tags, category_id, ...}], "next_page_token", "total_results"}`
  (1 unit). It lists the channel's uploads playlist, including private videos.
- `ytstudio videos categories` lists category ids.
- `ytstudio videos show -o json -- <id>` prints one video; "Video not found: <id>" and exit 1 when
  it was deleted.
- 0.5.0 has `profile brand show|set|edit` (a `brand.md` per ytstudio profile). MetaTube doesn't use it:
  it keeps its own optional `brand.md` next to its config.

## Updating (phase 1)

- `ytstudio videos update <id> [--title T] [--description D] [--tags "a,b,c"] [--execute]`
- Dry run by default. **Only title, description and tags**, not category, language, privacy or
  made-for-kids. Tags are split on commas, so a tag may not contain one. About 50 units.

## Uploading (phase 2)

- `ytstudio videos upload <file|folder> [--execute] [--max N]`. Dry run by default.
- Videos: `.mp4 .mov .mkv .webm`. Sidecar: same basename `.yaml` (required). Thumbnail: same
  basename `.jpg`/`.png` up to 2 MB; near-miss extensions (`.jpeg`, `.webp`, ...) fail fast.
- A folder fails as a whole if any video lacks a sidecar or any sidecar lacks a video. The helper
  then uploads file by file.
- After each success it writes `video_id` and `uploaded_at` into the sidecar; re-runs skip those.
  If the write-back fails it prints the id (`ok <file> -> https://youtu.be/<id>`) so it can be
  added by hand.
- On `quotaExceeded` it stops cleanly and exits non-zero. About 1600 units per upload.
- Sidecars are read with `Path.read_text()` (no explicit encoding), so the helper sets
  `PYTHONUTF8=1` to make UTF-8 descriptions work on Windows.
- Uploads from a Cloud project that hasn't passed the YouTube API compliance audit are locked
  private.

## Playlists

Verified against the installed 0.5.0 (`ytstudio playlists <cmd> --help` and the package source).
Helper subcommands: `playlist-draft`, `playlist`, `playlist-adopt` (series only). `playlist` stops
when the channel already has a playlist with the same title; `playlist --create-new` (after the owner
says it's a different one) creates this series' own playlist anyway.

- `ytstudio playlists list -n N -o json` returns `{"playlists": [{id, title, description,
  published_at, item_count, privacy, default_language, localizations}], "next_page_token",
  "total_results"}`. `-n` defaults to 50 and pages internally. The helper passes `-n 5000` and fails closed (stops with
  an error) if `next_page_token` is still set, so a duplicate title can't hide on a later page.
- `ytstudio playlists items -o json -n N -- <playlist_id>` returns `{"items": [{id, video_id, title,
  position, added_at, note}], "next_page_token", "total_results"}`, in playlist order (`position`
  is 0-based). `id` is the playlist item id, not the video id. The helper passes `-n 5000` and
  fails closed if `next_page_token` is still set (positions and adopt flags need the full list).
- `ytstudio playlists create --title T [--description D] [--privacy private|public|unlisted]
  [--language L] [--execute]`. Dry run by default (a preview table, no API call). **Default
  privacy is `private`**, so the helper always passes `--privacy`. On success it prints
  `✓ Created: <title> (<id>)` through rich, **no JSON**. With stdout captured, rich wraps at 80
  columns, so a long title puts `(<id>)` on its own line; the helper's parser allows that. If
  YouTube returns no id it prints `(unknown)`, which the helper treats as a failure. About 50 units.
- `ytstudio playlists add <playlist_id> --video <id> [--position N] [--execute]`. `--video` is
  repeatable (the helper adds one video per call). Even a dry run calls the API: it first refuses
  the channel's uploads playlist (exit 1). Prints `Added i/n <id>`, `Not found <id>` or
  `Failed <id>: ...` per video and then `Done: N added, M failed`, and **exits 0 even when some
  failed**. So the helper re-reads `items` afterwards and only records videos that are really
  there. `quotaExceeded` and an expired session exit non-zero. About 50 units per video.
- Playlist ids may start with `-`: the helper passes `-- <playlist_id>` after the options, as for
  video ids. A `--video` value starting with `-` is taken as the option's value (checked with click).

## The Shorts playlist (0.5.0)

`metatube.yaml` may hold `shorts_playlist` (same fields as `playlist`: `title`, `description`, `privacy`, `id`,
`added`). Top-level keys the helper does not know are kept when it saves the file.

- `playlist-draft SOURCE --shorts [--from DRAFT]`: records the Shorts playlist; without `--from`, the text derived
  from the series playlist (`<title> · Shorts`). Errors: `draft the series playlist first`; a title equal to the
  series playlist's. Without `--shorts`, `--from` is required.
- `playlist SOURCE --shorts [--execute] [--create-new]`: as `playlist`, on the live Shorts (a sidecar and a
  `video_id`, in episode order then Short number), keyed `<episode>#short<n>`; each add carries `short_number`.
  Errors: `no Shorts playlist draft; run playlist-draft --shorts`; `create the series playlist first`; video ids
  that disagree. With no live Short: `{"adds": [], "create": null}`, exit 0. For both playlists the dry run's
  `create` carries `title`, `description` and `privacy` beside `argv`.
- With `--execute` (either playlist), a video already in the playlist but not in `added` (an add that timed out
  but went through, or one added by hand) is recorded in `added`, so it is not pending for ever.
- `playlist-adopt SOURCE PLAYLIST_ID --shorts [--confirm]`: as `playlist-adopt`, on the Shorts playlist. Either
  form refuses the other playlist's id.
- `walker-status` adds `shorts_playlist` (record or null), `shorts_playlist_suggested` (`{title, description,
  privacy}` or null) and `shorts_playlist_pending` (`[{key, short_number, video_id}]`: the live Shorts the Shorts
  playlist does not hold, over every episode; empty means complete).
- `quota` adds `shorts_playlist_creates` and `shorts_playlist_adds` (update mode only), counted in
  `estimated_units`.

## Languages (0.6.0)

Walker (since its languages change) renders a cut per language: `video/<lang>/<run id>/` beside the old flat
`video/<run id>/`, which is English and never moved. The folder's name is the language (`en`, `hi`, `zh`; `hi` is
Hinglish, filed under Hindi; `zh` is Simplified Chinese, whose YouTube code is `zh-Hans`: since 0.6.1 the playlist
commands send `--language zh-Hans` and `write-sidecar` expects `zh-Hans` in a `video/zh/` sidecar). Walker names another language's cut `<stem>-<lang>.mp4` (its `.srt`, `.yaml` and Shorts
`<stem>-<lang>-short.mp4`, `-short-2` ... follow); the helper takes that name first in a `video/<lang>/<run>/` folder
and accepts the plain `<stem>.mp4` there (renders made before the suffix). English is always `<stem>`. Run ids are
unique across languages. A
two-letter folder holding run folders is a language, never a run. The languages of a source are `en`, then
`project.languages` and any language folder found under an episode's `video/`.

- `walker-status SOURCE`: `episodes`, `playlist` and the `shorts_playlist*` fields are English, exactly as before
  (an English run is the newest of the flat and the `en/` runs). With another language, one key is added:
  `languages: {<lang>: {episodes, playlist, shorts_playlist, shorts_playlist_suggested, shorts_playlist_pending}}`,
  each `episodes[]` entry shaped as English's (`key`, `status`, `run`, `shorts`, `video_id`, `notes`, ...), its
  paths in `video/<lang>/`. English-only sources have no `languages` key. Example, abridged:

  ```json
  {"kind": "series", "episodes": [{"key": "ep1", "status": "live", "run": {"run_id": "20261126-155125", ...}}],
   "playlist": {"id": "PLE3dxEjWKdh0", ...},
   "languages": {"hi": {"episodes": [{"key": "ep1", "status": "ready",
                                      "run": {"run_id": "20261130-072935",
                                              "video": ".../ep1/video/hi/20261130-072935/<stem>.mp4", ...}}],
                        "playlist": null, "shorts_playlist": null, ...}}}
  ```

  A consumer keyed on `episodes[].key` (Walker Studio) stays correct for English; to adopt the other languages it
  reads `languages.<lang>.episodes` and keys its items by `(key, lang)`.
- `--lang LANG` (default `en`, two lowercase letters) on `match`, `quota`, `walker-sync`, `playlist-draft`,
  `playlist` and `playlist-adopt`: the command works on that language's runs and records. Without it, English, as
  before.
- `metatube.yaml`: English stays at the top level (`episodes`, `playlist`, `shorts_playlist`); another language's
  records go under `languages.<lang>` with the same fields. `repo` is shared. Helpers before 0.6.0 keep the
  `languages` key untouched (unknown top-level keys are kept).
- Playlists: one per language (and a Shorts playlist per language). `playlist --lang hi` creates with
  `--language hi`; English keeps `defaults.default_language`.
- `set-video-id --source` refuses an id any cut of any language holds (`ep1 [hi]` names a Hinglish one).
- `write-sidecar` warns when a sidecar in `video/<lang>/...` (not `en`) has `default_language` or
  `default_audio_language` other than `<lang>`.
- Notes: an English episode's screenplay is `en/<episode>/screenplay.md` when Walker moved it there, else
  `<episode>/screenplay.md`; another language's are `<lang>/<episode>/screenplay.md` and `<lang>/titles.yaml`.
- `series.yaml` episodes may be `{folder, title}` mappings (as Walker allows): the key is `folder`.

## The shared store (0.7.0)

In store mode (Walker's `config.yaml` has `store:`; see `docs/reference/store-schema.md`) MetaTube calls ytstudio as
above for every write to YouTube, plus three reads:

- **The channel id.** `ytstudio status` prints only the channel's title (and exits 0 when logged out), so it cannot
  say which channel a profile is logged in to. The helper runs `yt_channel.py` under ytstudio's own Python (found
  through `uv tool dir`), with `YTSTUDIO_PROFILE` set: it calls `channels().list(part="id,snippet", mine=True)`
  through `ytstudio.services` and prints `{"channel_id", "title"}`. MetaTube never opens ytstudio's token or
  client-secret files. `auth-check` adds `channel_id` and `channel_title` (or `channel_error`).
- **Daily numbers and traffic sources.** `ytstudio analytics query -m <metrics> -d day|insightTrafficSourceType
  -f video==<id> -s YYYY-MM-DD -e YYYY-MM-DD -o json --raw`, with the metrics
  `views,engagedViews,estimatedMinutesWatched,averageViewDuration,averageViewPercentage,likes,shares,comments,
  subscribersGained` for days and `views` for traffic. `-o json` prints a list of records keyed by column name
  (`day`, `insightTrafficSourceType`, then the metrics); `--raw` keeps numbers unformatted. An id starting with `-`
  is safe inside `video==<id>`. Any text after the JSON (an "Update available" notice) is ignored.
- **The retention curve.** `ytstudio analytics query` has no `elapsedVideoTimeRatio` dimension, so the helper runs
  `yt_analytics.py retention --start D --end D -- <id>` under ytstudio's Python: `get_analytics_service().reports()
  .query(ids="channel==MINE", metrics="audienceWatchRatio,relativeRetentionPerformance",
  dimensions="elapsedVideoTimeRatio", filters="video==<id>", ...)`. It prints `{"points": [[ratio, audience_watch_ratio,
  relative_retention], ...]}` (100 points; `[]` when YouTube has no curve yet), or `{"error", "scope": true}` when
  the login lacks the YouTube Analytics scope (the user runs `ytstudio login` again).
- `ytstudio videos show -o json -- <id>`'s `published_at` fills a row's publish time when its sidecar has no
  `uploaded_at`.
- **Cost of `analytics fetch`.** Per video: two `analytics query` calls and one retention call (YouTube Analytics
  API, not counted in the Data API's 10,000 units), but each `analytics query` also makes ytstudio call
  `channels.list` on the Data API (1 unit each), and a row with no publish time costs one `videos show` (1 unit),
  once. So about 2-3 Data API units per video, plus 1 unit per command for the profile's channel (`yt_channel.py`).

## Walker's words (2.1.0)

Design: `docs/superpowers/specs/2026-12-19-walker-publish-design.md`. Walker's side is its hidden command `walker
publish --json` (Walker 2.7.0 or later). Store mode only: in file mode the commands are as in 0.6.1, and a usable
`walker` that has words only adds the warning `Walker has words for this run; MetaTube 2.1 uses them only with the
shared store`. File mode's `walker-status` payload is unchanged.

**Which `walker`.** The first `walker` on the PATH; `walker --version` must print `walker, version X.Y.Z` with X.Y.Z
at least 2.7.0 (asked once per helper process, 30 s). An answer without the keys `words`, `store` and `problems_by`
counts as an older Walker. Not usable: `walker: {"usable": false, "version": null, "note": "walker is not on the
PATH"}` (or the version, or what it said). There is no setting to pick another executable.

**What MetaTube runs.** `walker publish REPO --walker EPISODE_FOLDER --lang L --run RUN --json`, no shell, UTF-8.
`EPISODE_FOLDER` is `SOURCE/<episode>` (a series) or `SOURCE` (a single walker), `SOURCE` being the command's
`--source`. `REPO` is the repo holding `SOURCE` when its folder name is the subject, else an empty stand-in
`<METATUBE_CACHE>/walker-repo/<subject>/` (Walker reads only its name). One call per (episode folder, lang, run) per
process. Timeout: `walker_timeout` in MetaTube's config (`config set walker_timeout N`, seconds, default 180); a
timeout kills the process tree and refuses. Any non-zero exit refuses, quoting stderr's last 20 lines.

**The answer.** Read: `run`, `lang` (both must be what was asked), `cut{rel, sha256}`, `video{title, description,
tags}`, `shorts[{number, rel, title, description, tags}]`, `playlist{title, description}`, `approved{words, final,
shorts}` (`approved.shorts` is `final`'s first name), `problems`, `warnings`, `words`, `store{configured, read}` and
`problems_by{run, video, playlist, shorts{"<N>"}}`. Unknown keys are ignored; a known key of the wrong type refuses.

| `words` | Meaning | Path |
|---|---|---|
| `ok` | Walker has words for the run (its `publish.yaml`) | Walker's words (store mode) |
| `none` | Walker has no words for the run (no `publish.yaml`: an older episode) | MetaTube's own path, as before (also an older episode of a gated series) |
| `unreadable` | Walker has words but cannot read them (`publish.yaml` is malformed) | refused: `Walker's words cannot be read (<words>): <problems>` |
| `store_unread` | Walker could not read the shared store, so it cannot say whether there are words | refused, as `unreadable` |
| `unsaved` | Walker has words not yet saved to the store: run `walker save` on the machine that wrote them | refused, as `unreadable` |

Store mode also refuses unless `store.configured` and `store.read` (`Walker could not read the shared store: walker
store status says why`). Not usable, and the run's `publish` document is in the store: refused (`this run has
Walker's publishing record: install Walker >= 2.7.0 on this machine`). A usable `walker` and no `--source`: refused
(`pass --source SOURCE (the Walker source folder): MetaTube asks Walker for this run's words`).

**Refusals** exit 1 with `{"error": "Walker's words for <episode> <lang> run <run>: <why>", "walker": {usable,
version, note, words, approved, problems, warnings}}`. One item (the episode's cut, or one Short) is refused at a
time, never sent in part. Problems are scoped by `problems_by`: `run` blocks every item, `video` the cut,
`shorts["N"]` Short N, `playlist` only `playlist-draft --walker`. The reasons:

- `not publishable: <problem>` (one line per problem); for the playlist `the playlist's words are not ready: <problem>`.
- `the words (publish/<lang>) are not approved: approve them in Walker Studio`.
- `this run is not the approved final (final/<lang>): approve it in Walker Studio`; for a Short `the Shorts are
  approved with the final (final/<lang>), which is not approved`.
- `the cut <rel> does not match Walker's record: walker fetch --run <run>, then try again` (no cut, or its sha256
  differs from `cut.sha256`).
- `Walker has no words for the video` / `Walker has no words for Short N`.
- `MetaTube's lint: <error>: fix publish.yaml in Walker` (a Short: `fix Short N's words in Walker`; `--publish-at`:
  `fix --publish-at`); several errors: `failed MetaTube's lint:` and one line each.
- `walker publish refused:` / `was aborted:` / `failed (exit N):` with stderr; `walker publish hit a bug; its
  traceback is in Walker's log:`; `walker publish did not answer in N s`; `walker publish --json: its output is not
  one JSON object`; `walker publish --json: \`<key>\` is not <type>`.
- `--source is series X; this video is series Y`, `episode E is not one of series X's episodes (...)`, `--source
  <path> does not exist on this machine`, `<folder> does not exist on this machine: Walker needs the walker folder
  checked out here`.
- `this video is published with Walker's words; Walker gave none (<why>)`: a row marked `walker` never falls back
  to MetaTube's words.

**`upload RUN_FOLDER --source SOURCE [--privacy private|unlisted|public] [--publish-at T] [--execute]`.** With
Walker's words: the payload has `words_from: "walker"`, `cut: {rel, sha256, here}`, `sidecar` (Walker's title,
description and tags; privacy, category and made-for-kids from the draft row, else `config show`'s defaults;
languages from the run's language; `--privacy` and `--publish-at` override and are kept in the row's record of what
was sent), `replaced_draft` (true when a MetaTube draft row is replaced), `walker`, `staged: true`, and, in a dry
run, `would_download: {rel, blob_key, bytes}` when the cut is not on this machine, and `possible_duplicates`. The cut
is always staged in a temporary folder (with the plain cut's `.jpg` or `.png` beside it; else a `no thumbnail`
warning). `--execute` writes the row (`words = 'walker'`) before the upload. On MetaTube's path, `--privacy` and
`--publish-at` only warn (`--privacy and --publish-at apply only to Walker's words; this upload sends the row's`)
and `walker` carries Walker's `problems` as `hint`.

**`update SIDECAR --source SOURCE [--adopt-walker-words] [--resend] [--execute]`.**

- A row marked `metatube`, no flag: as 2.0.0, plus `walker` and, when Walker has words for the item,
  `walker_words_available: true` and `hint: "update SIDECAR --source SOURCE --adopt-walker-words"`. Walker is never
  needed here: a Walker failure only adds the warning `Walker not consulted: <why>`.
- A row marked `walker`, or `--adopt-walker-words`: Walker's words, refused as above (without words to adopt:
  `nothing to adopt: <why>`). The payload has `words_from: "walker"`, `adopt`, `executed`, `walker` and `warnings`.
  Nothing differs from what was last sent: `unchanged: true` and `video_id`, no ytstudio call, exit 0. Else
  (something differs, last sent is unknown, `--resend`, or an adoption) all three fields are sent, and the payload
  adds ytstudio's `argv`, `returncode`, `stdout`, `stderr`, `last_sent` (or `"unknown"`), `new`, `differs` (the
  field names) and `row` (the row's title, description and tags). `--execute` and ytstudio exit 0: one transaction
  writes the row, marks it `walker` and records what was sent (`recorded: true`). If that transaction fails: an
  adoption exits 1 with `recorded: false` and an `error` naming the command to run again; otherwise `recorded:
  false` and a warning.
- What was last sent: the newest `applied` revision, else the `posted` revision of a video MetaTube uploaded, else
  unknown (a `cutover` revision, or a video uploaded by hand in Studio).
- `--adopt-walker-words` in file mode: `--adopt-walker-words needs the shared store: Walker's words are published
  only from it`.

**`set-video-id SIDECAR REF --source SOURCE`.** When Walker has words for the item and the key has no row, or only a
draft, the row is written from them (`words = 'walker'`) in the same transaction as the id (a refused id leaves the
draft as it was; the mirror file, when there is one, is rewritten from the row); the payload adds `words_from:
"walker"` and `walker`. Approval is not checked (recording an id sends nothing): a warning `Walker's words are
recorded, not sent; the next update refuses: <why>` says what the next `update` would refuse. When Walker has words
for the run but none for the item (a Short it reports a problem for), refused with Walker's reason; never recorded on
MetaTube's draft. A live row is left as it is.

**`write-sidecar`** on a row marked `walker`: `this video publishes Walker's words; change them in Walker's
publish.yaml` (the store's trigger `publication_walker_words` refuses the change).

**`playlist-draft SOURCE --walker [--lang L]`** (store mode; not with `--from` or `--shorts`): records the series
playlist's title and description from Walker's `playlist`, asked of the first episode with a rendered run, and
privacy from `defaults.privacy`. Payload: `playlist`, `written`, `words_from: "walker"`, `walker`. A created
playlist keeps its id and the videos added.

**`walker-status SOURCE`** in store mode adds a top-level `walker: {usable, version, note}` and, on each episode's
`run` and each entry of its `shorts`:

- `words_from`: `walker` (the row publishes Walker's words, or it is not live and Walker has words for it),
  `metatube` (the row is live on MetaTube's words, or Walker has none for the run) or `unknown` (Walker could not be
  asked, or refused, or has words for the run but none for this item, e.g. a Short it reports a problem for; its
  `walker` block then carries `refusal`, the reason: never draft it).
- `walker_words_available`: Walker has words for the item now.
- `walker_sent`: `true` when the row publishes Walker's words and they are what was last sent; `false` when not yet
  sent, or Walker's words changed since; `null` when unknown (the row is not Walker's, or Walker gave no words).
- `walker`: `{cut, approved, problems, warnings, words}` (`cut` is `{rel, sha256}` for the episode, `{rel}` for a
  Short; `problems` scoped to the item; `words` the item's title, description and tags), or `{note}` when Walker
  could not be asked.

**Schema.** 2.1.0 needs the store's `metatube` schema at version 4 (`publication.words` and its trigger; compat stays
2): run `metatube-helper store migrate` once per store. MetaTube 2.0.0 keeps working on a version 4 store, but update
every computer to 2.1.0 before the first publish with Walker's words. The trigger also refuses a post id on a row of
Walker's words outside MetaTube's Walker path (`a draft of Walker's words takes video <id> only from MetaTube 2.1.0 or
later, which uploads Walker's cut`), so a 2.0.0 machine never uploads the plain cut for it.

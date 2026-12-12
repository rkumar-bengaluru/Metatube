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

# MetaTube: publishing Walker's words through `walker publish --json`

Date: 2026-12-19. Status: revised after the architect's review and the maintainer's decisions (section 13).
Version: MetaTube 2.1.0. Walker's side is Walker 2.7.0's
`docs/design/specs/2026-12-18-publish-metadata-design.md` (branch `feat/publish-metadata`): its sections 4 (the cut),
5 (the files), 7 (the `walker publish --json` contract), 9 (MetaTube) and 11 (videos already live). This spec is step
3 of its section 14.

## 1. Why

From Walker 2.7.0, Walker owns a video's words. It drafts the title, description, tags and chapter names before the
render, a person approves them at a gate, and the Shorts' words are approved with the final gate. A hidden command,
`walker publish --json`, joins them on a machine with the store: the cut to upload, the words, the playlist's
words, what a person approved and what is wrong (on a machine that has the walker source checked out).

Today MetaTube's skill drafts the words itself, in a chat, after the render. For a Walker 2.7.0 run that is now a
second, unreviewed source of truth. MetaTube's job for such a run is to publish: upload the cut, send the words,
record what it sent.

MetaTube is a public repo and must keep working on its own. Walker is one of its sources, not a requirement.

## 2. Goals, non-goals, anti-goals

Goals:

- Three sources, told apart per run, with no setting to flip:
  1. **A plain folder of videos**: unchanged.
  2. **A Walker run with Walker's words**: the `walker` on the PATH is 2.7.0 or later (with the keys `words`,
     `store` and `problems_by`) and `walker publish --json` says `words: "ok"`. `upload` and `update` use it. The
     skill drafts nothing for that run.
  3. **A Walker run without Walker's words**: Walker read everything it needed and says `words: "none"` (no
     `publish.yaml`; an older episode, also in a gated series). Today's path: MetaTube's own drafts, passing on
     Walker's hint. Without a usable `walker`, today's path too, **except** in store mode for a run whose `publish`
     document is in the store: that run was made for Walker's words, and MetaTube refuses ("install Walker >=
     2.7.0").
- `upload` sends Walker's cut (`cut.rel`, checked against `cut.sha256`), from this machine or from the store, as
  `stage_upload` does today.
- The publication row records what was sent. `update` calls YouTube only when something differs from what was
  last sent, and then sends all three fields.
- Videos already live keep MetaTube's words until the maintainer adopts Walker's, one video at a time, with an
  explicit flag.
- Playlist title and description come from Walker's `playlist` when it has one.

Non-goals:

- Uploading Shorts. MetaTube does not upload Shorts today; it updates them. That stays.
- Walker's words in file mode (no `store:`). See section 9 and open question 1.
- Writing Walker's files. MetaTube never writes `publish.yaml` or any other Walker file.
- Thumbnails, analytics, channels: unchanged.

Anti-goals (a failure even if it works):

- Words reaching YouTube that a person did not approve in a gated series.
- A live video's words replaced by Walker's without the maintainer asking, for that video.
- A run that has Walker's words being published with MetaTube's drafts because something failed quietly (Walker
  timed out, crashed, or was missing on one machine).
- MetaTube parsing Walker's authored files. It reads only the JSON.
- MetaTube becoming unusable without Walker.

## 3. Approaches considered

1. **`upload` and `update` ask Walker at the moment they send** (chosen). Each call runs `walker publish --json` for
   its one run, checks the answer, builds the sidecar from it plus MetaTube's settings, writes the row and sends.
   Approval is checked at send time, so an approval revoked a minute ago counts.
2. **A separate `walker-words` command that copies Walker's words into MetaTube's rows**, then today's `upload` and
   `update` run unchanged. Less change to the send code, but the copy can go stale between the two steps, and a
   gate checked at copy time is not checked at send time. Ruled out.
3. **The skill reads `walker publish --json` and writes sidecars with `write-sidecar`.** Keeps the helper unchanged,
   but every publish again needs an AI session, which is what Walker 2.7.0 set out to remove. Ruled out.
4. **Make MetaTube private and Walker-only.** The maintainer ruled it out: MetaTube stays public and standalone.

## 4. Finding the run and asking Walker

### 4.1 Which `walker`

- `shutil.which("walker")`. Not found: source 3, and every payload that would have used it says
  `"walker": {"usable": false, "note": "walker is not on the PATH"}`.
- `walker --version` prints `walker, version X.Y.Z`, perhaps with a suffix (`2.7.1rc1`, `2.7.0+g1a2b`,
  `2.8.0.dev3`): X.Y.Z is compared, and a pre-release of exactly 2.7.0 (`2.7.0rc1`) counts as below it. Below 2.7.0,
  or unreadable: not usable, with the version in the note. Asked once per helper process, 30 s timeout. An answer to `publish --json` without the keys `words`,
  `store` and `problems_by` is treated as an older Walker (a 2.7.0 build from before they were added).
- Not usable means source 3, except in store mode for a run whose `publish` run document is in the store
  (`walker_read.has_publish_doc`): refuse, "this run has Walker's publishing record: install Walker >= 2.7.0 on this
  machine". MetaTube never drafts for such a run.
- No new setting picks another executable. The tests put a fake `walker` first on the PATH.

### 4.2 What to pass

`walker publish REPO --walker EPISODE_FOLDER --lang L --run RUN --json`, always with `--run`. MetaTube already knows
all four from the path it is given:

- The key (`subject`, `series`, `episode`, `lang`, `run_id`, `short_number`) comes from the sidecar path (`update`,
  `set-video-id`) or the run folder (`upload`), through `store/keys.py`, as store mode matches runs to episodes
  today. Nothing new to match.
- `EPISODE_FOLDER` is `SOURCE/<episode>` for a series and `SOURCE` for a single walker. `SOURCE` is the command's
  `--source`. Its `series.yaml` name must equal the key's `series`, and the episode must be one of its episodes;
  otherwise the helper refuses (`--source is series X; this video is series Y`). The folder must exist on this
  machine (Walker requires it): publishing from a machine means having the walker source checked out there.
- `REPO`: Walker reads only its folder name (the subject: `~/.walker/<name>/`); Walker documents this as part of
  the contract. MetaTube passes the real repo when `SOURCE` is inside it (`<repo>/.walker/...`) and its name is the
  key's subject exactly (in the same case, on Windows too: Walker would read another case as another subject).
  Otherwise (a series kept under Walker's `examples/`) it
  passes a stand-in: an empty folder `<METATUBE_CACHE>/walker-repo/<subject>/`. This
  removes, for this flow, the Windows trouble where store-mode commands could find the repo name only from a path
  inside the repo (a known Windows fact: `match` needs the repo's path).

Without `--source`, in store mode, with a usable `walker`: refuse, "pass --source SOURCE (the Walker source folder):
MetaTube asks Walker for this run's words". The skill always passes it already; refusing is safer than guessing
which words to send.

### 4.3 Running it

- `subprocess.run` with a list of arguments, no shell, `capture_output`, `encoding="utf-8"`, `errors="replace"`, and
  the environment passed on with `PYTHONIOENCODING=utf-8` added (Walker prints JSON with `ensure_ascii=False`; a
  Windows console code page must not break it). `PYTHONSAFEPATH=1`, which the maintainer sets for the helper on
  Windows, is passed on and is harmless to an installed entry point.
- Timeout: `walker_timeout` in MetaTube's config, default 180 s (the store's first open over Azure takes tens of
  seconds). A timeout refuses (`walker publish did not answer in 180 s`), never falls back. The child is started
  with `Popen` and, on timeout, killed with its tree: `taskkill /F /T /PID <pid>` on Windows (the `walker.exe` shim
  starts a Python child that `kill()` alone leaves running), `kill()` elsewhere.
- Exit codes (Walker's `main`): 0 with JSON on stdout; 1 aborted; 2 a `WalkerError` (an unknown `--run` among
  them) or a usage error, its message on stderr; 3 a Walker bug, with a log path on stderr. Any non-zero exit
  refuses, quoting stderr's last 20 lines. Output that is not one JSON object refuses.
- Results are cached per process by `(episode folder, lang, run)`, so `walker-status` asks once per run.

### 4.4 Reading the answer

The contract is Walker's section 7: `run`, `lang`, `cut{rel, sha256}` (or null), `video{title, description, tags}`
(may be absent), `shorts[{number, rel, title, description, tags}]`, `playlist{title, description}` (may be absent),
`approved{words, final, shorts}` (each true, false or null), `problems[]`, `warnings[]`, and three keys Walker adds
before 2.7.0 is tagged:

- `words`: `"ok"` (the video's words are there), `"none"` (no `publish.yaml` for this language), `"unreadable"`
  (it is there but cannot be parsed) or `"store_unread"` (it may be in the store's record, which was not read).
- `store`: `{"configured": bool, "read": bool}`.
- `problems_by`: `{"run": [...], "video": [...], "playlist": [...], "shorts": {"<N>": [...]}}`; every `problems`
  entry is in exactly one bucket.

Keys may be added; MetaTube ignores keys it does not know. A known key with the wrong type refuses ("walker publish
--json: `video.tags` is not a list of text"). `approved.final` is read, falling back to `approved.shorts` (its first
name). `run` and `lang` must equal what was asked; otherwise refuse.

Which path, from the answer:

| Answer | Store mode | File mode |
|---|---|---|
| `store.configured` false or `store.read` false | refuse: "Walker could not read the shared store" | (no store) go on |
| `words: "ok"` | Walker's words | warn, today's path (section 9) |
| `words: "none"` | today's path, with Walker's hint (also in a gated series: older episodes) | today's path |
| `words: "unreadable"` or `"store_unread"` | refuse, quoting the problems | refuse |

So `approved` values of `null` count as "not gated" only when Walker read the store.

## 5. Refusals

MetaTube refuses one item (the episode's cut, or one Short) and says why. It never sends part of an item. Warnings
never block; they are passed on in the payload's `walker.warnings`.

Problems are scoped by `problems_by`: `run` blocks everything; `video` blocks the episode's cut; `playlist` blocks
only `playlist-draft --walker`; `shorts["N"]` blocks Short N. Only if `problems_by` is absent (it should not be,
since its absence makes Walker "older") the fallback is the text rule: a problem starting `Short N`
(`^Short (\d+)\b`) is that Short's, every other one is the run's.

| Item | Refused when | Message (prefix `Walker's words for <episode> <lang> run <run>: `) |
|---|---|---|
| any | `walker` exited non-zero, timed out, or printed no JSON | `walker publish failed: <stderr tail>` / `did not answer in N s` / `printed no JSON` |
| any | store mode and not (`store.configured` and `store.read`) | `Walker could not read the shared store: walker store status says why` |
| any | `words` is `unreadable` or `store_unread` | `Walker's words cannot be read (<words>): <problems>` |
| any | store mode, no usable `walker`, the run's `publish` document is in the store | `this run has Walker's publishing record: install Walker >= 2.7.0 on this machine` |
| video | a `run` or `video` problem | `not publishable: <problem>` (one line per problem) |
| video | `approved.words` is false | `the words (publish/<lang>) are not approved: approve them in Walker Studio` |
| video | `approved.final` is false | `this run is not the approved final (final/<lang>): approve it in Walker Studio` |
| video | `cut` is null, or the file's sha256 is not `cut.sha256` | `the cut <rel> does not match Walker's record: walker fetch --run <run>, then try again` |
| video | MetaTube's lint finds an error in the built sidecar | `MetaTube's lint: <error>: fix publish.yaml in Walker` |
| Short N | a `run` problem, or one in `shorts["N"]` | as for the video |
| playlist | a `run` or `playlist` problem, or no `playlist` key | `the playlist's words are not ready: <problem>` |
| Short N | `approved.final` is false | `the Shorts are approved with the final (final/<lang>), which is not approved` |
| Short N | no entry for N in `shorts` | `Walker has no words for Short N` |

`null` approvals mean "not gated" and pass, but only once the store check above passed (store mode) or there is no
store (file mode). Walker also turns "gates could not be read" into false plus a problem, so unknown is never
ungated.

Refusals exit 1 with `{"error": ..., "walker": {...}}`, the `walker` block holding `problems`, `warnings` and
`approved` as Walker gave them.

## 6. Upload (episode cut, store mode)

`upload RUN_FOLDER --source SOURCE [--execute] [--privacy P] [--publish-at T]`:

1. The key from the run folder. A row with a post id: skipped as live, as today.
2. Ask Walker (section 4) and choose the path by section 4.4's table. Source 3: today's code, unchanged, with
   `walker` (the note, or Walker's `problems` as the hint) in the payload.
3. Refusals (section 5) for the video.
4. Build the sidecar: Walker's `title`, `description`, `tags`; `privacy`, `category_id`, `made_for_kids` from the
   draft row when there is one, else `config show`'s defaults; `default_language` and `default_audio_language` from
   the key's language (`youtube_language`); `publish_at` from the draft row. `--privacy` and `--publish-at` override
   for this upload. MetaTube's lint runs on it.
5. A MetaTube draft row (no post id) is not live: its words are replaced, and the payload says
   `"replaced_draft": true`.
6. Stage the cut into a temporary folder: this machine's file at `<run folder>/<cut.rel without "video/">` when it is
   there, hashed against `cut.sha256`; else the stored file with `rel_path == cut.rel`, whose recorded sha256 must
   equal `cut.sha256`, downloaded (the download checks it again). The plain cut's thumbnail (`<stem>.jpg` or `.png`)
   is copied beside it. Always staged, never in place: the cut may sit in `cinematic/` or `presenter/`, where a
   sidecar must not be written.
7. Dry run: the sidecar, the cut, `would_download` or ytstudio's own dry run, the approvals and warnings, and
   `possible_duplicates`, as today.
8. `--execute`: the existing lock, re-read and upload code. The row is written first (`words = 'walker'`, status
   draft); the new id is recorded as today, which writes the `posted` revision holding exactly what was sent.

## 7. Update (episode or Short, store mode)

`update SIDECAR --source SOURCE [--execute] [--adopt-walker-words] [--resend]`. `SIDECAR` names the video as today
(for a pruned run, `run.store.sidecar_path`).

1. The key from the path; the row of the profile's channel, which must hold a post id ("run match first").
2. Which words:
   - Row `words = 'walker'`: Walker's. If `walker` is not usable or has no words for it now, refuse: "this video is
     published with Walker's words; Walker gave none (<why>)". Never a quiet return to MetaTube's.
   - Row `words = 'metatube'`, no `--adopt-walker-words`: today's code, unchanged. When Walker has words for the
     item, the payload adds `"walker_words_available": true` and the hint `update SIDECAR --adopt-walker-words`.
   - Row `words = 'metatube'` with `--adopt-walker-words`: Walker's (section 8). Without Walker words: refuse,
     "nothing to adopt: <Walker's problems>".
3. Refusals (section 5) for the item.
4. **What was last sent**: the newest `applied` revision; else, when the row has `uploaded_at` (MetaTube uploaded
   it), its newest `posted` revision; else unknown. A `cutover` revision counts as unknown (it records what the row
   held, not what YouTube got), and so does a video uploaded by hand in Studio.
5. The diff decides only whether to call YouTube. Nothing differs from what was last sent: `{"unchanged": true}`,
   no ytstudio call, exit 0. Anything differs, last sent is unknown, `--resend` is given, or this is an adoption:
   all three fields are sent (title, description and tags), so YouTube ends up holding exactly Walker's words even
   if someone edited it in Studio meanwhile.
6. Dry run: last sent (or "unknown") and new, side by side, the fields that differ marked, and ytstudio's dry run.
7. `--execute`, ytstudio exit 0: one transaction, in this order: `write_metadata` (the row's words; an `edited`
   revision), `set_words('walker')` (allowed by the trigger of section 8), `record_applied` (the fields sent).
   ytstudio failed: nothing is written.

## 8. Adoption (videos already live, Walker's section 11)

A live video whose row is `words = 'metatube'` keeps MetaTube's words, whatever Walker has, until the maintainer
adopts Walker's words for that video:

- **The flag**: `update SIDECAR --source SOURCE --adopt-walker-words`. Its dry run shows the live words (last sent)
  next to Walker's, field by field. `--execute` always sends all three fields and, only once YouTube took them,
  marks the row `words = 'walker'`. From then on a plain `update` uses Walker's words.
- One video per call: an episode's cut and each Short are adopted separately.
- Nothing adopts on its own. `walker-status` lists the live videos where Walker has words but the row is MetaTube's
  (`words_from: "metatube", walker_words_available: true`); the skill offers adoption, shows the dry run, and asks.
- Keeping today's live words: MetaTube does not write Walker's files. The dry run prints the live title, description
  and tags in full, so the maintainer can copy them into Walker's `publish.yaml` first (Walker's own adoption step,
  section 11 there, may later do this from the row). The adoption then re-sends the same words with the chapters.
- There is no "un-adopt" (the maintainer: not needed). A row goes back to MetaTube's words only by a hand edit in
  the database.

The marker is a new column, `metatube.publication.words` (`'metatube'` or `'walker'`, default `'metatube'`), in
migration `0004_words.sql`: additive, schema version 4, compat stays 2 (Studio 1.1 needs compat 2 exactly and
compares the version as at-least). Every existing row is `'metatube'`, so nothing changes for a live video on
upgrade. The column cannot live in `platform_meta`: that joins back into the sidecar, and ytstudio refuses unknown
sidecar keys.

The same migration adds a `BEFORE UPDATE` trigger, `publication_walker_words`: on a row whose `words` is `'walker'`
(before or after the update), a change to `title`, `description` or `tags` is refused (`metatube: post <post_id>
publishes Walker's words; change them in Walker`) unless the transaction ran `SELECT
set_config('metatube.words_writer', 'walker', true)`. Only the Walker path sets it. This stops MetaTube 2.0.0 on
another machine, and 2.1.0's own `write-sidecar`, from overwriting Walker's words in the row. Setting the post id of
such a row needs the same setting (`metatube: a draft of Walker's words takes video <id> only from MetaTube 2.1.0 or
later, which uploads Walker's cut`): a 2.0.0 machine must not upload a leftover draft of Walker's words, which would
send the plain cut. A replacement (`status = 'removed'`, then an insert) changes no post id.

## 9. Other commands

- **`set-video-id SIDECAR REF --source SOURCE`** (a video uploaded by hand in Studio). When Walker has words for the
  item and the key has no row, or only a draft row, the row is written from Walker's words with `words = 'walker'`
  in the same transaction as the id (a refused id leaves the draft as it was). When Walker has words for the run but
  none for the item (a Short it reports a problem for), refused with Walker's reason, never recorded on MetaTube's
  draft; `walker-status` shows such an item `words_from: unknown`, with `walker.refusal`. Approval is not checked: recording an id sends nothing (a payload warning says it is
  not approved yet). No `uploaded_at` and no `applied` revision, so `walker-status` shows the item as
  `walker_sent: false` ("Walker's words not yet sent") and the next `update` sends all three fields. A row that is
  already live is unchanged (adoption is section 8).
- **`write-sidecar`** on a row with `words = 'walker'`: refused by the trigger; the helper says "this video publishes
  Walker's words; change them in Walker's publish.yaml".
- **`walker-status SOURCE`**: a top-level `walker: {usable, version, note}`, and on each episode's chosen run and
  each Short: `words_from` (`walker`, `metatube`), `walker_words_available`, `walker_sent`, and `walker: {cut,
  approved, problems, warnings}` (problems scoped to the item through `problems_by`). One `walker publish` call per
  chosen run and language.
- **`playlist-draft SOURCE --walker [--lang L]`**: the playlist's title and description from Walker's `playlist`
  (asked of the first episode with a chosen run), privacy from `defaults.privacy`, linted as today. Without a
  `playlist` key: refuse, naming Walker's problems. The Shorts playlist is still derived from it (`--shorts`). A
  created playlist's text is never changed, as today.
- **File mode** (no `store:`): today's paths (the maintainer: excluded from 2.1). With a usable `walker` that says
  `words: "ok"`, the payload warns: "Walker has words for this run; MetaTube 2.1 uses them only with the shared
  store". The adoption marker and the send log need the store's rows.
- **`match`, `quota`, `walker-sync`, `pin`, analytics**: unchanged. A hand upload in Studio should be Walker's cut:
  `walker-status` shows `walker.cut` so the skill can say which file to upload.

## 10. The skill

- Generate, Walker source: after `walker-status`, an episode or Short with `words_from: "walker"` is **not drafted**.
  The skill shows Walker's words read-only and says that edits go to Walker's `publish.yaml` (and its gates). Items
  with Walker problems: show them, with the Walker step each names. `words_from: "metatube"` items follow today's
  steps. A live item with `walker_words_available` is listed under "can adopt Walker's words".
- Playlist: `playlist-draft SOURCE --walker` when `walker-status` shows Walker's playlist; else today's draft.
- Publish: `--source SOURCE` on every `upload`, `update` and `set-video-id` for a Walker source. Refusals are shown
  as they come, with the fix they name. Adoption only on the maintainer's yes after the dry run, per video.
- SKILL.md says this once, in a short "Walker's words (Walker 2.7.0 or later)" section; `references/cli-contract.md`
  gets the new flags and payload keys. The guardrails gain: "never draft for an item whose `words_from` is
  `walker`" and "never `--adopt-walker-words` without the maintainer's yes for that video".

## 11. Compatibility

- Without `walker` on the PATH, with Walker before 2.7.0, or for a plain folder: behaviour and payloads as 2.0.0,
  plus the `walker` note.
- `0004_words.sql` is additive. Walker reads only the columns its contract names. Studio 1.1 declares
  `Need("metatube", 3, 2)`: compat 2 exactly, version at least 3, so version 4 satisfies it. MetaTube 2.0.0 on
  another machine keeps working (compat 2) but does not know the marker: its `write-sidecar` on a Walker-words row is
  refused by the trigger, and its `update` would send the row's words (which are Walker's, as last sent). Update
  every machine to 2.1.0 before the first Walker-words publish (said in the README and SKILL.md).
- Version 2.1.0: `skills/metatube/helper/pyproject.toml`, `.claude-plugin/plugin.json`, `uv.lock`,
  `docs/reference/store-schema.md` (version 4, compat 2).

## 12. Tests

- Unit (no Docker), with a fake `walker` first on the PATH (a Python script with a `walker.cmd` shim on Windows and
  an extensionless `walker` only on POSIX, printing a fixed version and JSON, recording its argv): not on the PATH;
  old version; unreadable version; an answer without the three new keys counts as older; the argv (REPO real or
  stand-in, the name compared exactly on Windows too, `--walker`, `--lang`, `--run`, `--json`); timeout kills the tree; exit 1
  (Abort), exit 2 with stderr, an unknown `--run`; not JSON; wrong `run`; type errors; unknown keys ignored; section
  4.4's table; the refusal table, row by row; `problems_by` scoping and the `Short N` fallback; sidecar building
  (defaults, draft row, flags, language codes); "unchanged" from the diff, else all three fields.
- Docker (the store): upload from the store and from this machine, sha mismatch refused, cut in `presenter/`
  staged with the plain cut's thumbnail, draft replaced, row `words = 'walker'`, `posted` revision equals what was
  sent; store unread and unreadable words refused; a run with a `publish` document and no Walker refused; update
  unchanged sends nothing, a change sends all three, `--resend`, a `cutover`-only row sends all three, `applied`
  revision, the order write_metadata, set_words, record_applied; a `metatube` row ignores Walker without the flag and
  adopts with it; a `walker` row with Walker gone refuses; the trigger refuses `write-sidecar` on a `walker` row and
  allows the Walker path; set-video-id writes Walker's row and `walker-status` shows it not yet sent; `0004` on a
  2.0.0 store (every row `metatube`, version 4, compat 2); file mode warns and is unchanged.

## 13. Decided

The maintainer answered the open questions of the first draft (2026-12-19):

1. File mode is excluded from 2.1.0, with a warning.
2. Shorts upload by MetaTube: a later release.
3. Structured problems: Walker adds `problems_by` (with `words` and `store`) before 2.7.0 is tagged; MetaTube
   requires them.
4. No "un-adopt": a hand edit of the row is enough.
5. No `--subject`: the empty stand-in REPO folder stays, and Walker documents that it reads only its name.
6. A run with Walker's `publish` document in the store, on a machine without Walker >= 2.7.0: refuse, never draft.
7. A gated series' older episode without `publish.yaml` (`words: "none"`, store read): MetaTube's own drafts.

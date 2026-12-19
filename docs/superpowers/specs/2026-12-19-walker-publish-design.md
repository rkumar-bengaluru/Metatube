# MetaTube: publishing Walker's words through `walker publish --json`

Date: 2026-12-19. Status: draft for the maintainer. Version: MetaTube 2.1.0. Walker's side is Walker 2.7.0's
`docs/design/specs/2026-12-18-publish-metadata-design.md` (branch `feat/publish-metadata`): its sections 4 (the cut),
5 (the files), 7 (the `walker publish --json` contract), 9 (MetaTube) and 11 (videos already live). This spec is step
3 of its section 14.

## 1. Why

From Walker 2.7.0, Walker owns a video's words. It drafts the title, description, tags and chapter names before the
render, a person approves them at a gate, and the Shorts' words are approved with the final gate. A hidden command,
`walker publish --json`, joins them on any machine with the store: the cut to upload, the words, the playlist's
words, what a person approved and what is wrong.

Today MetaTube's skill drafts the words itself, in a chat, after the render. For a Walker 2.7.0 run that is now a
second, unreviewed source of truth. MetaTube's job for such a run is to publish: upload the cut, send the words,
record what it sent.

MetaTube is a public repo and must keep working on its own. Walker is one of its sources, not a requirement.

## 2. Goals, non-goals, anti-goals

Goals:

- Three sources, told apart per run, with no setting to flip:
  1. **A plain folder of videos**: unchanged.
  2. **A Walker run with Walker's words**: the `walker` on the PATH is 2.7.0 or later and `walker publish --json`
     returns a `video` for the run. `upload` and `update` use it. The skill drafts nothing for that run.
  3. **A Walker run without Walker's words**: no `walker` on the PATH, an older one, or no `video` key. Today's path:
     MetaTube's own drafts. MetaTube passes on Walker's hint (`problems` names `walker publish-draft`).
- `upload` sends Walker's cut (`cut.rel`, checked against `cut.sha256`), from this machine or from the store, as
  `stage_upload` does today.
- The publication row records what was sent. `update` sends only what differs from what was last sent.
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
- `walker --version` prints `walker, version X.Y.Z`. Below 2.7.0, or unreadable: source 3, with the version in the
  note. Asked once per helper process, 30 s timeout.
- No new setting picks another executable. The tests put a fake `walker` first on the PATH.

### 4.2 What to pass

`walker publish REPO --walker EPISODE_FOLDER --lang L --run RUN --json`, always with `--run`. MetaTube already knows
all four from the path it is given:

- The key (`subject`, `series`, `episode`, `lang`, `run_id`, `short_number`) comes from the sidecar path (`update`,
  `set-video-id`) or the run folder (`upload`), through `store/keys.py`, as store mode matches runs to episodes
  today. Nothing new to match.
- `EPISODE_FOLDER` is `SOURCE/<episode>` for a series and `SOURCE` for a single walker. `SOURCE` is the command's
  `--source`. Its `series.yaml` name must equal the key's `series`, and the episode must be one of its episodes;
  otherwise the helper refuses (`--source is series X; this video is series Y`).
- `REPO`: Walker reads only its folder name (the subject: `~/.walker/<name>/`). MetaTube passes the real repo when
  `SOURCE` is inside it (`<repo>/.walker/...`) and its name is the key's subject. Otherwise (a series kept under
  Walker's `examples/`) it passes a stand-in: an empty folder `<METATUBE_CACHE>/walker-repo/<subject>/`. This
  removes, for this flow, the Windows trouble where store-mode commands could find the repo name only from a path
  inside the repo (memory: "match needs the repo path").

Without `--source`, in store mode, with a usable `walker`: refuse, "pass --source SOURCE (the Walker source folder):
MetaTube asks Walker for this run's words". The skill always passes it already; refusing is safer than guessing
which words to send.

### 4.3 Running it

- `subprocess.run` with a list of arguments, no shell, `capture_output`, `encoding="utf-8"`, `errors="replace"`, and
  the environment passed on with `PYTHONIOENCODING=utf-8` added (Walker prints JSON with `ensure_ascii=False`; a
  Windows console code page must not break it). `PYTHONSAFEPATH=1`, which the maintainer sets for the helper on
  Windows, is passed on and is harmless to an installed entry point.
- Timeout: `walker_timeout` in MetaTube's config, default 180 s (the store's first open over Azure takes tens of
  seconds). A timeout refuses (`walker publish did not answer in 180 s`), never falls back.
- Exit codes (Walker's `main`): 0 with JSON on stdout; 2 a `WalkerError` or a usage error, its message on stderr; 3
  a Walker bug, with a log path on stderr. Any non-zero exit refuses, quoting stderr's last 20 lines. Output that is
  not one JSON object refuses.
- Results are cached per process by `(episode folder, lang, run)`, so `walker-status` asks once per run.

### 4.4 Reading the answer

The contract is Walker's section 7: `run`, `lang`, `cut{rel, sha256}` (or null), `video{title, description, tags}`
(may be absent), `shorts[{number, rel, title, description, tags}]`, `playlist{title, description}` (may be absent),
`approved{words, final, shorts}` (each true, false or null), `problems[]`, `warnings[]`. Keys may be added; MetaTube
ignores keys it does not know. A known key with the wrong type refuses ("walker publish --json: `video.tags` is not a
list of text"). `approved.final` is read, falling back to `approved.shorts` (its first name).

`run` and `lang` must equal what was asked; otherwise refuse.

## 5. Refusals

MetaTube refuses one item (the episode's cut, or one Short) and says why. It never sends part of an item. Warnings
never block; they are passed on in the payload's `walker.warnings`.

A problem "names a Short" when it starts with `Short N` (`^Short (\d+)\b`), as Walker writes them. Every other
problem is about the run, and blocks the video and every Short. This is conservative on purpose (open question 3).

| Item | Refused when | Message (prefix `Walker's words for <episode> <lang> run <run>: `) |
|---|---|---|
| any | `walker` exited non-zero, timed out, or printed no JSON | `walker publish failed: <stderr tail>` / `did not answer in N s` / `printed no JSON` |
| video | a run problem | `not publishable: <problem>` (one line per problem) |
| video | `approved.words` is false | `the words (publish/<lang>) are not approved: approve them in Walker Studio` |
| video | `approved.final` is false | `this run is not the approved final (final/<lang>): approve it in Walker Studio` |
| video | `cut` is null, or the file's sha256 is not `cut.sha256` | `the cut <rel> does not match Walker's record: walker fetch --run <run>, then try again` |
| video | MetaTube's lint finds an error in the built sidecar | `MetaTube's lint: <error>: fix publish.yaml in Walker` |
| Short N | a run problem, or a problem naming Short N | as for the video |
| Short N | `approved.final` is false | `the Shorts are approved with the final (final/<lang>), which is not approved` |
| Short N | no entry for N in `shorts` | `Walker has no words for Short N` |

`null` approvals mean "not gated" and pass. Walker already turns "gates could not be read" into false plus a
problem, so unknown is never ungated.

Refusals exit 1 with `{"error": ..., "walker": {...}}`, the `walker` block holding `problems`, `warnings` and
`approved` as Walker gave them.

## 6. Upload (episode cut, store mode)

`upload RUN_FOLDER --source SOURCE [--execute] [--privacy P] [--publish-at T]`:

1. The key from the run folder. A row with a post id: skipped as live, as today.
2. Ask Walker (section 4). Source 3: today's code, unchanged, with `walker` (the note, or Walker's `problems` as the
   hint) in the payload.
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

`update SIDECAR --source SOURCE [--execute] [--adopt-walker-words]`. `SIDECAR` names the video as today (for a pruned
run, `run.store.sidecar_path`).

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
   it), its newest `posted` or `cutover` revision; else nothing is known (a video uploaded by hand in Studio) and all
   three fields are sent.
5. Send only `title`, `description` and `tags` that differ from it (ytstudio 0.5.0's `videos update` takes each
   option on its own). Nothing differs: `{"unchanged": true}`, no ytstudio call, exit 0.
6. Dry run: last sent and new, side by side, per field that differs, and ytstudio's dry run.
7. `--execute`, ytstudio exit 0: one transaction writes the row's words (an `edited` revision), sets `words =
   'walker'` and writes the `applied` revision with the fields sent. ytstudio failed: nothing is written.

## 8. Adoption (videos already live, Walker's section 11)

A live video whose row is `words = 'metatube'` keeps MetaTube's words, whatever Walker has, until the maintainer
adopts Walker's words for that video:

- **The flag**: `update SIDECAR --source SOURCE --adopt-walker-words`. Its dry run shows the live words (last sent)
  next to Walker's, field by field. `--execute` sends the difference and, only once YouTube took it, marks the row
  `words = 'walker'`. From then on a plain `update` uses Walker's words.
- One video per call: an episode's cut and each Short are adopted separately.
- Nothing adopts on its own. `walker-status` lists the live videos where Walker has words but the row is MetaTube's
  (`words_from: "metatube", walker_words_available: true`); the skill offers adoption, shows the dry run, and asks.
- Keeping today's live words: MetaTube does not write Walker's files. The dry run prints the live title, description
  and tags in full, so the maintainer can copy them into Walker's `publish.yaml` first (Walker's own adoption step,
  section 11 there, may later do this from the row). Then the adoption sends nothing, or only the chapters.
- There is no "un-adopt". A row goes back to MetaTube's words only by hand in the database (open question 4).

The marker is a new column, `metatube.publication.words` (`'metatube'` or `'walker'`, default `'metatube'`), in
migration `0004_words.sql`: additive, schema version 4, compat stays 2. Every existing row is `'metatube'`, so
nothing changes for a live video on upgrade. The column cannot live in `platform_meta`: that joins back into the
sidecar, and ytstudio refuses unknown sidecar keys.

## 9. Other commands

- **`set-video-id SIDECAR REF --source SOURCE`** (a video uploaded by hand in Studio). When Walker has words for the
  item and the key has no row, or only a draft row, the row is written from Walker's words with `words = 'walker'`
  before the id is recorded. Approval is not checked: recording an id sends nothing (a payload warning says it is
  not approved yet). No `uploaded_at`, so the next `update` sends all three fields. A row that is already live is
  unchanged (adoption is section 8).
- **`walker-status SOURCE`**: a top-level `walker: {usable, version, note}`, and on each episode's chosen run and
  each Short: `words_from` (`walker`, `metatube`), `walker_words_available`, and `walker: {cut, approved, problems,
  warnings}` (problems filtered to the item). One `walker publish` call per chosen run and language.
- **`playlist-draft SOURCE --walker [--lang L]`**: the playlist's title and description from Walker's `playlist`
  (asked of the first episode with a chosen run), privacy from `defaults.privacy`, linted as today. Without a
  `playlist` key: refuse, naming Walker's problems. The Shorts playlist is still derived from it (`--shorts`). A
  created playlist's text is never changed, as today.
- **File mode** (no `store:`): today's paths. With a usable `walker` that has words, the payload warns: "Walker has
  words for this run; MetaTube 2.1 uses them only with the shared store". The adoption marker and the send log need
  the store's rows.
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
  `Need("metatube", 3, 2)`: version 4 with compat 2 satisfies it (to check in Task 2). MetaTube 2.0.0 on another
  machine keeps working (compat 2) but does not know the marker: it would update a Walker-words video with its own
  row. Update every machine to 2.1.0 before the first Walker-words publish (said in the README and SKILL.md).
- Version 2.1.0: `skills/metatube/helper/pyproject.toml`, `.claude-plugin/plugin.json`, `uv.lock`,
  `docs/reference/store-schema.md` (version 4, compat 2).

## 12. Tests

- Unit (no Docker), with a fake `walker` first on the PATH (a Python script plus a `walker.cmd` shim on Windows,
  printing a fixed version and JSON, recording its argv): not on the PATH; old version; unreadable version; the
  argv (REPO real or stand-in, `--walker`, `--lang`, `--run`, `--json`); timeout; exit 2 with stderr; not JSON;
  wrong `run`; type errors; unknown keys ignored; the refusal table, row by row; `Short N` problem filtering;
  sidecar building (defaults, draft row, flags, language codes); the diff against last sent.
- Docker (the store): upload from the store and from this machine, sha mismatch refused, cut in `presenter/`
  staged with the plain cut's thumbnail, draft replaced, row `words = 'walker'`, `posted` revision equals what was
  sent; update sends only what differs, unchanged sends nothing, `applied` revision; a `metatube` row ignores Walker
  without the flag and adopts with it; a `walker` row with Walker gone refuses; set-video-id writes Walker's row;
  `0004` on a 2.0.0 store (every row `metatube`, version 4, compat 2); file mode warns and is unchanged.

## 13. Open questions for the maintainer

1. Walker's words in file mode (no store). Proposed: not in 2.1.0, since the marker and the send log live in the
   store's rows. A public user with Walker 2.7.0 and no store then gets MetaTube's drafts plus a warning.
2. Shorts upload by MetaTube, now that Walker gives each Short's file and words. Proposed: a later release.
3. Walker's `problems` are text; MetaTube finds a Short's by the `Short N` prefix. Ask Walker to add a structured
   form (for example `problems_by: {"run": [...], "shorts": {"2": [...]}}`) in a later release (an added key)?
4. Should there be an "un-adopt" (`update --use-metatube-words`)? Proposed: no, until it is needed.
5. `REPO` stand-in: Walker reads only the folder's name today. Should Walker accept `--subject NAME` instead, so
   MetaTube does not depend on that?

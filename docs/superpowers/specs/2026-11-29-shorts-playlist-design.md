# MetaTube: a Shorts playlist per Walker series

Date: 2026-11-29. After `2026-10-27-walker-playlists-design.md` (one playlist per series, episodes in order) and
`2026-11-23-several-shorts-design.md` (every Short is its own item; "none goes in a playlist"). Walker Studio's side
is `walker-studio/docs/design/specs/2026-11-29-shorts-playlist-design.md`; this one ships first, as MetaTube 0.5.0.

## Why

A Walker series has up to five Shorts per episode, each live on YouTube with its own sidecar and video id, but
nothing collects them: the series playlist holds the episodes only, and the maintainer has no way, in MetaTube or in
Studio, to give the Shorts a playlist of their own. They want one per series, made the same careful way the series
playlist is.

## Goals

- A series can have a second playlist, its **Shorts playlist**, holding its live Shorts in order: episode order
  (`series.yaml`), then Walker's Short number.
- Its title, description and privacy are **derived from the series playlist** (the maintainer's choice, "A"): no
  extra paid draft. They can be edited before it is recorded.
- Everything the series playlist does, the Shorts playlist does the same way: lint, the same-title collision check
  with adopt or `--create-new`, a dry run before any write, ordered adds that stop at the first failure, `added`
  kept so a Short the owner removed in Studio is never added again, and a created playlist's text never changed.

## Non-goals

- Shorts do not go in the series playlist, and episodes do not go in the Shorts playlist.
- A single Walker video gets no Shorts playlist (it has no playlist today).
- No uploading of Shorts (still by hand), no change to Walker, no change to how Shorts are found or matched.
- No general list of playlists in `metatube.yaml` (approach 3 below).

## Anti-goals

- A second Shorts playlist made silently when one of the same title is on the channel.
- A Short added twice, or added again after the owner removed it.
- A YouTube write without `--execute`.

## Approaches

1. **A `--shorts` switch on the playlist commands (picked).** `metatube.yaml` gets `shorts_playlist`, a record of
   the same shape as `playlist`; `playlist-draft`, `playlist` and `playlist-adopt` take `--shorts` and reuse their
   logic, with only the list of videos and the record changed. Least new code, one behaviour to keep in step.
2. New `shorts-playlist-*` commands: the same behaviour, a second copy of the create, adopt and collision code.
3. A list of playlists in `metatube.yaml`: any number, but a manifest migration and a larger contract change for two
   playlists.

## Design

### The record

`Manifest` gains `shorts_playlist: PlaylistRecord | None` (same fields: `title`, `description`, `privacy`, `id`,
`added`, plus `derived: bool = False`, which only the Shorts record uses; my call). An old `metatube.yaml` loads with it `None`; saving writes the key (as `null` when there is none, like
`playlist`). Nothing else in the file changes.

### What goes in it

The Shorts to add are those of each episode's `shorts` (from `resolve`) that have a sidecar and a `video_id`, a
`missing` one included (its file is gone, the video is live), (an episode in `disagreement` refuses the command, see below). Order:
episode position, then `number`. Each is keyed `<episode>#short<number>` in plans and results (the existing add
entries carry `episode`; Shorts' entries also carry `short_number`). `plan_adds` and `insert_position` take that
ordered list of (key, video_id) instead of reading episodes directly, so the series playlist and the Shorts playlist
share them; the series playlist's behaviour is unchanged.

### The derived text

`playlists.shorts_text(series: PlaylistRecord) -> (title, description, privacy)`, pure:

- title: `<series title> · Shorts`; when longer than 150 characters the series title is cut (on a word, with `…`)
  so the suffix stays;
- description: `Short clips from <series title>. The full episodes are in the playlist "<series title>"` plus, when
  the series playlist has an id, ` (https://www.youtube.com/playlist?list=<id>)`, a period, a blank line, then the
  series playlist's description; cut to 5000 characters;
- privacy: the series playlist's.

The result passes `lint_playlist` (a `<` or `>` in the series text is already refused there).

**Derived text follows the series playlist until it is created** (my call, from the builder check). A record made
without `--from` has `derived: true`. While such a record has no `id`, `playlist --shorts` works its text out again
from the current series playlist before its dry run or its create, and records that text (so the create carries the
series playlist's link, and a series playlist approved again with new text carries through). An edited record
(`--from`, `derived: false`) is kept as written. Once created, the text is never changed, as today.

### Commands

- `playlist-draft SOURCE --shorts [--from DRAFT]`: with `--from`, records the draft's title, description and privacy
  as `shorts_playlist` (lint first, as today). Without `--from`, records `shorts_text(playlist)`; refused when the
  series playlist has no record ("draft the series playlist first"). A recorded `id` and `added` are kept, as today.
- `playlist SOURCE --shorts [--execute] [--create-new]`: as `playlist`, on `shorts_playlist` and the Shorts list.
  It refuses while the series playlist has no `id` ("create the series playlist first"), so the derived text can
  link to it. An episode in `disagreement` refuses the whole command, as `playlist` does today.
  The collision check compares with the Shorts playlist's title. `flag_items` for a Shorts collision flags items that
  are not one of the series' Short video ids (no title test: a Short's title need not carry the series title).
  Refused with "no Shorts playlist draft; run playlist-draft --shorts" when there is no record. A series with no live
  Short gives an empty plan and creates nothing (no empty playlist): `{"adds": [], "create": null}`, exit 0.
- `playlist-adopt SOURCE PLAYLIST_ID --shorts [--confirm]`: as today, on `shorts_playlist`; `added` becomes the
  items that are one of the series' Short ids.
- `walker-status` adds `shorts_playlist` (the record or `null`), `shorts_playlist_suggested` (`shorts_text` of the
  recorded series playlist, or `null` when there is none) and `shorts_playlist_pending` (the keys and video ids of
  the live Shorts not in the record's `added`, in order: what a `playlist --shorts` would add; every live Short when
  there is no record) beside `playlist`. Studio reads completeness from it, so the two cannot count differently.
- `quota SOURCE` adds `shorts_playlist_creates` (1 when there is a live Short and no Shorts playlist id) and
  `shorts_playlist_adds` (live Shorts not in `added`), both counted in `estimated_units`; `--mode upload` counts
  neither (Shorts are not uploaded).

Without `--shorts` every command behaves exactly as in 0.4.x.

### The skill

`SKILL.md`, generate step 5: after the series playlist draft, when the series has Shorts and no `shorts_playlist`
is recorded, show the Shorts playlist `shorts_playlist_suggested` gives in the review gate; on approval run
`playlist-draft SOURCE --shorts` (or with `--from` for an edited one). Publish runs the Shorts playlist after the
series playlist is created. Publish: the Shorts playlist's dry run and
execution follow the series playlist's, with the same yes. `cli-contract.md` documents the flag and the new fields;
the README's table and checklist gain the Shorts playlist.

### Version

0.5.0 in `plugin.json` and `pyproject.toml`. Walker Studio will require it.

## Tests

The helper's suite gains: the record round-trip and an old manifest; `shorts_text` (plain, long title, with an id,
long description); the Shorts list's order and filtering (missing kept, no sidecar or id left out, disagreement left
out); `playlist --shorts` dry run, execute, collision, `--create-new`, nothing to add, the stop at a failed add;
`playlist-draft --shorts` with and without `--from` and with no series playlist; `playlist-adopt --shorts`;
`walker-status` and `quota` fields; and that every command without `--shorts` gives the same output as before.

## Left to the builder

Names of helpers and test layout; how the shared add plan is factored; the wording of messages beyond those quoted.

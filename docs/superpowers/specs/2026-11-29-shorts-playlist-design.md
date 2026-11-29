# MetaTube: a Shorts playlist per Walker series

Date: 2026-11-29. After `2026-10-27-walker-playlists-design.md` (one playlist per series, episodes in order) and
`2026-11-23-several-shorts-design.md` (every Short is its own item; "none goes in a playlist"). Walker Studio's side
is `walker-studio/docs/design/specs/2026-11-29-shorts-playlist-design.md`; this one ships first, as MetaTube 0.5.0.
A builder check and an architect review were folded in.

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
- The Shorts playlist being the series playlist (same title adopted, or the series id adopted).
- A Short added twice, or added again after the owner removed it.
- Text created on YouTube that differs from the text recorded and approved.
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
`added`). An old `metatube.yaml` loads with it `None`; saving writes the key (as `null` when there is none, like
`playlist`). **Unknown top-level keys are kept** from load to save, so no version drops another's fields (a later
MetaTube's, or this one's read by an older copy that also keeps them).

### What goes in it

The live Shorts: those of each episode's `shorts` (from `resolve`) that have a sidecar and a `video_id`, a `missing`
one included (its file is gone, the video is live). Order: episode position, then `number`. Each is keyed
`<episode>#short<number>` in plans and results (entries carry `episode` and `short_number`). `plan_adds` and
`insert_position` take an ordered list of (key, video_id) and the **"already done" set explicitly**: the series
playlist passes its episodes and `playlist.added`, the Shorts playlist its Shorts and `shorts_playlist.added`. The
series playlist's behaviour is unchanged.

### The derived text

`playlists.shorts_text(series: PlaylistRecord) -> (title, description, privacy)`, pure:

- title: `<series title> · Shorts`; when longer than 150 characters the series title is cut (on a word, with `…`)
  so the suffix stays;
- description: `Short clips from <series title>. The full episodes are in the playlist "<series title>".`, a blank
  line, then the series playlist's description; cut to 5000 characters;
- privacy: the series playlist's.

The result passes `lint_playlist`. The recorded text is exactly what is created: nothing works it out again later.

### Commands

- `playlist-draft SOURCE --shorts [--from DRAFT]`: with `--from`, records the draft's title, description and privacy
  as `shorts_playlist` (lint first, as today). Without `--from`, records `shorts_text(playlist)`; refused when the
  series playlist has no record ("draft the series playlist first"). A title equal to the series playlist's
  (ignoring case and surrounding space) is refused. A recorded `id` and `added` are kept, as today.
- `playlist SOURCE --shorts [--execute] [--create-new]`: as `playlist`, on `shorts_playlist` and the Shorts list.
  - Refused with "no Shorts playlist draft; run playlist-draft --shorts" when there is no record, and with "create
    the series playlist first" while the series playlist has no `id`.
  - An episode in `disagreement` refuses the whole command, as `playlist` does today.
  - The collision check compares with the Shorts playlist's title; `flag_items` flags items that are not one of the
    series' Short video ids (no title test: a Short's title need not carry the series title).
  - The dry run's `create` carries `title`, `description` and `privacy` beside `argv`, so the caller can show what
    will be created.
  - A series with no live Short gives an empty plan and creates nothing: `{"adds": [], "create": null}`, exit 0.
- `playlist-adopt SOURCE PLAYLIST_ID --shorts [--confirm]`: as today, on `shorts_playlist`; `added` becomes the
  items that are one of the series' Short ids. Refused when `PLAYLIST_ID` is the series playlist's id. Without
  `--shorts`, refused when it is the Shorts playlist's id.
- `walker-status` adds, beside `playlist`:
  - `shorts_playlist`: the record or `null`;
  - `shorts_playlist_suggested`: `shorts_text` of the recorded series playlist, or `null` when there is none;
  - `shorts_playlist_pending`: the live Shorts (key, `short_number`, `video_id`) not in the record's `added`, in
    order, over every episode (a `disagreement` one included); every live Short when there is no record. Empty only
    when every live Short is in the playlist. Studio reads completeness from it, so the two never count differently.
- `quota SOURCE` adds `shorts_playlist_creates` (1 when there is a live Short and no Shorts playlist id) and
  `shorts_playlist_adds` (live Shorts not in the Shorts record's `added`), both counted in `estimated_units`;
  `--mode upload` counts neither (Shorts are not uploaded).

Without `--shorts` every command behaves exactly as in 0.4.x, except the new same-id refusal in `playlist-adopt`.

### The skill

`SKILL.md`, generate step 5: after the series playlist draft, when the series has Shorts and no `shorts_playlist`
is recorded, show the Shorts playlist `shorts_playlist_suggested` gives in the review gate; on approval run
`playlist-draft SOURCE --shorts` (or with `--from` for an edited one). Publish: the Shorts playlist's dry run and
execution follow the series playlist's (after it is created), with the same yes. `cli-contract.md` documents the
flag and the new fields; the README's table and checklist gain the Shorts playlist.

### Version

0.5.0 in `plugin.json` and `pyproject.toml`. Walker Studio will require it.

## Tests

The helper's suite gains: the record round-trip, an old manifest, and unknown keys kept; `shorts_text` (plain, long
title, long description); the Shorts list's order and filtering (missing kept, no sidecar or id left out);
`playlist --shorts` dry run (with the create's text), execute, collision, `--create-new`, nothing to add, the stop at
a failed add, a Short removed in Studio not added again, refused before the series playlist has an id, refused on a
disagreement while `shorts_playlist_pending` still lists its Shorts; `playlist-draft --shorts` with and without
`--from`, with no series playlist, and with the series title; `playlist-adopt --shorts`, and both same-id refusals;
`walker-status` and `quota` fields; and that every command without `--shorts` gives the same output as before.

## Left to the builder

Names of helpers and test layout; how the shared add plan is factored; the wording of messages beyond those quoted.

# MetaTube

A Claude Code plugin that turns a **folder of training videos and their source material** into
YouTube videos with content-aware, search-friendly metadata.

Point it at the folder you used to make your videos (rendered files, scripts, notes,
transcripts) and MetaTube will:

1. **Analyze** what each video actually teaches.
2. **Generate** a YAML sidecar per video: title, description, tags, category, language.
3. **Publish** through [`ytstudio-cli`](https://github.com/jdwit/ytstudio-cli): either apply the
   metadata to videos you already uploaded in YouTube Studio (`update` mode), or upload the
   videos themselves (`upload` mode).

Claude reasons over the content; `ytstudio-cli` does the deterministic YouTube API work.
Every change is previewed (dry run) and only applied after you say yes.

> Design spec: [`docs/superpowers/specs/2026-10-27-metatube-design.md`](docs/superpowers/specs/2026-10-27-metatube-design.md)

---

## Why this exists

Publishing a training series by hand is tedious and the metadata suffers:

- Titles drift across episodes.
- Descriptions are copy-pasted and say little about what the video covers.
- Tags are an afterthought, so the video doesn't show up for queries it answers.

MetaTube reads what each video is about and writes metadata so that **every query the video
genuinely answers can find it**, without keyword stuffing or misleading titles (which YouTube
penalizes).

---

## How it works

```
┌──────────────────────────┐
│ Project folder           │  episode-01.mp4, episode-01.md (script/notes),
│                          │  episode-01.srt (optional transcript), README …
└────────────┬─────────────┘
             │  /metatube:generate
             ▼
┌──────────────────────────┐
│ MetaTube skill (Claude)  │  read + analyze → draft sidecars → you review
│                          │  → write episode-01.yaml
└────────────┬─────────────┘
             │  /metatube:publish --mode update | upload
             ▼
┌──────────────────────────┐
│ ytstudio-cli (pinned)    │  dry run → you confirm → --execute
└────────────┬─────────────┘
             ▼
          YouTube
```

**Design principle:** MetaTube never calls the YouTube API itself. It writes sidecars and shells
out to `ytstudio-cli`, so every upload can be reviewed and reproduced without Claude.

---

## Two phases: the private-upload lock

Google locks videos uploaded through the API to **private** when the Google Cloud project has
not passed the **YouTube API Services compliance audit** (projects created after July 2020).
They can't be made public in Studio either. So:

| Phase | When | How videos get onto YouTube | MetaTube mode |
| --- | --- | --- | --- |
| **1** | Until the audit passes | You upload in YouTube Studio | `--mode update`: applies title, description, tags |
| **2** | After the audit passes | MetaTube uploads via ytstudio | `--mode upload` |

In phase 1, set **category, made-for-kids, language and visibility** in Studio's upload dialog;
`ytstudio videos update` only changes title, description and tags. MetaTube lists the values
to pick.

### Applying for the audit

1. Open the [YouTube API Services – Audit and Quota Extension Form](https://support.google.com/youtube/contact/yt_api_form)
   signed in as the account that owns the Cloud project.
2. Have ready: legal/organization name, website, contact email, the **project number**, a plain
   description of the tool, whether you commercialize YouTube data (no), and screenshots or a
   short screencast of the tool working.
3. Describe it accurately: a single-owner internal tool that uploads training videos to its own
   channel and edits their metadata; no other users; no storing or reselling data.
4. Tick the quota-extension option only if you need more uploads per day.
5. Expect days to weeks; Google replies by email. When it passes, set `audit_passed: true` in
   `~/.config/metatube/config.yaml` (or re-run `/metatube:setup`).

Google's guide: [Quota and Compliance Audits](https://developers.google.com/youtube/data/guides/quota_and_compliance_audits).

---

## Prerequisites

| Requirement | Notes |
| --- | --- |
| **Claude Code** | With plugin support. |
| **Python ≥ 3.12** and **uv** | `ytstudio-cli` is installed with `uv tool install`, and MetaTube's helper (`skills/metatube/helper`) runs with `uv run`. |
| **`ytstudio-cli` 0.5.0** | Pinned. `/metatube:setup` offers to install it. |
| **Google Cloud project** | **YouTube Data API v3** enabled. Setup also enables the **YouTube Analytics API** (ytstudio requests analytics scopes). |
| **gcloud** (optional) | Used only to check/enable the APIs. |
| **A YouTube channel** | Uploads fail for Google accounts without one; create it in YouTube first. |

> **Weekly login.** The OAuth app runs in **Testing** mode, and Google expires Testing-mode
> logins after **7 days**. MetaTube checks the login before every publish and walks you through
> `ytstudio login` when it has expired. To avoid this, move the consent screen to
> **In production** (unverified apps show a one-time warning screen).

---

## Install

In Claude Code:

```
/plugin marketplace add rkumar-bengaluru/Metatube
/plugin install metatube@metatube
```

Or from a local clone: `/plugin marketplace add ./Metatube`, then the same install line.
Then run `/metatube:setup`.

---

## Setup: `/metatube:setup`

Every step checks first and is skipped if already done, so it's safe to re-run.

1. **Tooling.** Checks Python, uv, gcloud and `ytstudio --version`; offers
   `uv tool install ytstudio-cli==0.5.0`.
2. **APIs.** Enables YouTube Data API v3 / YouTube Analytics API with gcloud if they're off.
3. **Consent screen + OAuth client (manual, ~5 minutes).** Google offers no API for these, so
   MetaTube gives you the click path:
   - *OAuth consent screen* → **External** → app name, support email → add yourself as a
     **test user** → leave in **Testing**.
   - *Credentials* → *Create credentials* → *OAuth client ID* → **Desktop app** → download JSON.
4. **Init.** `ytstudio init --client-secrets <path>`. MetaTube only passes the path; it never
   reads, copies or commits the file.
5. **Login.** You run `! ytstudio login` and approve in the browser. The "Google hasn't verified
   this app" screen is expected for a Testing app.
6. **Verify.** Confirms the login works and shows your channel name for you to confirm.
7. **Defaults + brand voice.** Picks a default category and offers to write an optional brand voice
   file (`~/.config/metatube/brand.md`) that keeps the tone consistent.
8. **Audit status.** Asks whether the audit has passed and explains the steps above if not.
9. **Config.** Writes `~/.config/metatube/config.yaml` (identifiers and defaults only, never
   tokens).

---

## Usage

### Project folder layout

```
my-video-project/
├── episode-01.mp4        # .mp4 .mov .mkv .webm
├── episode-01.md         # script / notes (required: no source material, no metadata)
├── episode-01.srt        # optional transcript → chapter timestamps
├── episode-01.jpg        # optional thumbnail (.jpg/.png ≤ 2 MB), upload mode only
├── README.md             # optional, folder-level context
└── episode-01.yaml       # written by MetaTube after you approve
```

### Phase 1: upload in Studio, update with MetaTube

1. Upload the videos in YouTube Studio. Leave each title as the file name (Studio's default),
   which is how MetaTube matches them. Set category, made-for-kids and visibility there.
2. `/metatube:generate ./my-video-project`: review the drafts, edit, approve.
3. `/metatube:publish ./my-video-project --mode update`: confirm each file ↔ video match, review
   the old vs. new metadata, then approve to apply.

### Phase 2: upload with MetaTube

1. `/metatube:generate ./my-video-project`: review and approve.
2. `/metatube:publish ./my-video-project --mode upload`: login and quota check, dry run, then
   approve to upload.

Interrupted by quota? Run the same command again. Anything with a `video_id` is skipped.

The same thing by hand, without Claude:

```bash
ytstudio videos upload ./my-video-project             # dry run
ytstudio videos upload ./my-video-project --execute   # upload
ytstudio videos update <video-id> --title "…" --description "…" --tags "a,b"   # dry run; add --execute
```

### Walker series and single Walker videos

Point generate and publish at a **Walker source folder**: the one with `series.yaml` (a series) or
`walker.yaml` (a single Walker video), not Walker's home.

```
/metatube:generate C:\path\to\examples\cube\series
/metatube:publish  C:\path\to\examples\cube\series --mode update
```

What changes compared with a plain folder:

| | Plain folder | Walker source |
| --- | --- | --- |
| Where the videos are | in the folder | in Walker's home (`$WALKER_HOME`, else `~/.walker`): `<repo>/series/<series>/<episode>/video/<run id>/` |
| Which video | every video file | per episode, the newest render; a live episode stays on the run that's on YouTube |
| Notes | `<stem>.md`, `<stem>.srt` | `story.md`, `screenplay.md`, the series `story.md`, the run's `.srt` |
| Sidecar written to | next to the video | the run folder, next to the video |
| Bookkeeping | the sidecar only | plus `metatube.yaml` in the source folder (repo name, video ids, playlist) |
| Titles | `Topic \| Series Name Ep. N` from file numbering | `Topic \| <series.title> Ep. N`, N = position in `series.yaml` |
| Playlist | none | one per series (not for a single Walker video), episodes in `series.yaml` order; a Shorts playlist beside it, its live Shorts in episode order |
| Languages | one | one video per language Walker rendered (`video/<lang>/<run id>/`; an older `video/<run id>/` is English), each with its own sidecar and, for a series, its own playlist and Shorts playlist |

MetaTube asks once for the repo name Walker uses under its home when the source folder doesn't show it
(for example `--repo cube`) and remembers it. Episodes that aren't rendered yet are skipped.

**Playlists.** Generate drafts the playlist (title, description, privacy) alongside the episodes.
Publish creates it once and adds episodes as they go live, each at its series position. If your channel
already has a playlist with the same title, for example one you made by hand, MetaTube shows what's in
it and, on your yes, adopts it instead of creating a second one. After that it only adds episodes; it
never renames, reorders or removes anything.

**Languages.** When Walker renders a series in English and Hinglish (`project.languages: [en, hi]`), each
cut is its own YouTube video. Generate drafts the Hinglish one in Walker's Hinglish (Devanagari, with technical words
in Latin script) from `hi/<episode>/screenplay.md` and `hi/titles.yaml`, with its languages set to `hi`; publish works
on one language at a time (`--lang hi`). The Hinglish cut gets its own playlist, recorded under `languages.hi` in
`metatube.yaml`; English keeps the existing keys, so a folder with English only behaves exactly as before.

See [`examples/walker-series/`](examples/walker-series/).

---

### Shared store (Walker sources)

When Walker's `config.yaml` has a `store:` block (Walker's shared Postgres and Azure Blob container), a Walker source
is in store mode. MetaTube then keeps its records in the store, in its own `metatube` schema: each post's metadata
and id per destination (`publication`, with a revision for each change, beside `destination`, `pin`, `collection`
and the `publication_*` analytics tables). It also reads the runs Walker synced, so a machine that never rendered a
run, or pruned its folder, can still draft, update and upload it. The details, and what
Walker may rely on, are in [`docs/reference/store-schema.md`](docs/reference/store-schema.md).

- `metatube-helper store status` shows the store, its schemas, the known channels and destinations, and how the
  container is reached (the SAS days left, or "service principal"); `store migrate` sets up MetaTube's tables.
- Updating to 2.0.0 moves MetaTube's tables to platform-neutral ones: update MetaTube to 2.0.0 on every computer,
  then run `store migrate` once from one of them. A computer still on 0.7.1 then refuses the store; its `store
  status` reports a refused read, which means "update MetaTube", not a network problem.
- The container is reached in one of two ways, both from the same places Walker reads its other store keys (the
  environment, then Walker's `~/.walker/.env`). With a SAS, `WALKER_BLOB_URL` carries the token
  (`https://<account>.blob.core.windows.net/<container>?<sas>`) and expires with it. With a service principal,
  `WALKER_BLOB_URL` has no SAS and three more values sign in:

  ```
  WALKER_BLOB_URL=https://<account>.blob.core.windows.net/<container>
  AZURE_TENANT_ID=...
  AZURE_CLIENT_ID=...
  AZURE_CLIENT_SECRET=...
  ```

  The service principal needs the Storage Blob Data Contributor role on the container. There is no SAS token to
  renew, but the client secret has its own expiry. When the URL has a SAS the `AZURE_*` values are ignored, and the
  secret never appears in any output.
- `store import SOURCE` brings an existing `metatube.yaml` and the sidecar files into the store: a dry run first,
  then `--execute`. It is all or nothing: a conflict, or a sidecar that fails lint, imports nothing until it is
  fixed. Until a source is imported, no store-mode command rewrites its `metatube.yaml`.
- From then on `metatube.yaml` is generated by `store export` (the helper runs it after each change when a command
  gets `--source SOURCE`): the first import's channel at the top, other channels under `channels.<id>`, and every
  video id under `videos:`. The store row is the truth; the sidecar file next to a video mirrors one channel's row.
  `walker-sync` only checks that the files and the store agree, one `--lang` at a time.
- Every command takes `--profile`. A write to YouTube for a video goes only through a profile logged in to that
  video's channel, so one render can be published to several channels, one row each.
- `pin SOURCE EPISODE RUN_ID` publishes a chosen run; `analytics fetch SOURCE` stores daily views, traffic sources
  and the retention curve; `analytics report SOURCE` shows the largest retention drops with the sentence on screen
  at each.
- When the store can't be reached, store-mode commands refuse; they never fall back to the files.

### Walker's words (Walker 2.7.0 or later, MetaTube 2.1.0)

From Walker 2.7.0, Walker writes each video's title, description, tags and chapters itself, before the render, and
a person approves them in Walker Studio. For such a video MetaTube's job is to publish, not to draft. MetaTube still
works on its own: Walker is one of its sources, not a requirement. Each video comes from one of three sources, told
apart with no setting:

1. **A plain folder of videos**: unchanged.
2. **A Walker run with Walker's words** (store mode, with `walker` 2.7.0 or later on the PATH): `upload` and
   `update` ask `walker publish --json` at the moment they send, upload Walker's cut and send Walker's words. The
   skill drafts nothing for that run. Anything Walker says is not ready (words not approved, a cut that does not
   match Walker's record, a store Walker could not read) is refused, with the fix.
3. **A Walker run without Walker's words** (an older episode with no `publish.yaml`, or no Walker 2.7.0 on the
   machine): MetaTube's own drafts, as before. One exception: a run whose publishing record Walker saved in the store
   is refused on a machine without Walker 2.7.0 ("install Walker"), never drafted.

Videos already live keep MetaTube's words until you adopt Walker's, one video at a time:
`update SIDECAR --source SOURCE --adopt-walker-words` shows the live words beside Walker's, and sends them only on
your yes. After that, a plain `update` sends Walker's words, and only when they changed since they were last sent.
`walker-status` shows, per video, whose words it uses (`words_from`) and whether Walker's are on YouTube yet
(`walker_sent`). In file mode (no `store:`) nothing changes; MetaTube only warns when Walker has words for a run.
The details are in [`skills/metatube/references/cli-contract.md`](skills/metatube/references/cli-contract.md).

**Updating to 2.1.0.** Update MetaTube to 2.1.0 on every computer, then run `metatube-helper store migrate` once per
store (schema version 4: a marker of whose words each video publishes). A computer still on 2.0.0 keeps working on
that store, but update every computer before the first publish with Walker's words.

## Sidecar schema

One sidecar per video, same basename. This is ytstudio-cli's schema; **unknown keys are
rejected**.

```yaml
title: "Getting Started with the X Repo: Install & First Run"   # required, ≤ 100 chars (aim ≤ 70)
description: |                                                  # keyword + promise in first ~150 chars
  Learn how to clone, install and run the X repo …

  00:00 Intro
  01:23 Cloning the repo
  05:45 First run

  #GitHub #OpenSource
tags: [x repo tutorial, github tutorial, …]   # 8–15, all grounded in the video's content
category_id: "28"              # required. 28 = Science & Technology, 27 = Education
privacy: public                # public | unlisted | private
made_for_kids: false           # true only for content aimed at children under 13 (COPPA)
default_language: en
default_audio_language: en
# publish_at: 2026-11-01T10:00:00+05:30   # optional; must be future + timezone-aware; forces private
# video_id / uploaded_at: written by ytstudio (upload) or MetaTube (update matching). Never edit.
```

MetaTube defaults: `privacy: public`, `category_id: "28"`, `made_for_kids: false`, language `en`.
Chapter timestamps are only added when a transcript (`.srt`/`.vtt`) exists.

---

## Guardrails

- Nothing is uploaded or updated (`--execute`) without your explicit yes in the session.
- Metadata is never applied to a video whose match you haven't confirmed.
- An existing `video_id` is never changed, and a sidecar with one is never uploaded again.
- No source material means no draft: MetaTube never invents what a video covers.
- MetaTube never reads, prints, copies or commits OAuth client secrets or tokens.
- In store mode the store row wins over a sidecar file; MetaTube refuses to write when the store cannot be reached
  and never writes the files instead.
- A write to YouTube goes only through a profile logged in to that video's channel.

---

## Quota

Default: 10,000 units/day per project, resetting at midnight Pacific. Check your project's
**Quotas** page, since Google's current guide also describes a separate daily upload allocation.

| Action | Approx. cost |
| --- | --- |
| List / read | 1 unit |
| Update metadata (`videos update`) | 50 units |
| Create a playlist / add a video to it | 50 units each |
| Upload (`videos.insert`) | ~1,600 units (≈ 6 uploads/day) |

---

## Roadmap

- [ ] v1: setup, generate, publish (`update` + `upload` modes)
- [ ] GitHub repo ingestion (clone + analyze code, docs, commit history)
- [x] Walker series: one playlist per series, episodes added in order
- [x] Walker series: a Shorts playlist per series, its Shorts added in order (0.5.0)
- [x] Walker languages: a video, sidecar and playlist per language (English and Hinglish) (0.6.0); Chinese, filed as `zh-Hans` (0.6.1)
- [x] Shared store for Walker sources: records in Walker's Postgres, several channels, pruned runs, pins, and
  analytics with the sentence at each retention drop (0.7.0)
- [x] Blob access by service principal, no SAS token to renew (0.7.1)
- [x] Platform-neutral publishing; YouTube as its first adapter (2.0.0)
- [x] Walker's words: upload and update send what Walker wrote and a person approved, through `walker publish --json`;
  live videos adopt them one at a time (2.1.0)
- [ ] Blank caption track for Walker videos (waiting on a live check)
- [ ] Thumbnail suggestions
- [ ] Chrome-driven Cloud Console setup
- [ ] Production OAuth app (no weekly re-login)

---

## Contributing

1. Branch per change (`feat/playlist-support`).
2. Keep `SKILL.md` declarative: no hardcoded paths or channel names.
3. Add an example under `examples/` for any new workflow.
4. Dry-run first. Never commit `client_secret*.json` or tokens.

## License

MIT, see [`LICENSE`](LICENSE).

## Acknowledgements

- [`ytstudio-cli`](https://github.com/jdwit/ytstudio-cli) by Jelmer de Wit: the YouTube engine underneath.

-- metatube 0003, the cutover (docs/reference/store-schema.md): every yt_* row and channel moves into the neutral
-- tables in this one transaction, a count check proves the moves, the old tables go, and a read-only yt_video view
-- stays for Walker 1.0.x. compat becomes 2, so a MetaTube 0.7.1 refuses the store before it writes.

-- Writes in flight commit first; new ones wait until this transaction ends, so no write is lost between a copy and
-- its DROP. Reads still pass. (PgStore.migrate takes this same lock before it counts; here it is then a no-op.)
LOCK TABLE metatube.channel, metatube.yt_video, metatube.yt_pin, metatube.yt_playlist, metatube.yt_daily,
  metatube.yt_traffic, metatube.yt_retention IN EXCLUSIVE MODE;

-- A post on one destination. The key is unique among rows not removed; a removed row keeps its post id, its
-- revisions and its analytics. rendition_id is NULL for every upload so far.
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
  CONSTRAINT publication_draft_iff_no_post CHECK ((post_id IS NULL) = (status = 'draft')),
  UNIQUE (platform, post_id));
CREATE UNIQUE INDEX publication_key ON metatube.publication
  (destination_id, subject, series, episode, lang, run_id, short_number, rendition_id) NULLS NOT DISTINCT
  WHERE status <> 'removed';
CREATE INDEX publication_run ON metatube.publication (subject, series, episode, lang, run_id);
CREATE INDEX publication_scheduled ON metatube.publication (platform) WHERE status = 'scheduled';

CREATE TABLE metatube.publication_revision (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  publication_id bigint NOT NULL REFERENCES metatube.publication,
  kind text NOT NULL CHECK (kind IN ('cutover', 'posted', 'edited', 'applied')), post_id text NOT NULL,
  title text, description text, tags text[], platform_meta jsonb NOT NULL, changed text[] NOT NULL,
  at timestamptz NOT NULL DEFAULT now(), by text NOT NULL);

-- A publication that holds a post id keeps it and keeps naming the same post: it is never deleted, its post_id and
-- key never change, its run_id changes only once from '' (run unknown), it goes to 'removed' only inside a
-- transaction that set metatube.remove_post_id to its post id (replace-deleted), and once removed it never changes.
-- A draft is free, except that it stays a draft while it has no post id.
CREATE FUNCTION metatube.publication_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.post_id IS NOT NULL THEN
    IF TG_OP = 'DELETE' THEN
      RAISE EXCEPTION 'metatube: post % cannot be deleted', OLD.post_id;
    END IF;
    IF OLD.status = 'removed' THEN
      RAISE EXCEPTION 'metatube: post % was removed and cannot change', OLD.post_id;
    END IF;
    IF NEW.post_id IS DISTINCT FROM OLD.post_id THEN
      RAISE EXCEPTION 'metatube: post % cannot be changed or removed', OLD.post_id;
    END IF;
    IF NEW.destination_id IS DISTINCT FROM OLD.destination_id OR NEW.platform IS DISTINCT FROM OLD.platform
       OR NEW.subject IS DISTINCT FROM OLD.subject OR NEW.series IS DISTINCT FROM OLD.series
       OR NEW.episode IS DISTINCT FROM OLD.episode OR NEW.lang IS DISTINCT FROM OLD.lang
       OR NEW.short_number IS DISTINCT FROM OLD.short_number OR NEW.rendition_id IS DISTINCT FROM OLD.rendition_id
       OR (OLD.run_id <> '' AND NEW.run_id IS DISTINCT FROM OLD.run_id) THEN
      RAISE EXCEPTION 'metatube: post % cannot be moved to another destination, key or run', OLD.post_id;
    END IF;
    IF NEW.status = 'removed'
       AND coalesce(current_setting('metatube.remove_post_id', true), '') <> OLD.post_id THEN
      RAISE EXCEPTION 'metatube: post % can be removed only by replace-deleted', OLD.post_id;
    END IF;
  ELSIF TG_OP = 'UPDATE' AND NEW.post_id IS NULL AND NEW.status <> 'draft' THEN
    RAISE EXCEPTION 'metatube: draft % has no post id, so its status stays draft', OLD.id;
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER publication_guard BEFORE UPDATE OR DELETE ON metatube.publication
  FOR EACH ROW EXECUTE FUNCTION metatube.publication_guard();

CREATE FUNCTION metatube.publication_no_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'metatube: publication cannot be truncated';
END
$$;

CREATE TRIGGER publication_no_truncate BEFORE TRUNCATE ON metatube.publication
  FOR EACH STATEMENT EXECUTE FUNCTION metatube.publication_no_truncate();

-- The record of a post's metadata: 'posted' when a row gets its post id (one revision, a baseline: changed is
-- empty), 'edited' when a posted row's title, description, tags or platform_meta change (changed names them, in
-- that order). Status, posted_at, url and metadata_updated_at alone write none. by: the writer MetaTube names in
-- metatube.by, else the session's user ('' once a transaction that set it has ended, hence the nullif).
CREATE FUNCTION metatube.publication_revise() RETURNS trigger LANGUAGE plpgsql AS $$
DECLARE
  kind text := 'edited';
  changed text[] := '{}';
BEGIN
  IF NEW.post_id IS NULL THEN
    RETURN NULL;
  END IF;
  IF TG_OP = 'INSERT' OR OLD.post_id IS NULL THEN
    kind := 'posted';
  ELSE
    IF NEW.title IS DISTINCT FROM OLD.title THEN changed := array_append(changed, 'title'); END IF;
    IF NEW.description IS DISTINCT FROM OLD.description THEN changed := array_append(changed, 'description'); END IF;
    IF NEW.tags IS DISTINCT FROM OLD.tags THEN changed := array_append(changed, 'tags'); END IF;
    IF NEW.platform_meta IS DISTINCT FROM OLD.platform_meta THEN
      changed := array_append(changed, 'platform_meta');
    END IF;
    IF cardinality(changed) = 0 THEN
      RETURN NULL;
    END IF;
  END IF;
  INSERT INTO metatube.publication_revision (publication_id, kind, post_id, title, description, tags, platform_meta,
                                             changed, by)
  VALUES (NEW.id, kind, NEW.post_id, NEW.title, NEW.description, NEW.tags, NEW.platform_meta, changed,
          coalesce(nullif(current_setting('metatube.by', true), ''), session_user));
  RETURN NULL;
END
$$;

-- Revisions are append-only.
CREATE FUNCTION metatube.publication_revision_frozen() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'metatube: publication revisions cannot be changed, deleted or truncated';
END
$$;

CREATE TRIGGER publication_revision_frozen BEFORE UPDATE OR DELETE ON metatube.publication_revision
  FOR EACH ROW EXECUTE FUNCTION metatube.publication_revision_frozen();
CREATE TRIGGER publication_revision_no_truncate BEFORE TRUNCATE ON metatube.publication_revision
  FOR EACH STATEMENT EXECUTE FUNCTION metatube.publication_revision_frozen();

-- The moves.

INSERT INTO metatube.destination (platform, account_id, title, added_at)
SELECT 'youtube', channel_id, title, added_at FROM metatube.channel ORDER BY channel_id;

-- The sidecar splits (store-schema.md): title and description move when they are strings, tags when it is a list of
-- strings; video_id is dropped (post_id is the truth); every other key, and a moved key of another type, stays in
-- platform_meta. Status: no video id is a draft; a publish_at with an offset still ahead is scheduled; else live.
INSERT INTO metatube.publication (destination_id, platform, subject, series, episode, lang, run_id, short_number,
                                  rendition_id, post_id, url, status, posted_at, title, description, tags,
                                  platform_meta, metadata_updated_at, created_at)
SELECT d.id, 'youtube', v.subject, v.series, v.episode, v.lang, v.run_id, v.short_number,
       NULL, v.video_id,
       CASE WHEN v.video_id IS NOT NULL THEN 'https://www.youtube.com/watch?v=' || v.video_id END,
       CASE WHEN v.video_id IS NULL THEN 'draft'
            WHEN metatube.ts_or_null(v.sidecar->>'publish_at') > now() THEN 'scheduled'
            ELSE 'live' END,
       coalesce(v.published_at, metatube.ts_or_null(v.sidecar->>'uploaded_at')),
       CASE WHEN f.title THEN v.sidecar->>'title' END,
       CASE WHEN f.description THEN v.sidecar->>'description' END,
       CASE WHEN f.tags THEN ARRAY(SELECT t.value FROM jsonb_array_elements_text(v.sidecar->'tags')
                                   WITH ORDINALITY AS t(value, n) ORDER BY t.n) END,
       v.sidecar - array_remove(ARRAY['video_id', CASE WHEN f.title THEN 'title' END,
                                      CASE WHEN f.description THEN 'description' END,
                                      CASE WHEN f.tags THEN 'tags' END], NULL),
       v.sidecar_updated_at, v.first_seen_at
FROM metatube.yt_video v
JOIN metatube.destination d ON d.platform = 'youtube' AND d.account_id = v.channel_id
CROSS JOIN LATERAL (SELECT
  coalesce(jsonb_typeof(v.sidecar->'title') = 'string', false) AS title,
  coalesce(jsonb_typeof(v.sidecar->'description') = 'string', false) AS description,
  coalesce(jsonb_typeof(v.sidecar->'tags') = 'array'
           AND NOT EXISTS (SELECT 1 FROM jsonb_array_elements(v.sidecar->'tags') e
                           WHERE jsonb_typeof(e) <> 'string'), false) AS tags) f
ORDER BY v.id;

-- Each post's baseline: the values it had at the cutover, dated when its sidecar was last written.
INSERT INTO metatube.publication_revision (publication_id, kind, post_id, title, description, tags, platform_meta,
                                           changed, at, by)
SELECT id, 'cutover', post_id, title, description, tags, platform_meta, '{}', metadata_updated_at,
       'metatube 0003 cutover'
FROM metatube.publication WHERE post_id IS NOT NULL ORDER BY id;

INSERT INTO metatube.pin (destination_id, subject, series, episode, lang, pin_run, blank_caption)
SELECT d.id, p.subject, p.series, p.episode, p.lang, p.pin_run, p.blank_caption
FROM metatube.yt_pin p JOIN metatube.destination d ON d.platform = 'youtube' AND d.account_id = p.channel_id
ORDER BY d.id, p.subject, p.series, p.episode, p.lang;

INSERT INTO metatube.collection (destination_id, platform, subject, series, lang, kind, platform_id, title,
                                 description, platform_meta, added)
SELECT d.id, 'youtube', p.subject, p.series, p.lang, p.kind, p.playlist_id, p.title, p.description,
       jsonb_build_object('privacy', p.privacy), p.added
FROM metatube.yt_playlist p JOIN metatube.destination d ON d.platform = 'youtube' AND d.account_id = p.channel_id
ORDER BY d.id, p.subject, p.series, p.lang, p.kind;

-- Analytics keep every row, a video no publication holds included.
INSERT INTO metatube.publication_daily (platform, post_id, day, views, engaged_views, minutes, avd_s, avp, likes,
                                        shares, comments, subs_gained, fetched_at)
SELECT 'youtube', video_id, day, views, engaged_views, minutes, avd_s, avp, likes, shares, comments, subs_gained,
       fetched_at
FROM metatube.yt_daily ORDER BY video_id, day;

INSERT INTO metatube.publication_traffic (platform, post_id, source, views, start_day, end_day, fetched_at)
SELECT 'youtube', video_id, source, views, start_day, end_day, fetched_at
FROM metatube.yt_traffic ORDER BY video_id, source;

INSERT INTO metatube.publication_retention (platform, post_id, fetched_at, views_at_fetch, points)
SELECT 'youtube', video_id, fetched_at, views_at_fetch, points FROM metatube.yt_retention ORDER BY id;

-- From here on a row that gets a post id, or a posted row whose metadata changes, writes a revision. Created after
-- the moves, so the moved rows have their 'cutover' revision and no 'posted' one.
CREATE TRIGGER publication_revise AFTER INSERT OR UPDATE ON metatube.publication
  FOR EACH ROW EXECUTE FUNCTION metatube.publication_revise();

-- Every row accounted for, or nothing is kept.
DO $$
DECLARE
  c record;
  got bigint;
  want bigint;
BEGIN
  FOR c IN SELECT * FROM (VALUES
      (1, 'destination', 'metatube.destination', 'metatube.channel'),
      (2, 'publication', 'metatube.publication', 'metatube.yt_video'),
      (3, 'publication_revision', 'metatube.publication_revision',
          '(SELECT 1 FROM metatube.yt_video WHERE video_id IS NOT NULL) AS v'),
      (4, 'pin', 'metatube.pin', 'metatube.yt_pin'),
      (5, 'collection', 'metatube.collection', 'metatube.yt_playlist'),
      (6, 'publication_daily', 'metatube.publication_daily', 'metatube.yt_daily'),
      (7, 'publication_traffic', 'metatube.publication_traffic', 'metatube.yt_traffic'),
      (8, 'publication_retention', 'metatube.publication_retention', 'metatube.yt_retention'))
    AS t(n, name, new_rows, old_rows) ORDER BY n
  LOOP
    EXECUTE 'SELECT count(*) FROM ' || c.new_rows INTO got;
    EXECUTE 'SELECT count(*) FROM ' || c.old_rows INTO want;
    IF got <> want THEN
      RAISE EXCEPTION 'metatube cutover: % has % rows, expected %', c.name, got, want;
    END IF;
  END LOOP;
END
$$;

DROP TABLE metatube.yt_daily, metatube.yt_traffic, metatube.yt_retention, metatube.yt_pin, metatube.yt_playlist,
  metatube.yt_video, metatube.channel;
DROP FUNCTION metatube.yt_video_guard(), metatube.yt_video_no_truncate();

-- For Walker 1.0.x only, until the next compat move: the runs MetaTube has scheduled or live on YouTube, by the
-- columns its published() reads. DISTINCT makes the view read-only. It reads publication; it holds nothing.
CREATE VIEW metatube.yt_video AS
  SELECT DISTINCT subject, series, episode, lang, run_id, post_id AS video_id FROM metatube.publication
  WHERE platform = 'youtube' AND status IN ('scheduled', 'live');

UPDATE metatube.schema_version SET version = 3, compat = 2, applied_at = now();

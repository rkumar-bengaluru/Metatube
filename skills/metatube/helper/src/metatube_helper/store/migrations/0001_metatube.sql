-- metatube 0001: MetaTube's records in the shared store, keyed by YouTube channel (docs/reference/store-schema.md).
CREATE SCHEMA IF NOT EXISTS metatube;

CREATE TABLE metatube.schema_version (version integer NOT NULL, compat integer NOT NULL, applied_at timestamptz NOT NULL);
INSERT INTO metatube.schema_version VALUES (1, 1, now());

CREATE TABLE metatube.channel (channel_id text PRIMARY KEY, title text NOT NULL, added_at timestamptz NOT NULL DEFAULT now());

CREATE TABLE metatube.yt_video (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  channel_id text NOT NULL REFERENCES metatube.channel, video_id text UNIQUE,
  subject text NOT NULL, series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL,
  run_id text NOT NULL, short_number integer, sidecar jsonb NOT NULL,
  sidecar_updated_at timestamptz NOT NULL DEFAULT now(), published_at timestamptz,
  first_seen_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE NULLS NOT DISTINCT (channel_id, subject, series, episode, lang, run_id, short_number));

CREATE TABLE metatube.yt_pin (channel_id text NOT NULL REFERENCES metatube.channel, subject text NOT NULL,
  series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL, pin_run text,
  blank_caption boolean NOT NULL DEFAULT false, PRIMARY KEY (channel_id, subject, series, episode, lang));

CREATE TABLE metatube.yt_playlist (channel_id text NOT NULL REFERENCES metatube.channel, subject text NOT NULL,
  series text NOT NULL, lang text NOT NULL, kind text NOT NULL CHECK (kind IN ('episodes', 'shorts')),
  playlist_id text UNIQUE, title text NOT NULL, description text NOT NULL, privacy text NOT NULL,
  added jsonb NOT NULL DEFAULT '[]', PRIMARY KEY (channel_id, subject, series, lang, kind));

CREATE TABLE metatube.yt_daily (video_id text NOT NULL, day date NOT NULL, views bigint, engaged_views bigint,
  minutes double precision, avd_s double precision, avp double precision, likes bigint, shares bigint,
  comments bigint, subs_gained bigint, fetched_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (video_id, day));

CREATE TABLE metatube.yt_traffic (video_id text NOT NULL, source text NOT NULL, views bigint NOT NULL,
  start_day date NOT NULL, end_day date NOT NULL, fetched_at timestamptz NOT NULL DEFAULT now(),
  PRIMARY KEY (video_id, source));

CREATE TABLE metatube.yt_retention (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, video_id text NOT NULL,
  fetched_at timestamptz NOT NULL DEFAULT now(), views_at_fetch bigint, points jsonb NOT NULL);

-- A row that holds a video id keeps it, and keeps naming the same video: it is never deleted, its video_id never
-- changes (except to a new id inside a transaction that set metatube.replace_video_id to the old one, after YouTube
-- said the old video is gone), its key never changes, and its run_id changes only once from '' (run unknown).
CREATE FUNCTION metatube.yt_video_guard() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF OLD.video_id IS NOT NULL THEN
    IF TG_OP = 'DELETE' THEN
      RAISE EXCEPTION 'metatube: the row of video % cannot be deleted', OLD.video_id;
    END IF;
    IF NEW.video_id IS DISTINCT FROM OLD.video_id
       AND (NEW.video_id IS NULL
            OR coalesce(current_setting('metatube.replace_video_id', true), '') <> OLD.video_id) THEN
      RAISE EXCEPTION 'metatube: video % cannot be changed or removed', OLD.video_id;
    END IF;
    IF NEW.channel_id IS DISTINCT FROM OLD.channel_id OR NEW.subject IS DISTINCT FROM OLD.subject
       OR NEW.series IS DISTINCT FROM OLD.series OR NEW.episode IS DISTINCT FROM OLD.episode
       OR NEW.lang IS DISTINCT FROM OLD.lang OR NEW.short_number IS DISTINCT FROM OLD.short_number
       OR (OLD.run_id <> '' AND NEW.run_id IS DISTINCT FROM OLD.run_id) THEN
      RAISE EXCEPTION 'metatube: the row of video % cannot be moved to another channel, video or run', OLD.video_id;
    END IF;
  END IF;
  IF TG_OP = 'DELETE' THEN
    RETURN OLD;
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER yt_video_guard BEFORE UPDATE OR DELETE ON metatube.yt_video
  FOR EACH ROW EXECUTE FUNCTION metatube.yt_video_guard();

CREATE FUNCTION metatube.yt_video_no_truncate() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  RAISE EXCEPTION 'metatube: yt_video cannot be truncated';
END
$$;

CREATE TRIGGER yt_video_no_truncate BEFORE TRUNCATE ON metatube.yt_video
  FOR EACH STATEMENT EXECUTE FUNCTION metatube.yt_video_no_truncate();

-- metatube 0002: the neutral publishing tables, created beside yt_* and read by no one yet (docs/reference/
-- store-schema.md). It creates only: nothing is locked, moved or dropped, and compat stays 1, so a 0.7.1 keeps
-- working on yt_*. publication and publication_revision come with the cutover, 0003; readers tell the cutover by
-- metatube.publication existing.

-- A time counts only with an explicit offset: the pattern of platforms/youtube.py's PUBLISH_AT_RE between ^ and $
-- ([0-9] for \d: ASCII digits only, as re.ASCII). Anything else, an impossible date included, is NULL, so Postgres's
-- own readings (a naive time in the session's TimeZone, 'tomorrow', 'infinity') never reach a status or a time.
CREATE FUNCTION metatube.ts_or_null(t text) RETURNS timestamptz LANGUAGE plpgsql STABLE AS $$
BEGIN
  IF t IS NULL OR t !~ '^[0-9]{4}-[0-9]{2}-[0-9]{2}[T ][0-9]{2}:[0-9]{2}(:[0-9]{2}(\.[0-9]+)?)?(Z|[+-][0-9]{2}:?[0-9]{2})$' THEN
    RETURN NULL;
  END IF;
  RETURN t::timestamptz;
EXCEPTION WHEN data_exception THEN
  RETURN NULL;
END
$$;

CREATE TABLE metatube.destination (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  platform text NOT NULL CHECK (platform IN ('youtube', 'linkedin', 'x', 'instagram', 'facebook')),
  account_id text NOT NULL, title text NOT NULL, added_at timestamptz NOT NULL DEFAULT now(),
  UNIQUE (platform, account_id), UNIQUE (id, platform));

CREATE TABLE metatube.pin (
  destination_id bigint NOT NULL REFERENCES metatube.destination, subject text NOT NULL,
  series text NOT NULL DEFAULT '', episode text NOT NULL DEFAULT '', lang text NOT NULL, pin_run text,
  blank_caption boolean NOT NULL DEFAULT false, PRIMARY KEY (destination_id, subject, series, episode, lang));

CREATE TABLE metatube.collection (
  id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY, destination_id bigint NOT NULL, platform text NOT NULL,
  subject text NOT NULL, series text NOT NULL, lang text NOT NULL,
  kind text NOT NULL CHECK (kind IN ('episodes', 'shorts')), platform_id text,
  title text NOT NULL, description text NOT NULL, platform_meta jsonb NOT NULL DEFAULT '{}',
  added jsonb NOT NULL DEFAULT '[]',
  FOREIGN KEY (destination_id, platform) REFERENCES metatube.destination (id, platform),
  UNIQUE (destination_id, subject, series, lang, kind), UNIQUE (platform, platform_id));

-- Analytics are the platform's numbers about one post, keyed by (platform, post_id), with no foreign key.
CREATE TABLE metatube.publication_daily (platform text NOT NULL, post_id text NOT NULL, day date NOT NULL,
  views bigint, engaged_views bigint, minutes double precision, avd_s double precision, avp double precision,
  likes bigint, shares bigint, comments bigint, subs_gained bigint,
  fetched_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (platform, post_id, day));
CREATE TABLE metatube.publication_traffic (platform text NOT NULL, post_id text NOT NULL, source text NOT NULL,
  views bigint NOT NULL, start_day date NOT NULL, end_day date NOT NULL,
  fetched_at timestamptz NOT NULL DEFAULT now(), PRIMARY KEY (platform, post_id, source));
CREATE TABLE metatube.publication_retention (id bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
  platform text NOT NULL, post_id text NOT NULL, fetched_at timestamptz NOT NULL DEFAULT now(),
  views_at_fetch bigint, points jsonb NOT NULL);

UPDATE metatube.schema_version SET version = 2, applied_at = now();

-- metatube 0004, Walker's words (docs/reference/store-schema.md): which words a publication publishes, MetaTube's
-- drafts or Walker's publish.yaml, and a trigger that keeps Walker's words from being overwritten by any writer but
-- MetaTube's Walker path. Additive: every existing row is 'metatube'; compat stays 2.

ALTER TABLE metatube.publication ADD COLUMN words text NOT NULL DEFAULT 'metatube'
  CHECK (words IN ('metatube', 'walker'));

-- On a row whose words are Walker's (before or after the update), title, description and tags change only inside a
-- transaction that set metatube.words_writer to 'walker' (MetaTube's Walker path). Everything else (platform_meta,
-- status, the words marker itself) is left to the guard.
CREATE FUNCTION metatube.publication_walker_words() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
  IF (OLD.words = 'walker' OR NEW.words = 'walker')
     AND (NEW.title IS DISTINCT FROM OLD.title OR NEW.description IS DISTINCT FROM OLD.description
          OR NEW.tags IS DISTINCT FROM OLD.tags)
     AND coalesce(current_setting('metatube.words_writer', true), '') <> 'walker' THEN
    RAISE EXCEPTION 'metatube: post % publishes Walker''s words; change them in Walker',
      coalesce(OLD.post_id, NEW.post_id, '(draft)');
  END IF;
  RETURN NEW;
END
$$;

CREATE TRIGGER publication_walker_words BEFORE UPDATE ON metatube.publication
  FOR EACH ROW EXECUTE FUNCTION metatube.publication_walker_words();

UPDATE metatube.schema_version SET version = 4, applied_at = now();

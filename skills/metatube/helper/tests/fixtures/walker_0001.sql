-- Copied verbatim from Walker 1.0.0 (feat/store, 6226622) src/walker/store/migrations/0001_walker.sql; store-schema.md: schema version 1, compat 1.
-- walker 0001: the tables walker sync, walker approve and walker spend add write.
CREATE SCHEMA IF NOT EXISTS walker;

CREATE TABLE walker.schema_version (
    version    integer     NOT NULL,
    compat     integer     NOT NULL,
    applied_at timestamptz NOT NULL
);
INSERT INTO walker.schema_version (version, compat, applied_at) VALUES (1, 1, now());

CREATE TABLE walker.subject (
    id       integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    name     text NOT NULL UNIQUE,
    repo_url text
);

CREATE TABLE walker.owner (
    id             integer GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_id     integer NOT NULL REFERENCES walker.subject (id),
    series         text    NOT NULL DEFAULT '',
    episode        text    NOT NULL DEFAULT '',
    series_title   text,
    episode_number integer,
    UNIQUE (subject_id, series, episode)
);

CREATE TABLE walker.run (
    id             bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    owner_id       integer     NOT NULL REFERENCES walker.owner (id),
    lang           text        NOT NULL,
    run_id         text        NOT NULL,
    machine        text        NOT NULL,
    walker_version text        NOT NULL,
    started_at     timestamptz NOT NULL,
    synced_at      timestamptz,
    cost_usd       double precision,
    data           jsonb       NOT NULL DEFAULT '{}'::jsonb,
    UNIQUE (owner_id, lang, run_id)
);

CREATE TABLE walker.run_doc (
    id         bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id     bigint      NOT NULL REFERENCES walker.run (id) ON DELETE CASCADE,
    name       text        NOT NULL,
    body       jsonb       NOT NULL,
    sha256     text        NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    machine    text        NOT NULL,
    UNIQUE (run_id, name)
);

CREATE TABLE walker.stored_file (
    id        bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id    bigint      NOT NULL REFERENCES walker.run (id) ON DELETE CASCADE,
    role      text        NOT NULL,
    rel_path  text        NOT NULL,
    bytes     bigint      NOT NULL,
    sha256    text        NOT NULL,
    blob_key  text        NOT NULL,
    stored_at timestamptz NOT NULL DEFAULT now(),
    machine   text        NOT NULL,
    UNIQUE (run_id, rel_path)
);

CREATE TABLE walker.short (
    id      bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    run_id  bigint NOT NULL REFERENCES walker.run (id) ON DELETE CASCADE,
    number  integer NOT NULL,
    title   text    NOT NULL,
    hook    text    NOT NULL,
    why     text    NOT NULL,
    from_s  double precision,
    to_s    double precision,
    frame   jsonb,
    seconds double precision,
    file_id bigint REFERENCES walker.stored_file (id) ON DELETE SET NULL,
    UNIQUE (run_id, number)
);

CREATE TABLE walker.gates (
    owner_id   integer PRIMARY KEY REFERENCES walker.owner (id),
    doc        jsonb       NOT NULL,
    revision   integer     NOT NULL,
    updated_at timestamptz NOT NULL DEFAULT now(),
    machine    text        NOT NULL
);

CREATE TABLE walker.spend (
    id          bigint GENERATED ALWAYS AS IDENTITY PRIMARY KEY,
    subject_id  integer NOT NULL REFERENCES walker.subject (id),
    machine     text    NOT NULL,
    line_sha256 text    NOT NULL,
    occurrence  integer NOT NULL,
    ts          timestamptz,
    step        text,
    usd         double precision,
    calls       integer,
    tokens_in   bigint,
    tokens_out  bigint,
    source      text,
    UNIQUE (subject_id, machine, line_sha256, occurrence)
);

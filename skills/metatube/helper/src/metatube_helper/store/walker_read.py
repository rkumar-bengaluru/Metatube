"""Walker's runs as its `walker` schema holds them, read against Walker's `docs/reference/store-schema.md` only
(schema version 1, compat 1): natural keys, synced rows only, `stored_file`, `short`, `run_doc` `timeline`, and
whether a run has a `run_doc` named `publish`."""

from __future__ import annotations

from dataclasses import dataclass, field
from datetime import datetime

from metatube_helper.store.keys import YtKey

_OWNER = ("FROM walker.run r JOIN walker.owner o ON o.id = r.owner_id JOIN walker.subject s ON s.id = o.subject_id "
          "WHERE s.name = %s AND o.series = %s AND o.episode = %s AND r.synced_at IS NOT NULL")


@dataclass
class StoredFile:
    role: str
    rel_path: str
    bytes: int
    sha256: str
    blob_key: str


@dataclass
class StoredShort:
    number: int
    title: str
    hook: str
    why: str
    start: float | None
    end: float | None
    rel_path: str | None  # its stored `video/shorts/...mp4`, None when the file is not stored


@dataclass
class WalkerRun:
    key: YtKey  # short_number None
    started_at: datetime
    files: list[StoredFile] = field(default_factory=list)
    shorts: list[StoredShort] = field(default_factory=list)

    def file(self, role: str) -> StoredFile | None:
        """The first file of a role by path (`video`: the cut, as Walker picks it, other than an old explainer)."""
        found = [f for f in self.files if f.role == role]
        if role == "video":
            found = [f for f in found if not f.rel_path.endswith("/explainer.mp4")] or found
        return min(found, key=lambda f: f.rel_path) if found else None

    def file_at(self, rel_path: str) -> StoredFile | None:
        return next((f for f in self.files if f.rel_path == rel_path), None)


def runs(store, subject: str, series: str, episode: str, lang: str | None) -> list[WalkerRun]:
    """The owner's synced runs (of one language, or all), by `started_at` then `run_id`, with their files and Shorts,
    read in one snapshot."""
    params: list = [subject, series, episode]
    where = _OWNER
    if lang is not None:
        where += " AND r.lang = %s"
        params.append(lang)
    with store.snapshot() as cur:
        cur.execute(f"SELECT r.id, r.lang, r.run_id, r.started_at {where} ORDER BY r.started_at, r.run_id", params)
        rows = cur.fetchall()
        ids = [r[0] for r in rows]
        out = {rid: WalkerRun(YtKey(subject, series, episode, lg, run_id, None), started)
               for rid, lg, run_id, started in rows}
        if ids:
            cur.execute("SELECT run_id, role, rel_path, bytes, sha256, blob_key FROM walker.stored_file "
                        "WHERE run_id = ANY(%s) ORDER BY rel_path", (ids,))
            for rid, role, rel, size, sha, blob in cur.fetchall():
                out[rid].files.append(StoredFile(role, rel, size, sha, blob))
            cur.execute("SELECT sh.run_id, sh.number, sh.title, sh.hook, sh.why, sh.from_s, sh.to_s, f.rel_path "
                        "FROM walker.short sh LEFT JOIN walker.stored_file f ON f.id = sh.file_id "
                        "WHERE sh.run_id = ANY(%s) ORDER BY sh.number", (ids,))
            for rid, number, title, hook, why, start, end, rel in cur.fetchall():
                out[rid].shorts.append(StoredShort(number, title, hook, why, start, end, rel))
    return [out[i] for i in ids]


def timeline(store, key: YtKey) -> dict | None:
    """The run's `timeline` document as stored (placeholders `{render}`/`{video}` left as they are); None without."""
    with store.snapshot() as cur:
        cur.execute("SELECT d.body FROM walker.run_doc d JOIN walker.run r ON r.id = d.run_id "
                    "JOIN walker.owner o ON o.id = r.owner_id JOIN walker.subject s ON s.id = o.subject_id "
                    "WHERE s.name = %s AND o.series = %s AND o.episode = %s AND r.synced_at IS NOT NULL "
                    "AND r.lang = %s AND r.run_id = %s AND d.name = 'timeline'",
                    (key.subject, key.series, key.episode, key.lang, key.run_id))
        row = cur.fetchone()
    return row[0] if row else None


def langs(store, subject: str, series: str) -> set[str]:
    """The languages with a synced run anywhere in the subject's series (or single walker, series '')."""
    with store.snapshot() as cur:
        cur.execute("SELECT DISTINCT r.lang FROM walker.run r JOIN walker.owner o ON o.id = r.owner_id "
                    "JOIN walker.subject s ON s.id = o.subject_id "
                    "WHERE s.name = %s AND o.series = %s AND r.synced_at IS NOT NULL", (subject, series))
        return {r[0] for r in cur.fetchall()}


def has_publish_doc(store, key: YtKey) -> bool:
    """Whether the run is synced with a `publish` document (Walker 2.7.0's publishing record): such a run was made for
    Walker's words."""
    with store.snapshot() as cur:
        cur.execute("SELECT EXISTS (SELECT 1 FROM walker.run_doc d JOIN walker.run r ON r.id = d.run_id "
                    "JOIN walker.owner o ON o.id = r.owner_id JOIN walker.subject s ON s.id = o.subject_id "
                    "WHERE s.name = %s AND o.series = %s AND o.episode = %s AND r.synced_at IS NOT NULL "
                    "AND r.lang = %s AND r.run_id = %s AND d.name = 'publish')",
                    (key.subject, key.series, key.episode, key.lang, key.run_id))
        return bool(cur.fetchone()[0])

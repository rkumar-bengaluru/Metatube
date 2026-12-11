"""Seed Walker's tables and the container as Walker's sync leaves them (store-schema.md), for the store tests."""

import hashlib
from datetime import UTC, datetime

import psycopg


def role_of(rel: str) -> str:
    if rel.startswith("video/shorts/"):
        return "short" if rel.endswith(".mp4") else "short_srt"
    if rel.startswith("video/cinematic/"):
        return "cinematic" if rel.endswith(".mp4") else "cinematic_srt"
    if rel.startswith("video/") and rel.count("/") == 1:
        return "video" if rel.endswith(".mp4") else "srt" if rel.endswith(".srt") else "file"
    return "file"


def sha(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def blob_key(digest: str) -> str:
    return f"sha256/{digest[:2]}/{digest}"


def started(run_id: str) -> datetime:
    return datetime.strptime(run_id, "%Y%m%d-%H%M%S").replace(tzinfo=UTC)


def seed_walker_run(conn, subject: str, series: str, episode: str, lang: str, run_id: str,
                    files: dict[str, bytes] | None = None, shorts=(), timeline=None, started_at=None,
                    synced: bool = True) -> dict[str, str]:
    """One run with its files (rel_path -> bytes), Shorts (dicts: number, title, hook, why, from_s, to_s, rel_path)
    and timeline document. `conn` is a URL or a connection. Returns rel_path -> sha256."""
    files = files or {}
    own = isinstance(conn, str)
    c = psycopg.connect(conn, autocommit=True) if own else conn
    try:
        with c.transaction():
            cur = c.cursor()
            cur.execute("INSERT INTO walker.subject (name) VALUES (%s) ON CONFLICT (name) DO NOTHING", (subject,))
            cur.execute("SELECT id FROM walker.subject WHERE name = %s", (subject,))
            sid = cur.fetchone()[0]
            cur.execute("INSERT INTO walker.owner (subject_id, series, episode) VALUES (%s, %s, %s) "
                        "ON CONFLICT DO NOTHING", (sid, series, episode))
            cur.execute("SELECT id FROM walker.owner WHERE subject_id = %s AND series = %s AND episode = %s",
                        (sid, series, episode))
            oid = cur.fetchone()[0]
            cur.execute("INSERT INTO walker.run (owner_id, lang, run_id, machine, walker_version, started_at, "
                        "synced_at) VALUES (%s, %s, %s, 'm1', '1.0.0', %s, %s) RETURNING id",
                        (oid, lang, run_id, started_at or started(run_id), datetime.now(UTC) if synced else None))
            rid = cur.fetchone()[0]
            shas, ids = {}, {}
            for rel, data in files.items():
                d = sha(data)
                shas[rel] = d
                cur.execute("INSERT INTO walker.stored_file (run_id, role, rel_path, bytes, sha256, blob_key, machine) "
                            "VALUES (%s, %s, %s, %s, %s, %s, 'm1') RETURNING id",
                            (rid, role_of(rel), rel, len(data), d, blob_key(d)))
                ids[rel] = cur.fetchone()[0]
            for s in shorts:
                cur.execute("INSERT INTO walker.short (run_id, number, title, hook, why, from_s, to_s, file_id) "
                            "VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                            (rid, s["number"], s.get("title", ""), s.get("hook", ""), s.get("why", ""),
                             s.get("from_s"), s.get("to_s"), ids.get(s.get("rel_path"))))
            if timeline is not None:
                cur.execute("INSERT INTO walker.run_doc (run_id, name, body, sha256, machine) "
                            "VALUES (%s, 'timeline', %s, 'x', 'm1')", (rid, psycopg.types.json.Jsonb(timeline)))
    finally:
        if own:
            c.close()
    return shas


def seed_blobs(conn_str: str, container: str, files: dict[str, bytes]) -> None:
    """Upload each file's bytes under its content key, with Walker's metadata."""
    from azure.storage.blob import ContainerClient

    client = ContainerClient.from_connection_string(conn_str, container)
    for data in files.values():
        d = sha(data)
        client.get_blob_client(blob_key(d)).upload_blob(data, overwrite=True,
                                                        metadata={"sha256": d, "bytes": str(len(data))})

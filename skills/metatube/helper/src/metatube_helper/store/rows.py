"""The `metatube` schema's client: migrations, the version checks of `metatube` and `walker`, and MetaTube's rows.

psycopg is imported only inside functions, when a connection is made. A Postgres message is never echoed (it can
carry the URL): errors name the variable or the SQLSTATE class."""

from __future__ import annotations

import re
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from metatube_helper.store.settings import StoreError

MIGRATIONS = Path(__file__).parent / "migrations"
COMPAT = 1
NEEDS = len(list(MIGRATIONS.glob("[0-9]*.sql")))
WALKER_NEEDS = 1
WALKER_COMPAT = 1
SCHEMAS = ("metatube", "walker")

MIGRATE = "run metatube-helper store migrate"
WALKER_MIGRATE = "run walker store migrate"

# SQLSTATE classes, for a refusal message that says what kind of error it was and nothing of its text
_SQLSTATE_CLASSES = {
    "08": "connection exception", "22": "data exception", "23": "integrity constraint violation",
    "25": "invalid transaction state", "28": "invalid authorization", "40": "transaction rollback",
    "42": "syntax error or access rule violation", "53": "insufficient resources", "54": "program limit exceeded",
    "55": "object not in prerequisite state", "57": "operator intervention", "P0": "PL/pgSQL error",
    "XX": "internal error",
}


def migration_files() -> list[tuple[int, Path]]:
    return sorted((int(p.name.split("_")[0]), p) for p in MIGRATIONS.glob("[0-9]*.sql"))


def metatube_problem(found: tuple[int, int] | None) -> tuple[str, str] | None:
    """(why, next step) when the `metatube` schema is not usable by this MetaTube, else None."""
    if found is None:
        return "the metatube schema is missing", MIGRATE
    version, compat = found
    if compat != COMPAT:
        return (f"the metatube schema is compat {compat}, this MetaTube reads compat {COMPAT}",
                "update MetaTube (another, incompatible release migrated the store)")
    if version < NEEDS:
        return f"the metatube schema is version {version}, this MetaTube needs {NEEDS} or newer", MIGRATE
    return None


def walker_problem(found: tuple[int, int] | None) -> tuple[str, str] | None:
    """(why, next step) when Walker's `walker` schema is not one this MetaTube reads (store-schema.md), else None."""
    if found is None:
        return "the walker schema is missing", WALKER_MIGRATE
    version, compat = found
    if compat != WALKER_COMPAT:
        return (f"the walker schema is compat {compat}, this MetaTube reads compat {WALKER_COMPAT}",
                "update MetaTube, or use a Walker of compat 1 (walker store migrate cannot go back)"
                if compat > WALKER_COMPAT else WALKER_MIGRATE)
    if version < WALKER_NEEDS:
        return f"the walker schema is version {version}, this MetaTube needs {WALKER_NEEDS} or newer", WALKER_MIGRATE
    return None


def _sqlstate_class(sqlstate: str | None) -> str:
    code = (sqlstate or "")[:2]
    return _SQLSTATE_CLASSES.get(code, f"SQLSTATE class {code or 'unknown'}")


_KEY_DETAIL = re.compile(r"Key \((?P<col>[a-z_]+)\)=\((?P<val>[^)]*)\)")


def plain_error(e: Exception, profile: str | None = None) -> StoreError:
    """A plain message for a refused write: an unregistered channel, a video id held by another row, the trigger's
    own refusal; anything else names only its SQLSTATE class."""
    import psycopg.errors as pe

    detail = getattr(getattr(e, "diag", None), "message_detail", None) or ""
    m = _KEY_DETAIL.search(detail)
    col, val = (m.group("col"), m.group("val")) if m else (None, None)
    if isinstance(e, pe.ForeignKeyViolation) and col == "channel_id":
        return StoreError(f"channel {val} is not registered; run channel register --profile {profile or '<profile>'}")
    if isinstance(e, pe.UniqueViolation) and col == "video_id":
        return StoreError(f"video {val} is already recorded for another video")
    if isinstance(e, pe.RaiseException):
        text = getattr(getattr(e, "diag", None), "message_primary", None) or ""
        if text.startswith("metatube: "):  # the guard trigger's own words: video ids only
            return StoreError(text.removeprefix("metatube: "))
    return StoreError(f"the store refused the write ({_sqlstate_class(getattr(e, 'sqlstate', None))})")


class PgStore:
    """One connection per instance, opened when first needed: autocommit for reads, a transaction per write."""

    def __init__(self, url: str):
        self.url = url
        self._conn = None

    def open(self):
        """The instance's connection (autocommit), opened when there is none or it was closed."""
        if self._conn is None or self._conn.closed:
            import psycopg

            try:
                # keepalives: a connection held across a long upload (its advisory lock) is noticed when it dies
                conn = psycopg.connect(self.url, connect_timeout=10, keepalives=1, keepalives_idle=30,
                                       keepalives_interval=10, keepalives_count=3)
            except psycopg.Error as e:
                # the message can carry the URL's host, user or password: name the variable, not the value
                raise StoreError("cannot connect to the shared store's database: check WALKER_STORE_URL, the network "
                                 f"and the server's firewall ({type(e).__name__})") from None
            conn.autocommit = True
            self._conn = conn
        return self._conn

    def close(self) -> None:
        if self._conn is not None:
            try:
                self._conn.close()
            finally:
                self._conn = None

    def _read(self, work):
        """`work(conn)` on the instance's connection; a database error becomes a StoreError naming its class."""
        import psycopg

        conn = self.open()
        try:
            return work(conn)
        except psycopg.Error as e:
            raise StoreError(f"the store refused a read ({_sqlstate_class(e.sqlstate)}; {type(e).__name__})") from None

    @contextmanager
    def snapshot(self) -> Iterator:
        """One `REPEATABLE READ` read transaction (a reader never sees half a Walker sync); yields its cursor. A
        database error becomes a StoreError naming its class."""
        import psycopg

        conn = self.open()
        try:
            with conn.transaction():
                with conn.cursor() as cur:
                    cur.execute("SET TRANSACTION ISOLATION LEVEL REPEATABLE READ")
                    yield cur
        except psycopg.Error as e:
            raise StoreError(f"the store refused a read ({_sqlstate_class(e.sqlstate)}; {type(e).__name__})") from None

    @contextmanager
    def transaction(self) -> Iterator:
        """One write transaction on the instance's connection; yields its cursor. psycopg errors pass through (map a
        refused write with `plain_error`)."""
        conn = self.open()
        with conn.transaction():
            with conn.cursor() as cur:
                yield cur

    def try_lock(self, name: str) -> bool:
        """A session advisory lock on `name` (held until `unlock` or the connection closes); False when taken."""
        return bool(self._read(lambda c: c.execute("SELECT pg_try_advisory_lock(hashtext(%s))", (name,)).fetchone()[0]))

    def holds_lock(self, name: str) -> bool:
        """True while this session still holds `try_lock`'s lock on `name` (a dropped connection lets go of it)."""
        sql = ("SELECT EXISTS (SELECT 1 FROM pg_locks WHERE locktype = 'advisory' AND pid = pg_backend_pid() AND "
               "granted AND objsubid = 1 AND ((classid::bigint << 32) | objid::bigint) = hashtext(%s)::bigint)")
        return bool(self._read(lambda c: c.execute(sql, (name,)).fetchone()[0]))

    def unlock(self, name: str) -> None:
        """Let go of `try_lock`'s lock; quiet when the connection is gone (Postgres let go of it then)."""
        try:
            self._read(lambda c: c.execute("SELECT pg_advisory_unlock(hashtext(%s))", (name,)))
        except StoreError:
            pass

    # -- versions and migrations ------------------------------------------------------------------------------

    @staticmethod
    def _version(cur, name: str) -> tuple[int, int] | None:
        if name not in SCHEMAS:
            raise ValueError(f"unknown schema {name!r}")
        cur.execute("SELECT to_regclass(%s)", (f"{name}.schema_version",))
        if cur.fetchone()[0] is None:
            return None
        cur.execute(f"SELECT version, compat FROM {name}.schema_version ORDER BY version DESC LIMIT 1")
        row = cur.fetchone()
        return (row[0], row[1]) if row else None

    def schema(self, name: str) -> tuple[int, int] | None:
        """(version, compat) of the `metatube` or `walker` schema; None when it was never migrated."""
        return self._read(lambda conn: self._version(conn.cursor(), name))

    def check(self) -> None:
        """Refuse a `metatube` schema MetaTube cannot use, and a `walker` schema it cannot read."""
        for name, problem in (("metatube", metatube_problem), ("walker", walker_problem)):
            found = problem(self.schema(name))
            if found:
                raise StoreError(f"{found[0]}; {found[1]}")

    def migrate(self) -> list[int]:
        """Apply the migration files the store lacks, each in one transaction, under an advisory lock so two machines
        migrating at once apply each file once. Returns the numbers applied."""
        import psycopg

        conn = self.open()
        applied: list[int] = []
        try:
            conn.execute("SELECT pg_advisory_lock(hashtext('metatube.migrate'))")
            try:
                found = self._version(conn.cursor(), "metatube")
                if found and found[1] != COMPAT:
                    why, step = metatube_problem(found)
                    raise StoreError(f"{why}; {step}")
                have = found[0] if found else 0
                for number, path in migration_files():
                    if number <= have:
                        continue
                    with conn.transaction():
                        conn.execute(path.read_text(encoding="utf-8"))
                        if number > 1:
                            conn.execute("UPDATE metatube.schema_version SET version = %s, applied_at = now()",
                                         (number,))
                    applied.append(number)
            finally:
                try:
                    conn.execute("SELECT pg_advisory_unlock(hashtext('metatube.migrate'))")
                except Exception:  # a dropped connection released the lock; keep the real error
                    pass
        except psycopg.Error as e:
            raise StoreError(f"the migration failed ({_sqlstate_class(e.sqlstate)}; {type(e).__name__})") from None
        return applied

    # -- channels ---------------------------------------------------------------------------------------------

    def register_channel(self, channel_id: str, title: str) -> None:
        """Record a channel, or refresh its title."""
        import psycopg

        try:
            with self.transaction() as cur:
                cur.execute("INSERT INTO metatube.channel (channel_id, title) VALUES (%s, %s) "
                            "ON CONFLICT (channel_id) DO UPDATE SET title = EXCLUDED.title", (channel_id, title))
        except psycopg.Error as e:
            raise plain_error(e) from None

    def channels(self) -> dict[str, str]:
        """Registered channels: id -> title."""
        def work(conn):
            cur = conn.cursor()
            cur.execute("SELECT channel_id, title FROM metatube.channel ORDER BY channel_id")
            return {cid: title for cid, title in cur.fetchall()}

        return self._read(work)

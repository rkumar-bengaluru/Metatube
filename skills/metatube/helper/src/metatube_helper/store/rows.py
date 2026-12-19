"""The `metatube` schema's client: migrations, the version checks of `metatube` and `walker`, and MetaTube's rows.

psycopg is imported only inside functions, when a connection is made. A Postgres message is never echoed (it can
carry the URL): errors name the variable or the SQLSTATE class."""

from __future__ import annotations

import importlib.metadata
import re
import socket
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from metatube_helper.store.settings import StoreError

MIGRATIONS = Path(__file__).parent / "migrations"
COMPAT = 2
CUTOVER = 3  # the migration file that moves yt_* into the neutral tables and moves compat from 1 to 2
NEEDS = len(list(MIGRATIONS.glob("[0-9]*.sql")))
WALKER_NEEDS = 1
WALKER_COMPAT = 1
SCHEMAS = ("metatube", "walker")

MIGRATE = "run metatube-helper store migrate"
BUSY = "another MetaTube is writing to the store; try again"


def _by() -> str:
    try:
        version = importlib.metadata.version("metatube-helper")
    except importlib.metadata.PackageNotFoundError:
        version = "unknown"
    return f"metatube-helper {version} on {socket.gethostname()}"


# who writes: set as `metatube.by` in every write transaction, read by publication revisions
BY = _by()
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
    if compat == 1 and version < CUTOVER:
        return "the metatube schema is from before MetaTube 2.0's cutover (compat 1)", MIGRATE
    if compat != COMPAT:
        return (f"the metatube schema is compat {compat}, this MetaTube reads compat {COMPAT}",
                "update MetaTube (another, incompatible release migrated the store)")
    if version < NEEDS:
        return f"the metatube schema is version {version}, this MetaTube needs {NEEDS} or newer", MIGRATE
    return None


def _refuse_unmigratable(found: tuple[int, int] | None) -> None:
    """Refuse a store `migrate` must not touch: one of another compat, except compat 1 while the cutover is pending."""
    if found and found[1] != COMPAT and not (found[1] == 1 and found[0] < CUTOVER):
        why, step = metatube_problem(found)
        raise StoreError(f"{why}; {step}")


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


# `Key (video_id)=(X)`, or a composite key: `Key (platform, post_id)=(youtube, X)`
_KEY_DETAIL = re.compile(r"Key \((?P<cols>[a-z_]+(?:, [a-z_]+)*)\)=\((?P<vals>[^)]*)\)")
DRAFT_IFF_NO_POST = "a publication without a post id is a draft, and one with a post id is not"
# The trigger publication_walker_words' refusal (0004_words.sql), after its "metatube: post <post_id> ".
WALKER_WORDS_REFUSAL = "publishes Walker's words; change them in Walker"


class WalkerWordsError(StoreError):
    """The trigger refused a change to the title, description or tags of a row that publishes Walker's words."""


def _key(detail: str) -> dict[str, str]:
    """The columns and values a key violation's detail names; empty when it names none."""
    m = _KEY_DETAIL.search(detail)
    if not m:
        return {}
    cols = m.group("cols").split(", ")
    vals = m.group("vals").split(", ", len(cols) - 1)
    return dict(zip(cols, vals, strict=False)) if len(vals) == len(cols) else {}


def plain_error(e: Exception, profile: str | None = None) -> StoreError:
    """A plain message for a refused write: an unregistered channel, a post or playlist id held by another row, a
    publication's status against its post id, the trigger's own refusal; anything else names only its SQLSTATE
    class."""
    import psycopg.errors as pe

    diag = getattr(e, "diag", None)
    key = _key(getattr(diag, "message_detail", None) or "")
    if isinstance(e, pe.ForeignKeyViolation) and set(key) == {"channel_id"}:
        return StoreError(f"channel {key['channel_id']} is not registered; "
                          f"run channel register --profile {profile or '<profile>'}")
    if isinstance(e, pe.UniqueViolation):
        for col in ("video_id", "post_id"):  # the post's own key, alone or with its platform
            if set(key) in ({col}, {"platform", col}):
                return StoreError(f"video {key[col]} is already recorded for another video")
        if set(key) == {"platform", "platform_id"}:
            return StoreError(f"playlist {key['platform_id']} is already recorded for another series")
    if isinstance(e, pe.CheckViolation) and getattr(diag, "constraint_name", None) == "publication_draft_iff_no_post":
        return StoreError(DRAFT_IFF_NO_POST)
    if isinstance(e, pe.RaiseException):
        text = getattr(getattr(e, "diag", None), "message_primary", None) or ""
        if text.startswith("metatube: "):  # the guard trigger's own words: video ids only
            plain = text.removeprefix("metatube: ")
            return WalkerWordsError(plain) if plain.endswith(WALKER_WORDS_REFUSAL) else StoreError(plain)
    return StoreError(f"the store refused the write ({_sqlstate_class(getattr(e, 'sqlstate', None))})")


def migrate_error(e: Exception) -> StoreError:
    """A failed migration: a lock not granted in time (55P03) or a deadlock (40P01) is another writer; the cutover's
    count check says its own words (counts only); anything else names its SQLSTATE class. The transaction rolled back
    either way, so the store is as it was."""
    sqlstate = getattr(e, "sqlstate", None)
    if sqlstate in ("55P03", "40P01"):
        return StoreError(BUSY)
    text = getattr(getattr(e, "diag", None), "message_primary", None) or ""
    if sqlstate == "P0001" and text.startswith("metatube cutover: "):
        return StoreError(text)
    return StoreError(f"the migration failed ({_sqlstate_class(sqlstate)}; {type(e).__name__})")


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
        """One write transaction on the instance's connection, its writer named in `metatube.by`; yields its cursor.
        psycopg errors pass through (map a refused write with `plain_error`)."""
        conn = self.open()
        with conn.transaction():
            with conn.cursor() as cur:
                cur.execute("SELECT set_config('metatube.by', %s, true)", (BY,))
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

    @staticmethod
    def _pending(found: tuple[int, int] | None) -> list[tuple[int, Path]]:
        have = found[0] if found else 0
        return [(number, path) for number, path in migration_files() if number > have]

    def migrate(self, lock_timeout: str = "30s") -> dict:
        """Apply the migration files the store lacks, all in one transaction, under an advisory lock so two machines
        migrating at once apply each file once. `lock_timeout` bounds each lock request inside it. Returns
        `{"applied": [numbers]}`, with `"cutover": {"before", "after", "notes"}` when 0003 ran."""
        import psycopg

        conn = self.open()
        report = None
        try:
            conn.execute("SELECT pg_advisory_lock(hashtext('metatube.migrate'))")
            try:
                found = self._version(conn.cursor(), "metatube")
                _refuse_unmigratable(found)
                pending = self._pending(found)
                if pending:
                    report = self._apply_pending(conn, pending, lock_timeout)
            finally:
                try:
                    conn.execute("SELECT pg_advisory_unlock(hashtext('metatube.migrate'))")
                except Exception:  # a dropped connection released the lock; keep the real error
                    pass
        except psycopg.Error as e:
            raise migrate_error(e) from None
        result: dict = {"applied": [number for number, _ in pending]}
        if report is not None:
            result["cutover"] = report
        return result

    def _apply_pending(self, conn, files: list[tuple[int, Path]], lock_timeout: str) -> dict | None:
        """Run `files` in order in one transaction on the connection's own `transaction()` (not `PgStore.transaction`:
        `metatube.by` stays unset), with `lock_timeout` local to it. Each file sets its own version; the runner's
        update after each is the same value. Before the cutover it takes 0003's lock and reads the counts and notes,
        after it the counts again: the cutover's report, returned (None when the cutover was not among the files)."""
        from metatube_helper.store import cutover

        report = None
        with conn.transaction():
            conn.execute("SELECT set_config('lock_timeout', %s, true)", (lock_timeout,))
            for number, path in files:
                if number == CUTOVER:
                    cur = conn.cursor()
                    cur.execute(cutover.LOCK)
                    report = {"before": cutover.counts(cur), "notes": cutover.notes(cur)}
                conn.execute(path.read_text(encoding="utf-8"))
                if number > 1:
                    conn.execute("UPDATE metatube.schema_version SET version = %s, applied_at = now()", (number,))
            if report is not None:
                report = {"before": report["before"], "after": cutover.counts(conn.cursor()), "notes": report["notes"]}
        return report

    def preview(self) -> dict:
        """What `migrate` would do, read in one read-only snapshot: no lock taken, no file run. `{"would_apply":
        [numbers]}`, with `"cutover": {"before", "would_become", "notes"}` while 0003 is pending on a store that has
        the old tables."""
        from datetime import UTC, datetime

        from metatube_helper.store import cutover

        with self.snapshot() as cur:
            cur.execute("SET TRANSACTION READ ONLY")
            found = self._version(cur, "metatube")
            _refuse_unmigratable(found)
            pending = [number for number, _ in self._pending(found)]
            out: dict = {"would_apply": pending}
            if CUTOVER in pending and cutover.before_cutover(cur):
                out["cutover"] = cutover.preview(cur, datetime.now(UTC))
        return out

    # -- destinations -----------------------------------------------------------------------------------------

    def register_destination(self, platform: str, account_id: str, title: str) -> int:
        """Record an account on a platform, or refresh its title; returns its id."""
        import psycopg

        try:
            with self.transaction() as cur:
                cur.execute("INSERT INTO metatube.destination (platform, account_id, title) VALUES (%s, %s, %s) "
                            "ON CONFLICT (platform, account_id) DO UPDATE SET title = EXCLUDED.title RETURNING id",
                            (platform, account_id, title))
                return cur.fetchone()[0]
        except psycopg.Error as e:
            raise plain_error(e) from None

    def destinations(self) -> list[tuple[str, str, str]]:
        """Registered destinations: (platform, account_id, title), by platform then account."""
        def work(conn):
            return conn.execute("SELECT platform, account_id, title FROM metatube.destination "
                                "ORDER BY platform, account_id").fetchall()

        return self._read(work)

    # -- channels ---------------------------------------------------------------------------------------------

    def register_channel(self, channel_id: str, title: str) -> None:
        """Record a YouTube channel (a destination), or refresh its title."""
        self.register_destination("youtube", channel_id, title)

    def channels(self) -> dict[str, str]:
        """Registered YouTube channels: id -> title."""
        def work(conn):
            cur = conn.cursor()
            cur.execute("SELECT account_id, title FROM metatube.destination WHERE platform = 'youtube' "
                        "ORDER BY account_id")
            return {cid: title for cid, title in cur.fetchall()}

        return self._read(work)

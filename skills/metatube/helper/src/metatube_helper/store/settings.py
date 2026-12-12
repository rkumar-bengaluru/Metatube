"""The shared store's settings: `store:` in Walker's config.yaml, and the secrets from the environment or Walker's
`.env`, read by the same names and rules as Walker.

This module imports neither psycopg nor azure: file mode imports it to learn whether a store is configured. An error
names the missing variable, never a value."""

from __future__ import annotations

import os
import re
import shlex
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from urllib.parse import parse_qs, urlparse

from ruamel.yaml import YAML, YAMLError

SP_KEYS = ["AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"]
KEYS = ["WALKER_STORE_URL", "WALKER_BLOB_URL", "WALKER_BLOB_CONNECTION", "WALKER_BLOB_CONTAINER", *SP_KEYS]
DEFAULT_CONTAINER = "walker"


_SECRETS: set[str] = set()  # client secrets seen by load_settings: redact hides them whoever calls it


class StoreError(Exception):
    """A store problem whose message is safe to print: it names variables and exception types, never values."""


@dataclass
class StoreSettings:
    db_url: str
    blob_url: str | None
    blob_connection: str | None
    container: str
    tenant_id: str | None = field(default=None, repr=False)
    client_id: str | None = field(default=None, repr=False)
    client_secret: str | None = field(default=None, repr=False)

    def __repr__(self) -> str:
        """The server and container only: neither the database URL's password nor the service principal's values."""
        return f"StoreSettings(server={server_label(self.db_url)!r}, container={self.container!r})"

    @property
    def service_principal(self) -> bool:
        """True when the blob URL has no SAS: the container is reached by a service principal."""
        return bool(self.blob_url) and not has_sas(self.blob_url)


def walker_dir() -> Path:
    """Walker's own folder: `$WALKER_HOME`, else `~/.walker` (where config.yaml and .env live)."""
    override = os.environ.get("WALKER_HOME")
    return Path(override) if override else Path.home() / ".walker"


def _store_value() -> tuple[bool, object]:
    """(present, value) of `store:` in `<walker dir>/config.yaml`; a `store:` with no value is absent, as in Walker."""
    path = walker_dir() / "config.yaml"
    if not path.is_file():
        return False, None
    try:
        raw = YAML(typ="safe").load(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, YAMLError) as e:
        raise StoreError(f"cannot read {path} ({type(e).__name__})") from None
    if not isinstance(raw, dict) or raw.get("store") is None:
        return False, None
    return True, raw["store"]


def configured() -> bool:
    """True when Walker's config.yaml has `store:` (any mapping, even `{}`). Reads the YAML only."""
    return _store_value()[0]


def read_keys(env_file: Path, names: list[str]) -> dict[str, str]:
    """Each of `names` in `env_file`, as Walker reads it: `NAME=value` with an optional `export `, the value's first
    shell token (so quotes and a trailing `# comment` work); the first line for a name wins; "" when absent."""
    wanted = {n: re.compile(rf"^\s*(?:export\s+)?{re.escape(n)}\s*=\s*(.*)$") for n in names}
    found: dict[str, str] = {n: "" for n in names}
    done: set[str] = set()
    for raw in env_file.read_text(encoding="utf-8").splitlines():
        for n, pat in wanted.items():
            m = pat.match(raw)
            if m and n not in done:
                done.add(n)
                parts = shlex.split(m.group(1), comments=True)
                found[n] = parts[0] if parts else ""
    return found


def load_settings() -> StoreSettings | None:
    """The store's settings, None when config.yaml has no `store:`; StoreError naming the missing variable."""
    present, raw = _store_value()
    if not present:
        return None
    if not isinstance(raw, dict):
        raise StoreError("`store:` in Walker's config.yaml must be a mapping (it may be empty: `store: {}`)")
    env_file = walker_dir() / ".env"
    try:
        from_file = read_keys(env_file, KEYS) if env_file.is_file() else {}
    except (OSError, UnicodeDecodeError, ValueError) as e:
        raise StoreError(f"cannot read the store's keys from {env_file} ({type(e).__name__})") from None
    value = {k: os.environ.get(k) or from_file.get(k, "") for k in KEYS}
    if not value["WALKER_STORE_URL"]:
        raise StoreError(f"WALKER_STORE_URL is not set (in the environment or in {env_file})")
    blob_url = value["WALKER_BLOB_URL"] or None
    connection = value["WALKER_BLOB_CONNECTION"] or None
    if not blob_url and not connection:
        raise StoreError(f"WALKER_BLOB_URL or WALKER_BLOB_CONNECTION is not set (in the environment or in {env_file})")
    container = container_of(blob_url) if blob_url else value["WALKER_BLOB_CONTAINER"] or DEFAULT_CONTAINER
    s = StoreSettings(db_url=value["WALKER_STORE_URL"], blob_url=blob_url, blob_connection=connection,
                      container=container)
    if s.service_principal:
        missing = [k for k in SP_KEYS if not value[k]]
        if missing:
            raise StoreError(f"WALKER_BLOB_URL has no SAS, so the service principal signs in, but {', '.join(missing)} "
                             f"{'is' if len(missing) == 1 else 'are'} not set (in the environment or in {env_file})")
        s.tenant_id, s.client_id, s.client_secret = (value[k] for k in SP_KEYS)
        _SECRETS.add(s.client_secret)
    return s


def has_sas(blob_url: str) -> bool:
    """True when the blob URL's query carries a SAS signature (`sig=`)."""
    return "sig" in parse_qs(urlparse(blob_url).query, keep_blank_values=True)


def container_of(blob_url: str) -> str:
    """The container a blob URL names: the first path segment on Azure's hosts, the second on path-style ones
    (Azurite's `http://127.0.0.1:51000/devstoreaccount1/<container>`)."""
    url = urlparse(blob_url)
    parts = [p for p in url.path.split("/") if p]
    i = 0 if (url.hostname or "").endswith(".blob.core.windows.net") else 1
    if len(parts) <= i:
        raise StoreError("WALKER_BLOB_URL does not name a container "
                         "(https://<account>.blob.core.windows.net/<container>?<sas>)")
    return parts[i]


def redact(message: str, secret: str | None = None) -> str:
    """A message with any SAS signature or account key removed, and the client secret when it is known."""
    for known in {*_SECRETS, secret} - {None, ""}:
        message = message.replace(known, "<hidden>")
    message = re.sub(r"sig=[^&\s]*", "sig=<hidden>", message)
    message = re.sub(r"<AuthenticationErrorDetail>.*?</AuthenticationErrorDetail>",
                     "<AuthenticationErrorDetail><hidden></AuthenticationErrorDetail>", message, flags=re.DOTALL)
    return re.sub(r"AccountKey=[^;]*", "AccountKey=<hidden>", message)


def auth_label(s: StoreSettings) -> str | None:
    """"service principal" (with the client id's last 4 characters) in service-principal mode, else None."""
    if not s.service_principal:
        return None
    tail = (s.client_id or "")[-4:]
    return f"service principal (client id ending {tail})" if tail else "service principal"


def sas_days_left(blob_url: str, now: datetime) -> int | None:
    """Whole days until the SAS URL's `se=` expiry (negative once past); None when it has none."""
    expiry = parse_qs(urlparse(blob_url).query).get("se")
    if not expiry:
        return None
    try:
        end = datetime.fromisoformat(expiry[0].replace("Z", "+00:00"))
    except ValueError:
        return None
    if end.tzinfo is None:
        end = end.replace(tzinfo=UTC)
    if now.tzinfo is None:
        now = now.replace(tzinfo=UTC)
    return (end - now).days


def server_label(db_url: str) -> str:
    """`host:port/db` of a database URL, never its user or password."""
    unsafe = "(WALKER_STORE_URL could not be read safely; percent-encode its password)"
    try:
        url = urlparse(db_url)
        host, port = url.hostname, url.port
    except ValueError:
        return unsafe if "@" in db_url else "(WALKER_STORE_URL is not a URL)"
    # an unencoded ?, # or / in the password ends the netloc early: the rest of the credentials would show as path
    if ("@" in db_url and "@" not in url.netloc) or (host and host == url.username):
        return unsafe
    # an '@' in the password with an unencoded #, ? or / after it: the netloc ends early, the host is a fragment
    rest = db_url.split("://", 1)[-1][len(url.netloc):]
    if "@" in rest:
        return unsafe
    if url.scheme not in ("postgres", "postgresql") or not host:
        return "(WALKER_STORE_URL is not a postgresql:// URL)"
    name = url.path.lstrip("/")
    return f"{host}:{port}/{name}" if port else f"{host}/{name}"

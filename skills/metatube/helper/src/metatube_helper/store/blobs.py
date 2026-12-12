"""The store's blob container: opened from the settings, every SDK message redacted before it is shown.

azure is imported only inside functions."""

from __future__ import annotations

import hashlib
import os
import tempfile
from pathlib import Path
from typing import Protocol

from metatube_helper.store.settings import StoreError, StoreSettings, redact

# Never stored: a HEAD on it tells whether the container answers.
PROBE_KEY = "sha256/00/metatube-probe-never-stored"


def _variable(s: StoreSettings) -> str:
    return "WALKER_BLOB_URL" if s.blob_url else "WALKER_BLOB_CONNECTION"


def open_container(s: StoreSettings, retries: int = 3):
    """A ContainerClient for the store's container: `retries` retries (the SDK's backoff makes each one slow on a
    refused connection), a 10 s connection timeout."""
    from azure.storage.blob import ContainerClient

    options = {"retry_total": retries, "connection_timeout": 10}
    try:
        if s.blob_url:
            if s.service_principal:
                from azure.identity import ClientSecretCredential  # only here: SAS and Azurite never need it

                _quiet_identity_log()
                try:
                    credential = ClientSecretCredential(s.tenant_id or "", s.client_id or "", s.client_secret or "")
                except ValueError:
                    raise StoreError("AZURE_TENANT_ID is not a valid tenant id; fix it in Walker's .env") from None
                return ContainerClient.from_container_url(s.blob_url, credential=credential, **options)
            return ContainerClient.from_container_url(s.blob_url, **options)
        return ContainerClient.from_connection_string(s.blob_connection or "", s.container, **options)
    except ValueError:
        var = _variable(s)
        raise StoreError(f"{var} is not valid; fix it in Walker's .env") from None


def _quiet_identity_log() -> None:
    """azure-identity logs the Entra error (the full client id, sometimes the tenant) at WARNING on a failed token
    request; that line would reach stderr unredacted. MetaTube gives its own message, so the logger says nothing:
    its level is above every record's, which silences the child loggers too, whatever handlers are attached."""
    import logging

    logging.getLogger("azure.identity").setLevel(logging.CRITICAL + 1)


SIGN_IN_STEP = ("check AZURE_TENANT_ID, AZURE_CLIENT_ID, AZURE_CLIENT_SECRET, and the role on the container "
                "(Storage Blob Data Contributor)")


EXPIRED_SECRET = ("the client secret has expired: make a new one in the Azure portal "
                  "(App registrations > Certificates & secrets) and update AZURE_CLIENT_SECRET")


def _sign_in_failed(e: Exception | None = None) -> str:
    """The sign-in message; Entra's AADSTS7000222 (read from the error, its text dropped) says the secret expired."""
    if e is not None and "AADSTS7000222" in str(e):
        return EXPIRED_SECRET
    return f"the service principal could not sign in; {SIGN_IN_STEP}"


def _azure_reason(e: Exception, s: StoreSettings) -> str:
    return f"{type(e).__name__}: {redact(str(e), s.client_secret)[:300]}; check {_variable(s)} and the network"


def reachable(s: StoreSettings) -> tuple[bool, str | None]:
    """(True, None) when the container answers a HEAD on a key that does not exist; else (False, a redacted reason)."""
    from azure.core.exceptions import AzureError, ClientAuthenticationError, ResourceNotFoundError

    try:
        container = open_container(s, retries=0)
    except StoreError as e:
        return False, str(e)
    try:
        container.get_blob_client(PROBE_KEY).get_blob_properties()
        return True, None
    except ResourceNotFoundError as e:
        if getattr(e, "error_code", None) == "ContainerNotFound":
            return False, f"the container {s.container} does not exist"
        return True, None
    except ClientAuthenticationError as e:
        if s.service_principal:
            return False, _sign_in_failed(e)
        return False, _azure_reason(e, s)
    except AzureError as e:
        return False, _azure_reason(e, s)
    except Exception as e:  # anything else the SDK raises: still one redacted line, never a traceback
        return False, f"{type(e).__name__}: {redact(str(e), s.client_secret)[:300]}"


class Blobs(Protocol):
    def head(self, key: str) -> int | None: ...

    def get(self, key: str, dest: Path) -> None: ...


class AzureBlobs:
    """The container, read only: a HEAD and a download. Every SDK message is redacted."""

    def __init__(self, s: StoreSettings):
        self._s = s
        self._container = open_container(s)

    def _fail(self, doing: str, e: Exception) -> StoreError:
        from azure.core.exceptions import ClientAuthenticationError

        if isinstance(e, ClientAuthenticationError) and self._s.service_principal:
            return StoreError(f"{doing} failed: {_sign_in_failed(e)}")
        secret = self._s.client_secret
        return StoreError(f"{doing} failed ({type(e).__name__}: {redact(str(e), secret)[:300]}); "
                          f"check {_variable(self._s)} and the network")

    def head(self, key: str) -> int | None:
        from azure.core.exceptions import AzureError, ResourceNotFoundError

        try:
            return int(self._container.get_blob_client(key).get_blob_properties().size)
        except ResourceNotFoundError:
            return None
        except AzureError as e:
            raise self._fail("looking for a file in the shared store", e) from None

    def get(self, key: str, dest: Path) -> None:
        from azure.core.exceptions import AzureError

        try:
            with open(dest, "wb") as f:
                self._container.get_blob_client(key).download_blob().readinto(f)
        except AzureError as e:
            raise self._fail("downloading a file from the shared store", e) from None


def _sha256(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def download(blobs: Blobs, f, dest: Path) -> Path:
    """Fetch a stored file (a `walker_read.StoredFile`) to `dest` through `dest.part`, checked against its size and
    sha256 before the rename; a mismatch leaves nothing and names the file's `rel_path`."""
    dest = Path(dest)
    dest.parent.mkdir(parents=True, exist_ok=True)
    fd, name = tempfile.mkstemp(prefix=dest.name + ".", suffix=".part", dir=dest.parent)  # two fetchers never collide
    os.close(fd)
    part = Path(name)
    try:
        blobs.get(f.blob_key, part)
        if part.stat().st_size != f.bytes or _sha256(part) != f.sha256:
            raise StoreError(f"{f.rel_path} from the shared store does not match its recorded size and sha256")
        os.replace(part, dest)
    finally:
        part.unlink(missing_ok=True)
    return dest


def cache_dir() -> Path:
    """MetaTube's cache: `$METATUBE_CACHE`, else `~/.cache/metatube`."""
    override = os.environ.get("METATUBE_CACHE")
    return Path(override) if override else Path.home() / ".cache" / "metatube"


CACHEABLE = (".srt",)  # small files only: videos are never cached


def cached(blobs: Blobs, f, suffix: str) -> Path:
    """A small stored file (`.srt`) in the cache, `blobs/sha256/<2 hex>/<sha256><suffix>`; fetched (and checked) only
    when absent."""
    if suffix not in CACHEABLE:
        raise ValueError(f"only {', '.join(CACHEABLE)} files are cached, not {suffix!r}")
    path = cache_dir() / "blobs" / "sha256" / f.sha256[:2] / f"{f.sha256}{suffix}"
    if path.is_file() and path.stat().st_size == f.bytes and _sha256(path) == f.sha256:
        return path  # checked again on reuse: a cache file may have been changed since
    return download(blobs, f, path)

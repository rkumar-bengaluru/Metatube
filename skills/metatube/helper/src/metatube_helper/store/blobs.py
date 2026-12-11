"""The store's blob container: opened from the settings, every SDK message redacted before it is shown.

azure is imported only inside functions."""

from __future__ import annotations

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
            return ContainerClient.from_container_url(s.blob_url, **options)
        return ContainerClient.from_connection_string(s.blob_connection or "", s.container, **options)
    except ValueError:
        var = _variable(s)
        raise StoreError(f"{var} is not valid; fix it in Walker's .env") from None


def reachable(s: StoreSettings) -> tuple[bool, str | None]:
    """(True, None) when the container answers a HEAD on a key that does not exist; else (False, a redacted reason)."""
    from azure.core.exceptions import AzureError, ResourceNotFoundError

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
    except AzureError as e:
        return False, f"{type(e).__name__}: {redact(str(e))[:300]}; check {_variable(s)} and the network"
    except Exception as e:  # anything else the SDK raises: still one redacted line, never a traceback
        return False, f"{type(e).__name__}: {redact(str(e))[:300]}"

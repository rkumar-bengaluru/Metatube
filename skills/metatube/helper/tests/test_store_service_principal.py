"""Blob access by service principal: no network, no real Azure; the credential and the client are fakes."""

import json

import pytest
from azure.core.exceptions import ClientAuthenticationError

from metatube_helper.store import blobs
from metatube_helper.store.settings import StoreError, auth_label, load_settings, redact

DB = "postgresql://u:pw@127.0.0.1:1/x"
URL = "https://acct.blob.core.windows.net/walker"
SECRET = "s3cr3t-VALUE-9f2"
SP = f"AZURE_TENANT_ID=tenant-1\nAZURE_CLIENT_ID=client-abcd1234\nAZURE_CLIENT_SECRET={SECRET}\n"


def _env(walker_dir_with, blob_url=URL, extra=SP):
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={DB}\nWALKER_BLOB_URL={blob_url}\n{extra}")


def test_no_sas_with_three_values_selects_service_principal(walker_dir_with, monkeypatch):
    _env(walker_dir_with)
    s = load_settings()
    assert s.service_principal and s.container == "walker"
    assert (s.tenant_id, s.client_id, s.client_secret) == ("tenant-1", "client-abcd1234", SECRET)

    made = {}

    class FakeCredential:
        def __init__(self, tenant, client, secret):
            made["cred"] = (tenant, client, secret)

    class FakeContainerClient:
        @staticmethod
        def from_container_url(url, credential=None, **options):
            made["url"], made["credential"] = url, credential
            return "client"

    import azure.identity
    import azure.storage.blob
    monkeypatch.setattr(azure.identity, "ClientSecretCredential", FakeCredential)
    monkeypatch.setattr(azure.storage.blob, "ContainerClient", FakeContainerClient)
    assert blobs.open_container(s) == "client"
    assert made["cred"] == ("tenant-1", "client-abcd1234", SECRET) and made["url"] == URL
    assert isinstance(made["credential"], FakeCredential)


def test_environment_values_work_too(walker_dir_with, monkeypatch):
    _env(walker_dir_with, extra="")
    for k, v in (("AZURE_TENANT_ID", "t"), ("AZURE_CLIENT_ID", "c"), ("AZURE_CLIENT_SECRET", SECRET)):
        monkeypatch.setenv(k, v)
    assert load_settings().service_principal


@pytest.mark.parametrize("missing", [["AZURE_TENANT_ID"], ["AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"]])
def test_missing_values_are_named(walker_dir_with, missing):
    lines = [ln for ln in SP.splitlines() if ln.split("=")[0] not in missing]
    _env(walker_dir_with, extra="\n".join(lines) + "\n")
    with pytest.raises(StoreError) as e:
        load_settings()
    message = str(e.value)
    assert all(m in message for m in missing)
    assert not any(k in message for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET") if k not in missing)
    assert SECRET not in message and "tenant-1" not in message


def test_sas_url_ignores_azure_values(walker_dir_with):
    _env(walker_dir_with, blob_url=URL + "?sv=1&se=2026-12-21T00:00:00Z&sig=abc")
    s = load_settings()
    assert not s.service_principal and s.client_secret is None and auth_label(s) is None


def test_sas_url_without_azure_values_is_fine(walker_dir_with):
    _env(walker_dir_with, blob_url=URL + "?sig=abc", extra="")
    assert load_settings().service_principal is False


def test_redact_hides_the_secret():
    assert SECRET not in redact(f"bad {SECRET} here", SECRET)
    assert auth_label(_settings()) == "service principal (client id ending 1234)"


def _settings():
    from metatube_helper.store.settings import StoreSettings
    return StoreSettings(DB, URL, None, "walker", "tenant-1", "client-abcd1234", SECRET)


class _Failing:
    """A container whose every call fails to sign in, the error carrying the secret's value."""

    def get_blob_client(self, key):
        raise ClientAuthenticationError(f"AADSTS7000215: Invalid client secret {SECRET}")


def test_failed_sign_in_message_has_no_secret(monkeypatch):
    s = _settings()
    monkeypatch.setattr(blobs, "open_container", lambda *_a, **_k: _Failing())
    ok, reason = blobs.reachable(s)
    assert ok is False and "could not sign in" in reason and "Storage Blob Data Contributor" in reason
    assert SECRET not in reason
    with pytest.raises(StoreError) as e:
        blobs.AzureBlobs(s).head("k")
    assert "could not sign in" in str(e.value) and SECRET not in str(e.value)


def test_other_azure_errors_redact_the_secret(monkeypatch):
    from azure.core.exceptions import HttpResponseError

    class Boom:
        def get_blob_client(self, key):
            raise HttpResponseError(f"failed with {SECRET}")

    monkeypatch.setattr(blobs, "open_container", lambda *_a, **_k: Boom())
    ok, reason = blobs.reachable(_settings())
    assert not ok and SECRET not in reason
    with pytest.raises(StoreError) as e:
        blobs.AzureBlobs(_settings()).get("k", __import__("pathlib").Path("x"))
    assert SECRET not in str(e.value)


def test_status_shows_service_principal_without_secrets(walker_dir_with, monkeypatch, capsys):
    _env(walker_dir_with)
    monkeypatch.setattr(blobs, "open_container", lambda *_a, **_k: _Failing())
    from metatube_helper.cli import main
    code = main(["store", "status"])
    out = capsys.readouterr().out
    payload = json.loads(out)
    assert code == 1 and payload["auth"] == "service principal (client id ending 1234)"
    assert payload["sas_days_left"] is None and payload["container"]["reachable"] is False
    for hidden in (SECRET, "tenant-1", "client-abcd1234"):
        assert hidden not in out


def _sas_settings():
    from metatube_helper.store.settings import StoreSettings
    return StoreSettings(DB, URL + "?sv=1&sig=abc", None, "walker")


def test_sas_failure_keeps_the_blob_url_hint(monkeypatch):
    s = _sas_settings()
    monkeypatch.setattr(blobs, "open_container", lambda *_a, **_k: _Failing())
    ok, reason = blobs.reachable(s)
    assert ok is False and "WALKER_BLOB_URL" in reason and "service principal" not in reason
    with pytest.raises(StoreError) as e:
        blobs.AzureBlobs(s).head("k")
    assert "WALKER_BLOB_URL" in str(e.value) and "service principal" not in str(e.value)


def test_expired_secret_is_named(monkeypatch):
    class Expired:
        def get_blob_client(self, key):
            raise ClientAuthenticationError(f"AADSTS7000222: The provided client secret keys are expired. {SECRET}")

    monkeypatch.setattr(blobs, "open_container", lambda *_a, **_k: Expired())
    expected = ("the client secret has expired: make a new one in the Azure portal "
                "(App registrations > Certificates & secrets) and update AZURE_CLIENT_SECRET")
    ok, reason = blobs.reachable(_settings())
    assert reason == expected
    with pytest.raises(StoreError) as e:
        blobs.AzureBlobs(_settings()).head("k")
    assert expected in str(e.value) and SECRET not in str(e.value)


def test_repr_hides_the_secret_and_the_password(walker_dir_with):
    from metatube_helper.store.mode import StoreContext
    _env(walker_dir_with)
    s = load_settings()
    ctx = StoreContext(store=None, settings=s, channel="UC1", profile="p", titles={})
    for text in (repr(s), repr(ctx)):
        for hidden in (SECRET, "tenant-1", "client-abcd1234", ":pw@"):
            assert hidden not in text


def test_redact_knows_the_loaded_secret(walker_dir_with):
    _env(walker_dir_with)
    load_settings()
    assert SECRET not in redact(f"oops {SECRET}")


def test_bad_tenant_is_not_blamed_on_the_url(monkeypatch):
    import azure.identity

    def refuse(*_a):
        raise ValueError("Invalid tenant id")

    monkeypatch.setattr(azure.identity, "ClientSecretCredential", refuse)
    with pytest.raises(StoreError) as e:
        blobs.open_container(_settings())
    assert "AZURE_TENANT_ID" in str(e.value) and "WALKER_BLOB_URL" not in str(e.value)


def test_sas_url_builds_no_credential(monkeypatch):
    import sys
    import azure.storage.blob

    seen = {}

    class FakeContainerClient:
        @staticmethod
        def from_container_url(url, **options):
            seen.update(options)
            return "client"

    monkeypatch.setitem(sys.modules, "azure.identity", None)  # an import of it would raise
    monkeypatch.setattr(azure.storage.blob, "ContainerClient", FakeContainerClient)
    assert blobs.open_container(_sas_settings()) == "client"
    assert "credential" not in seen


@pytest.mark.parametrize("query, sas", [("sv=1&sig=abc", True), ("sv=1&sig=", True), ("SIG=x", False), ("", False)])
def test_has_sas_rule(query, sas):
    from metatube_helper.store.settings import has_sas
    assert has_sas(f"{URL}?{query}") is sas


def test_identity_warning_never_reaches_a_handler(monkeypatch, caplog):
    import logging

    identity_log = logging.getLogger("azure.identity")
    monkeypatch.setattr(identity_log, "level", identity_log.level)  # restored when the test ends

    import azure.identity

    class Noisy:
        def __init__(self, *_a):
            logging.getLogger("azure.identity._internal.get_token_mixin").warning(
                "ClientSecretCredential.get_token failed: Application 'client-abcd1234' was not found")

    monkeypatch.setattr(azure.identity, "ClientSecretCredential", Noisy)
    from azure.storage.blob import ContainerClient
    monkeypatch.setattr(ContainerClient, "from_container_url", staticmethod(lambda *_a, **_k: "client"))
    blobs.open_container(_settings())
    logging.getLogger("azure.identity._internal.get_token_mixin").warning("failed: tenant-1 client-abcd1234")
    assert not [r for r in caplog.records if r.name.startswith("azure.identity")]  # nothing reaches the root handlers

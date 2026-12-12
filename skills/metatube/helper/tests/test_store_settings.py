import subprocess
import sys
from datetime import UTC, datetime
from pathlib import Path

import pytest

from metatube_helper import ytstudio
from metatube_helper.store.settings import (
    StoreError,
    configured,
    container_of,
    load_settings,
    read_keys,
    redact,
    sas_days_left,
    server_label,
    walker_dir,
)

DB = "postgresql://u:SECRET@h:5432/d"


def test_not_configured_without_store_key(walker_dir_with):
    assert configured() is False and load_settings() is None
    walker_dir_with(config="home: /x\n")
    assert configured() is False and load_settings() is None
    walker_dir_with(config="store:\n")  # a key with no value is absent, as Walker reads it
    assert configured() is False and load_settings() is None


def test_empty_store_mapping_is_configured(walker_dir_with):
    walker_dir_with(config="store: {}\n")
    assert configured() is True


def test_store_not_a_mapping_is_refused(walker_dir_with):
    walker_dir_with(config="store: yes\n", env=f"WALKER_STORE_URL={DB}\n")
    assert configured() is True
    with pytest.raises(StoreError, match="mapping"):
        load_settings()


def test_env_wins_over_file_and_file_is_read(walker_dir_with, monkeypatch):
    walker_dir_with(config="store: {}\n",
                    env=f'WALKER_STORE_URL={DB}\nexport WALKER_BLOB_CONNECTION="Default...;"\n')
    monkeypatch.setenv("WALKER_STORE_URL", "postgresql://env@h/d")
    s = load_settings()
    assert s.db_url == "postgresql://env@h/d"
    assert s.blob_connection == "Default...;" and s.blob_url is None and s.container == "walker"


def test_container_variable_with_a_connection_string(walker_dir_with):
    walker_dir_with(config="store: {}\n",
                    env=f"WALKER_STORE_URL={DB}\nWALKER_BLOB_CONNECTION=x\nWALKER_BLOB_CONTAINER=c9\n")
    assert load_settings().container == "c9"


def test_quoted_and_commented_values_as_walker(walker_dir_with):
    home = walker_dir_with(config="store: {}\n", env=(
        f"WALKER_STORE_URL={DB}\n"
        "WALKER_BLOB_URL='https://a.blob.core.windows.net/c?sig=x' # note\n"
        "WALKER_BLOB_URL=https://second.blob.core.windows.net/other\n"))
    s = load_settings()
    assert s.blob_url == "https://a.blob.core.windows.net/c?sig=x" and s.container == "c"
    assert read_keys(home / ".env", ["WALKER_BLOB_URL", "NOPE"]) == {
        "WALKER_BLOB_URL": "https://a.blob.core.windows.net/c?sig=x", "NOPE": ""}


def test_missing_db_url_names_variable_never_value(walker_dir_with):
    walker_dir_with(config="store: {}\n", env="WALKER_BLOB_URL=https://a.blob.core.windows.net/c?sig=SECRET\n")
    with pytest.raises(StoreError) as e:
        load_settings()
    assert "WALKER_STORE_URL" in str(e.value) and "SECRET" not in str(e.value)


def test_missing_blob_credential_names_variables(walker_dir_with):
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={DB}\n")
    with pytest.raises(StoreError) as e:
        load_settings()
    assert "WALKER_BLOB_URL" in str(e.value) and "SECRET" not in str(e.value)


def test_container_from_azure_and_azurite_urls():
    assert container_of("https://acct.blob.core.windows.net/walker?sig=x") == "walker"
    assert container_of("http://127.0.0.1:51000/devstoreaccount1/c1?sig=x") == "c1"
    with pytest.raises(StoreError) as e:
        container_of("https://acct.blob.core.windows.net/?sig=SECRET")
    assert "SECRET" not in str(e.value)


def test_redact_and_sas_days_left():
    assert "SECRETSIG" not in redact("url?sv=1&sig=SECRETSIG&se=2026")
    assert "AccountKey=<hidden>" in redact("AccountKey=abc;") and "abc" not in redact("AccountKey=abc;")
    assert sas_days_left("https://a/c?se=2026-12-21T00:00:00Z", datetime(2026, 12, 11, tzinfo=UTC)) == 10
    assert sas_days_left("https://a/c?sig=x", datetime(2026, 12, 11, tzinfo=UTC)) is None


def test_server_label_hides_credentials():
    assert server_label("postgresql://u:pw@db.example:5432/walker?sslmode=require") == "db.example:5432/walker"
    assert "pw" not in server_label("postgresql://u:pw@db.example/walker")
    assert "secret" not in server_label("host=x password=secret")
    for url in ("postgresql://admin:4567?x@db.example:5432/walker", "postgresql://admin:45#67@db.example/walker",
                "postgresql://admin:45/67@db.example/walker"):
        label = server_label(url)
        assert "4567" not in label and "45" not in label and "admin" not in label, (url, label)
        assert "percent-encode" in label
    unsafe = server_label("postgresql://admin:4567?x@db.example:5432/walker")
    for url in ("postgresql://u:p@ss#x@db/w", "postgresql://u:p@ss/x@db.example:5432/w", "postgresql://u:a@b?c@db/w"):
        assert server_label(url) == unsafe, url


def test_redact_hides_authentication_detail():
    text = redact("Error<AuthenticationErrorDetail>Signature did not match. String to sign was x\nkey"
                  "</AuthenticationErrorDetail>tail")
    assert "String to sign" not in text and "tail" in text


def test_isolation_points_away_from_real_home():
    assert not str(walker_dir()).startswith(str(Path.home() / ".walker"))


def test_guard_blocks_ytstudio_and_passes_others():
    with pytest.raises(AssertionError):
        ytstudio.subprocess.run(["ytstudio", "--version"])
    with pytest.raises(AssertionError):
        ytstudio.subprocess.run(["py", "x/yt_channel.py"])
    with pytest.raises(AssertionError):
        ytstudio.subprocess.run(["uv", "tool", "dir"])
    with pytest.raises(AssertionError):
        ytstudio.run_captions(["list", "v"], "p")
    assert ytstudio.subprocess.run([sys.executable, "-c", "pass"]).returncode == 0


def test_settings_import_needs_no_store_libraries():
    code = ("import sys; import metatube_helper.store.settings, metatube_helper.cli; "
            "bad = [m for m in sys.modules if m.split('.')[0] in ('psycopg', 'azure')]; "
            "print(bad); sys.exit(1 if bad else 0)")
    r = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True)
    assert r.returncode == 0, r.stdout + r.stderr


def test_real_ytstudio_allowance_is_a_dry_run_upload_only():
    from conftest import _dry_run_upload

    assert _dry_run_upload(["ytstudio", "videos", "upload", "/x"])
    assert not _dry_run_upload(["ytstudio", "videos", "upload", "/x", "--execute"])
    assert not _dry_run_upload(["ytstudio", "videos", "update", "--", "id"])
    assert not _dry_run_upload("ytstudio videos upload /x")

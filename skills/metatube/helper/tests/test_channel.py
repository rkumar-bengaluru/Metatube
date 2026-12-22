import builtins
import io
import json
import sys
import types
from pathlib import Path

import pytest

from metatube_helper import channel, cli, yt_channel, ytstudio
from metatube_helper.channel import (
    Channel,
    ChannelMismatch,
    default_channel,
    ensure_registered,
    live_channel,
    require_channel,
)
from metatube_helper.config import Config, save_config
from metatube_helper.store.settings import StoreError
from metatube_helper.ytstudio import RunResult


def run(capsys, *argv):
    code = cli.main(list(argv))
    return code, json.loads(capsys.readouterr().out)


@pytest.fixture
def yt_python(monkeypatch):
    """Fake ytstudio's Python: `channels` maps a profile to (channel_id, title) or an error string. Records calls."""
    calls: list[tuple[str, list[str], str | None]] = []
    channels: dict[str, tuple[str, str] | str] = {}

    def fake(script, args, profile=None):
        calls.append((script, list(args), profile))
        assert script == "yt_channel.py"
        found = channels.get(profile, "RefreshError: token has been expired or revoked")
        if isinstance(found, str):
            return RunResult([script], 1, json.dumps({"error": found}) + "\n", "")
        return RunResult([script], 0, json.dumps({"channel_id": found[0], "title": found[1]}) + "\n", "")

    monkeypatch.setattr(ytstudio, "run_ytstudio_python", fake)
    return types.SimpleNamespace(calls=calls, channels=channels)


def test_live_channel_parses_script_output(yt_python):
    yt_python.channels["work"] = ("UCa", "A")
    assert live_channel("work") == Channel("UCa", "A")
    assert yt_python.calls == [("yt_channel.py", [], "work")]


def test_live_channel_is_asked_once_per_profile(yt_python):
    yt_python.channels.update(work=("UCa", "A"), other=("UCb", "B"))
    assert live_channel("work") == live_channel("work") == Channel("UCa", "A")
    assert len(yt_python.calls) == 1
    assert live_channel("other") == Channel("UCb", "B") and len(yt_python.calls) == 2


def test_live_channel_error_raises_with_message(yt_python):
    with pytest.raises(RuntimeError) as e:
        live_channel("work")
    assert "RefreshError" in str(e.value) and "ytstudio login" in str(e.value)


def test_live_channel_missing_python(monkeypatch):
    monkeypatch.setattr(ytstudio, "ytstudio_python", lambda: None)
    with pytest.raises(RuntimeError, match="ytstudio login"):
        live_channel("work")


def test_require_channel_refuses_other_channel(yt_python):
    yt_python.channels["work"] = ("UCb", "Beta")
    with pytest.raises(ChannelMismatch) as e:
        require_channel("UCa", "work", {"UCa": "Alpha"})
    assert str(e.value) == "this is channel Alpha (UCa); profile work is logged in to Beta (UCb)"
    assert require_channel("UCb", "work", {}) == Channel("UCb", "Beta")


def test_default_channel_uses_config_only_for_its_profile(yt_python):
    save_config(Config(ytstudio_profile="main", channel_id="UCa"))
    yt_python.channels["second"] = ("UCb", "B")
    assert default_channel("main", None) == "UCa" and yt_python.calls == []
    assert default_channel("second", None) == "UCb"
    assert default_channel("main", "UCx") == "UCx" and default_channel("second", "UCx") == "UCx"


def test_profile_flag_after_subcommand(capsys, monkeypatch, yt_python):
    seen = []
    monkeypatch.setattr(cli, "auth_check", lambda profile: seen.append(profile) or ytstudio.AuthResult("error", "x"))
    monkeypatch.setattr(cli, "installed_version", lambda: "0.5.0")
    code, _ = run(capsys, "auth-check", "--profile", "p2")
    assert code == 1 and seen == ["p2"]
    run(capsys, "auth-check")  # without the flag: the configured profile, not the last process' one
    assert seen == ["p2", "default"]


def test_profile_flag_on_nested_leaf(capsys):
    code, out = run(capsys, "config", "show", "--profile", "p2")
    assert code == 0 and out["ytstudio_profile"] == "default"
    assert cli._profile() == "p2"


def test_every_leaf_takes_profile():
    parser = cli._parser()

    def leaves(p, path=()):
        for action in p._actions:
            if action.__class__.__name__ == "_SubParsersAction":
                for name, sp in action.choices.items():
                    yield from leaves(sp, (*path, name))
                return
        yield path, p

    found = list(leaves(parser))
    assert len(found) > 20
    for path, p in found:
        assert any("--profile" in a.option_strings for a in p._actions), path


def test_auth_check_reports_channel_when_ok(capsys, monkeypatch, yt_python):
    monkeypatch.setattr(cli, "auth_check", lambda profile: ytstudio.AuthResult("ok", ""))
    monkeypatch.setattr(cli, "installed_version", lambda: "0.5.0")
    yt_python.channels["default"] = ("UCa", "A")
    code, out = run(capsys, "auth-check")
    assert code == 0 and out["channel_id"] == "UCa" and out["channel_title"] == "A"
    assert out["status"] == "ok" and out["pinned_version"] == ytstudio.PINNED_VERSION


def test_auth_check_channel_error_keeps_status(capsys, monkeypatch, yt_python):
    monkeypatch.setattr(cli, "auth_check", lambda profile: ytstudio.AuthResult("ok", ""))
    monkeypatch.setattr(cli, "installed_version", lambda: "0.5.0")
    code, out = run(capsys, "auth-check")
    assert code == 0 and out["status"] == "ok" and out["channel_id"] is None and out["channel_title"] is None
    assert "RefreshError" in out["channel_error"]


def test_auth_check_not_ok_asks_no_channel(capsys, monkeypatch, yt_python):
    monkeypatch.setattr(cli, "auth_check", lambda profile: ytstudio.AuthResult("expired", "Session expired"))
    monkeypatch.setattr(cli, "installed_version", lambda: "0.5.0")
    code, out = run(capsys, "auth-check")
    assert code == 1 and "channel_id" not in out and yt_python.calls == []


def test_run_ytstudio_python_runs_the_named_script(monkeypatch, tmp_path):
    calls = []

    def fake_run(argv, **kw):
        calls.append((argv, kw))
        return types.SimpleNamespace(returncode=0, stdout='{"channel_id": "UCa", "title": "A"}', stderr="")

    monkeypatch.setattr(ytstudio, "ytstudio_python", lambda: tmp_path / "python")
    monkeypatch.setattr(ytstudio.subprocess, "run", fake_run)
    r = ytstudio.run_ytstudio_python("yt_channel.py", [], "work")
    argv, kw = calls[0]
    assert argv[0] == str(tmp_path / "python") and Path(argv[1]).name == "yt_channel.py"
    assert kw["env"]["YTSTUDIO_PROFILE"] == "work" and r.returncode == 0


def test_channel_commands_without_store(capsys):
    code, out = run(capsys, "channel", "list")
    assert code == 1 and "store:" in out["error"]


@pytest.mark.docker
def test_channel_register_upserts(configured_store, capsys, yt_python):
    yt_python.channels["p2"] = ("UCb", "Beta")
    code, out = run(capsys, "channel", "register", "--profile", "p2")
    assert code == 0 and out == {"registered": True, "profile": "p2", "channel_id": "UCb", "title": "Beta"}
    channel.forget()
    yt_python.channels["p2"] = ("UCb", "Beta renamed")
    run(capsys, "channel", "register", "--profile", "p2")
    code, out = run(capsys, "channel", "list")
    assert code == 0 and out == {"channels": [{"channel_id": "UCb", "title": "Beta renamed"}]}


@pytest.mark.docker
def test_channel_register_refuses_unmigrated_store(walker_dir_with, pg_url, capsys, yt_python):
    walker_dir_with(config="store: {}\n", env=f"WALKER_STORE_URL={pg_url}\nWALKER_BLOB_CONNECTION=x\n")
    yt_python.channels["default"] = ("UCa", "A")
    code, out = run(capsys, "channel", "register")
    assert code == 1 and "metatube-helper store migrate" in out["error"]


@pytest.mark.docker
def test_ensure_registered(configured_store, yt_python):
    from metatube_helper.store.rows import PgStore

    store = PgStore(configured_store.db_url)
    try:
        yt_python.channels["work"] = ("UCb", "Beta")
        with pytest.raises(StoreError) as e:
            ensure_registered(store, "UCx", "work")
        assert "channel register --profile" in str(e.value) and store.channels() == {}
        ensure_registered(store, "UCb", "work")  # the profile is on it: registered from the live lookup
        assert store.channels() == {"UCb": "Beta"}
        yt_python.calls.clear()
        ensure_registered(store, "UCb", "other")  # already registered: no lookup
        assert yt_python.calls == []
    finally:
        store.close()


def test_yt_channel_main_never_opens_ytstudio_config(monkeypatch, capsys):
    class Request:
        def execute(self):
            print("ytstudio chatter")  # ytstudio's own stdout must not reach ours
            return {"items": [{"id": "UCa", "snippet": {"title": "Alpha"}}]}

    class Service:
        def channels(self):
            return self

        def list(self, **kw):
            assert kw == {"part": "id,snippet", "mine": True}
            return Request()

    def get_data_service():
        print("Using profile work")
        return Service()

    services = types.ModuleType("ytstudio.services")
    services.get_data_service = get_data_service
    package = types.ModuleType("ytstudio")
    package.services = services
    monkeypatch.setitem(sys.modules, "ytstudio", package)
    monkeypatch.setitem(sys.modules, "ytstudio.services", services)
    opened = []
    real_open = builtins.open
    monkeypatch.setattr(builtins, "open", lambda f, *a, **k: opened.append(str(f)) or real_open(f, *a, **k))
    monkeypatch.setattr(io, "open", builtins.open)
    assert yt_channel.main([]) == 0
    out = capsys.readouterr()
    assert json.loads(out.out) == {"channel_id": "UCa", "title": "Alpha"}
    assert "chatter" in out.err and "Using profile" in out.err
    config_dir = str(Path.home() / ".config" / "ytstudio-cli")
    assert not [p for p in opened if p.startswith(config_dir)]


def test_yt_channel_main_reports_errors(monkeypatch, capsys):
    services = types.ModuleType("ytstudio.services")

    def broken():
        raise PermissionError("Not authenticated")

    services.get_data_service = broken
    monkeypatch.setitem(sys.modules, "ytstudio", types.ModuleType("ytstudio"))
    monkeypatch.setitem(sys.modules, "ytstudio.services", services)
    assert yt_channel.main([]) == 1
    assert json.loads(capsys.readouterr().out) == {"error": "PermissionError: Not authenticated"}


def test_ytstudio_scripts_do_not_import_the_helpers_own_ytstudio(monkeypatch):
    """The scripts sit beside the helper's ytstudio.py: run by path, Python would import that file as `ytstudio`."""
    import importlib.util
    import subprocess
    import sys
    if importlib.util.find_spec("ytstudio") is not None:
        pytest.skip("ytstudio is importable here; the error below needs it absent")
    def run_for_real(argv, **kw):  # the helper's own Python, which has no ytstudio: YouTube is never reached
        p = subprocess.Popen(argv, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=kw["env"])
        out, err = p.communicate()
        return types.SimpleNamespace(returncode=p.returncode, stdout=out, stderr=err)

    monkeypatch.setattr(ytstudio, "ytstudio_python", lambda: Path(sys.executable))
    monkeypatch.setattr(ytstudio.subprocess, "run", run_for_real)
    r = ytstudio.run_ytstudio_python("yt_channel.py", [], "work")
    assert "No module named 'ytstudio'" in r.stdout, r.stdout

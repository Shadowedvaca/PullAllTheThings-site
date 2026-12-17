"""Test installer operations with isolated folders and mocked Windows startup."""

import json
from pathlib import Path

import pytest

from companion_app import windows_installer as setup


@pytest.fixture
def client(tmp_path):
    game = tmp_path / "World of Warcraft" / "_forever_"
    account = game / "WTF" / "Account" / "Example Account"
    (account / "SavedVariables").mkdir(parents=True)
    (game / "Wow.exe").touch()
    return game, account


def test_recognizes_game_and_account(client):
    game, account = client
    assert setup.forever_folder(game.parent) == game
    assert setup.accounts(game) == [account]
    assert (
        setup.settings_for(game, account, " Example Guild ", "us", "normal")["guild"]
        == "Example Guild"
    )
    with pytest.raises(ValueError, match="selected Forever installation"):
        setup.settings_for(game, account.parent, "Example Guild", "us", "normal")


def test_upgrade_and_remove_keep_existing_game_and_export_data(client, tmp_path):
    game, account = client
    root = tmp_path / "Desktop App"
    exe = tmp_path / "Setup.exe"
    exe.write_bytes(b"first executable")
    values = setup.settings_for(game, account, "Example Guild", "us", "normal")
    calls = []

    def configure(root, executable=None):
        calls.append((root, executable))

    installed = setup.install(root, values, exe, configure=configure)
    assert calls == [(root, installed)]
    addon = game / "Interface" / "AddOns" / setup.ADDON
    assert (addon / "ForeverRosterExport.toc").exists()
    (addon / "Config.lua").write_text("user preference", encoding="utf-8")
    saved = account / "SavedVariables" / "ForeverRosterExport.lua"
    saved.write_text("original capture", encoding="utf-8")
    output = root / "forever-roster-latest.json"
    output.write_text("original JSON", encoding="utf-8")

    exe.write_bytes(b"updated executable")
    new = setup.install(root, values, exe, configure=configure)
    assert new != installed
    assert json.loads((root / "settings.json").read_text())["executable"] == new.name
    with pytest.raises(ValueError, match="Move the existing JSON"):
        setup.install(root, dict(values, guild="New Guild"), exe, configure=configure)
    setup.remove(root, configure=configure)
    assert calls[-1] == (root, None)
    assert output.read_text(encoding="utf-8") == "original JSON"
    assert saved.read_text(encoding="utf-8") == "original capture"
    assert (addon / "Config.lua").read_text(encoding="utf-8") == "user preference"
    assert not new.exists() and not installed.exists()
    assert not (addon / "ForeverRosterExport.lua").exists()


def test_rolls_back_partial_install_when_startup_fails(client, tmp_path):
    game, account = client
    root = tmp_path / "Desktop App"
    exe = tmp_path / "Setup.exe"
    exe.write_bytes(b"installer")
    values = setup.settings_for(game, account, "Example Guild", "us", "normal")
    prior = game / "Interface" / "AddOns" / setup.ADDON / "ForeverRosterExport.lua"
    prior.parent.mkdir(parents=True)
    prior.write_bytes(b"old addon")

    def unavailable(*args):
        raise OSError("startup failed")

    with pytest.raises(OSError, match="startup failed"):
        setup.install(root, values, exe, configure=unavailable)
    assert prior.read_bytes() == b"old addon"
    assert not (prior.parent / "ForeverRosterExport.toc").exists()
    assert not (root / "settings.json").exists()
    assert list((root / "bin").iterdir()) == []


def test_watcher_detects_account_when_created(client, tmp_path, monkeypatch):
    game, account = client
    config = tmp_path / "settings.json"
    config.write_text(
        json.dumps(setup.settings_for(game, None, "Example Guild", "us", "normal")),
        encoding="utf-8",
    )
    choices = iter([[], [account]])
    monkeypatch.setattr(setup, "accounts", lambda game: next(choices))
    monkeypatch.setattr(setup.time, "sleep", lambda interval: None)
    args = []
    monkeypatch.setattr(setup.watch_forever_roster, "main", args.extend)
    setup.watch_installed(config)
    assert Path(args[0]) == account / "SavedVariables" / "ForeverRosterExport.lua"
    assert Path(args[1]) == tmp_path / "forever-roster-latest.json"
    assert args[2:] == [
        "--guild",
        "Example Guild",
        "--region",
        "us",
        "--ruleset",
        "normal",
    ]


def test_setup_prefills_the_guild_and_installs_the_detected_account(
    client, tmp_path, monkeypatch
):
    import sys
    from types import ModuleType, SimpleNamespace

    game, account = client
    commands = {}
    dialogs = []
    requested = []

    class Value:
        def __init__(self, value=""):
            self.value = value

        def get(self):
            return self.value

        def set(self, value):
            self.value = value

    class Widget:
        def __init__(self, *args, **options):
            self.options = options
            if "command" in options:
                commands[options["text"]] = options["command"]

        def grid(self, **options):
            return None

        def columnconfigure(self, *args, **options):
            return None

        def __setitem__(self, key, value):
            self.options[key] = value

        def __getitem__(self, key):
            return self.options[key]

    class Window:
        def title(self, value):
            assert value == "Forever Roster Export Setup"

        def resizable(self, *size):
            return None

        def mainloop(self):
            commands["Install"]()

        def destroy(self):
            return None

    tkinter = ModuleType("tkinter")
    tkinter.Tk = Window
    tkinter.StringVar = Value
    tkinter.ttk = SimpleNamespace(
        **{name: Widget for name in ("Frame", "Label", "Entry", "Combobox", "Button")}
    )
    tkinter.filedialog = SimpleNamespace(askdirectory=lambda **options: "")
    tkinter.messagebox = SimpleNamespace(
        showinfo=lambda title, message, **options: dialogs.append(message),
        showerror=lambda title, message, **options: pytest.fail(message),
    )
    monkeypatch.setitem(sys.modules, "tkinter", tkinter)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(setup, "app_directory", lambda: tmp_path / "Desktop App")
    monkeypatch.setattr(setup, "detected_game", lambda: game)
    monkeypatch.setattr(setup.os, "startfile", lambda path: None, raising=False)
    monkeypatch.setattr(
        setup, "install", lambda root, settings, exe: requested.append(settings)
    )
    setup.setup_window()
    assert len(requested) == 1
    assert requested[0]["account"] == str(account)
    assert requested[0]["guild"] == "Pull All The Things"
    assert "Restart WoW once" in dialogs[0]


def test_task_action_uses_the_current_user_scope_and_reports_conflict(
    tmp_path, monkeypatch
):
    from types import SimpleNamespace

    monkeypatch.setenv("SystemRoot", str(tmp_path / "Windows"))
    monkeypatch.setattr(setup.subprocess, "CREATE_NO_WINDOW", 0, raising=False)
    observed = []

    def run(args, **kwargs):
        observed.append(kwargs["env"])
        assert args[1:4] == ["-NoProfile", "-NonInteractive", "-EncodedCommand"]
        if kwargs["env"]["PATT_ROSTER_ACTION"] == "install":
            return SimpleNamespace(returncode=0, stderr="")
        return SimpleNamespace(returncode=1, stderr="The task name is already in use.")

    monkeypatch.setattr(setup.subprocess, "run", run)
    exe = tmp_path / "ForeverRosterExport.exe"
    setup.task_action(tmp_path, exe)
    assert observed[0]["PATT_ROSTER_TASK"] == "PATT Forever Roster Export"
    assert observed[0]["PATT_ROSTER_EXE"] == str(exe)
    with pytest.raises(OSError, match="already used"):
        setup.task_action(tmp_path)

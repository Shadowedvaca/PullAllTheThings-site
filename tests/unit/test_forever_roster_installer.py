"""Test installer operations with isolated folders and mocked Windows startup."""

import json
import os
from pathlib import Path
import stat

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
    with pytest.raises(ValueError, match="selected WoW installation"):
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


@pytest.mark.parametrize("entry_kind", ["file", "broken link"])
def test_install_preserves_an_entry_blocking_the_addon_folder(
    client, tmp_path, entry_kind
):
    game, account = client
    addon = game / "Interface" / "AddOns" / setup.ADDON
    addon.parent.mkdir(parents=True)
    missing_target = tmp_path / "old location"
    if entry_kind == "file":
        addon.write_bytes(b"keep this file")
    elif os.name == "nt":
        import _winapi

        missing_target.mkdir()
        _winapi.CreateJunction(str(missing_target), str(addon))
        missing_target.rmdir()
    else:
        addon.symlink_to(missing_target, target_is_directory=True)
    original_target = addon.readlink() if entry_kind == "broken link" else None
    executable = tmp_path / "Setup.exe"
    executable.write_bytes(b"bundled watcher")
    settings = setup.settings_for(game, account, "Example Guild", "us", "normal")

    install_root = tmp_path / "Desktop App"
    setup.install(install_root, settings, executable, configure=lambda *_: None)
    assert (addon / "ForeverRosterExport.toc").is_file()
    (addon / "Config.lua").write_text("guild preferences", encoding="utf-8")
    setup.install(install_root, settings, executable, configure=lambda *_: None)
    assert (addon / "Config.lua").read_text(encoding="utf-8") == "guild preferences"
    backups = list(addon.parent.glob(f"{setup.ADDON}-backup-*"))
    assert len(backups) == 1
    saved = backups[0] / setup.ADDON
    if entry_kind == "file":
        assert saved.read_bytes() == b"keep this file"
    else:
        if os.name == "nt":
            assert saved.lstat().st_reparse_tag == stat.IO_REPARSE_TAG_MOUNT_POINT
        else:
            assert saved.is_symlink()
        assert saved.readlink() == original_target


def test_failed_install_restores_entry_that_blocked_addon_folder(client, tmp_path):
    game, account = client
    addon = game / "Interface" / "AddOns" / setup.ADDON
    addon.parent.mkdir(parents=True)
    addon.write_bytes(b"original file")
    executable = tmp_path / "Setup.exe"
    executable.write_bytes(b"bundled watcher")
    settings = setup.settings_for(game, account, "Example Guild", "us", "normal")
    install_root = tmp_path / "Desktop App"

    def unavailable(*args):
        raise OSError("startup failed")

    with pytest.raises(OSError, match="startup failed"):
        setup.install(install_root, settings, executable, configure=unavailable)
    assert addon.read_bytes() == b"original file"
    assert not list(addon.parent.glob(f"{setup.ADDON}-backup-*"))
    assert not (install_root / "settings.json").exists()


def test_folder_creation_failure_restores_the_original_entry(client, monkeypatch):
    game, _ = client
    addon = game / "Interface" / "AddOns" / setup.ADDON
    addon.parent.mkdir(parents=True)
    addon.write_bytes(b"original file")
    original_mkdir = Path.mkdir

    def denied(path, mode=0o777, parents=False, exist_ok=False):
        if path == addon and not exist_ok:
            raise PermissionError("folder creation denied")
        return original_mkdir(path, mode=mode, parents=parents, exist_ok=exist_ok)

    monkeypatch.setattr(Path, "mkdir", denied)
    with pytest.raises(PermissionError, match="folder creation denied"):
        setup.prepare_addon_folder(addon)
    assert addon.read_bytes() == b"original file"
    assert not list(addon.parent.glob(f"{setup.ADDON}-backup-*"))


def test_failed_restore_keeps_the_backup_and_unrelated_files(client):
    game, _ = client
    addon = game / "Interface" / "AddOns" / setup.ADDON
    addon.parent.mkdir(parents=True)
    addon.write_bytes(b"original file")
    backup = setup.prepare_addon_folder(addon)
    other_file = addon / "added by another program"
    other_file.write_bytes(b"unrelated file")

    with pytest.raises(OSError, match="It is saved at") as error:
        setup.restore_addon_backup(addon, backup, remove_new_folder=True)
    assert str(backup) in str(error.value)
    assert backup.read_bytes() == b"original file"
    assert other_file.read_bytes() == b"unrelated file"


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


def test_configured_install_watches_and_removes_the_website_notes_addon(
    client, tmp_path, monkeypatch
):
    game, account = client
    profile = tmp_path / "upload.env"
    profile.write_text(
        chr(10).join(
            (
                "GUILD_SYNC_API_URL=http://127.0.0.1/api",
                "GUILD_SYNC_API_KEY=synthetic-upload-token",
                "GUILD_SYNC_FOREVER_GUILD=fixture-pve",
                "GUILD_SYNC_FOREVER_REGION=us",
                "GUILD_SYNC_FOREVER_RULESET=pve",
            )
        ),
        encoding="utf-8",
    )
    exe = tmp_path / "Setup.exe"
    exe.write_bytes(b"bundled companion")
    settings = setup.settings_for(game, account, "Fixture Guild", "us", "normal")
    settings["upload_profile"] = str(profile)
    root = tmp_path / "app data"
    setup.install(root, settings, exe, configure=lambda *_: None)
    notes_addon = game / "Interface" / "AddOns" / setup.NOTES_ADDON
    assert (notes_addon / "GuildSyncForever.lua").is_file()
    receipt = root / "settings.json"
    assert b"synthetic-upload-token" not in receipt.read_bytes()

    received = []

    class RecordingThread:
        def __init__(self, *, target, args, daemon):
            assert target is setup.watch_forever_notes.watch and daemon
            received.extend(args)

        def start(self):
            received.append("started")

    monkeypatch.setattr(setup, "Thread", RecordingThread)
    monkeypatch.setattr(setup.watch_forever_roster, "main", lambda args: None)
    setup.watch_installed(receipt)
    assert received[0] == account / "SavedVariables" / "GuildSyncForever.lua"
    assert received[1] == root / "last-upload.json"
    assert received[2].scope["scope_key"] == "fixture-pve"
    assert received[3] == "started"
    setup.remove(root, configure=lambda *_: None)
    assert not (notes_addon / "GuildSyncForever.lua").exists()
    assert profile.is_file()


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


def test_setup_loads_guilds_and_prefills_one_account_for_both_games(
    client, tmp_path, monkeypatch
):
    import sys
    from types import ModuleType, SimpleNamespace

    game, account = client
    retail = game.parent / "_retail_"
    retail.mkdir()
    (retail / "Wow.exe").touch()
    (retail / "WTF" / "Account" / account.name / "SavedVariables").mkdir(parents=True)
    guilds = [
        dict(
            game="forever",
            guild_name="Website Forever Guild",
            region="us",
            ruleset="pve",
            scope_key="forever-guild",
            realm_slug=None,
        ),
        dict(
            game="retail",
            guild_name="Website Retail Guild",
            region="us",
            ruleset="live",
            scope_key="retail-guild",
            realm_slug="senjin",
        ),
    ]
    commands = {}
    displayed_guilds = []
    dialogs = []
    requested = []

    class Value:
        def __init__(self, value=""):
            self.value = value

        def get(self):
            return self.value

        def set(self, value):
            self.value = value

        def trace_add(self, mode, callback):
            self.callback = callback

    class Widget:
        def __init__(self, *args, **options):
            self.options = options
            if "command" in options and "text" in options:
                commands[options["text"]] = options["command"]
            if "show" in options:
                options["textvariable"].set("issued-code")
            if "Development" in options.get("values", ()):
                options["textvariable"].set("Development")

        def grid(self, **options):
            return None

        def grid_remove(self):
            return None

        def columnconfigure(self, *args, **options):
            return None

        def __setitem__(self, key, value):
            self.options[key] = value

        def __getitem__(self, key):
            return self.options[key]

        def bind(self, *_args):
            pass

        def configure(self, **_options):
            pass

        def yview(self):
            pass

        def set(self):
            pass

        def insert(self, _index, value):
            displayed_guilds.append(value)

        def delete(self, *_args):
            displayed_guilds.clear()

    class Window:
        def title(self, value):
            assert value == "GuildSync Setup"

        def resizable(self, *size):
            return None

        def mainloop(self):
            commands["Install"]()

        def destroy(self):
            return None

    tkinter = ModuleType("tkinter")
    tkinter.Tk = Window
    tkinter.StringVar = Value
    tkinter.Listbox = Widget
    tkinter.END = "end"
    tkinter.ttk = SimpleNamespace(
        **{
            name: Widget
            for name in ("Frame", "Label", "Entry", "Combobox", "Button", "Scrollbar")
        }
    )
    tkinter.filedialog = SimpleNamespace(askdirectory=lambda **options: "")
    tkinter.messagebox = SimpleNamespace(
        showinfo=lambda title, message, **options: dialogs.append(message),
        showerror=lambda title, message, **options: pytest.fail(message),
    )
    monkeypatch.setitem(sys.modules, "tkinter", tkinter)
    monkeypatch.setattr(sys, "frozen", True, raising=False)
    monkeypatch.setattr(setup, "app_directory", lambda: tmp_path / "Desktop App")
    monkeypatch.setattr(
        setup, "detected_game", lambda client: game if client == "forever" else retail
    )
    monkeypatch.setattr(setup.os, "startfile", lambda path: None, raising=False)
    monkeypatch.setattr(
        setup, "install", lambda root, settings, exe: requested.append(settings)
    )

    def pair(environment, code):
        assert (environment, code) == ("Development", "issued-code")
        return {
            "guilds": guilds,
            "url": "https://dev.pullallthethings.com/api/guild-sync/forever-upload",
        }

    monkeypatch.setattr(setup.forever_pairing, "pair_guilds", pair)
    setup.setup_window()
    assert len(requested) == 1
    assert requested[0]["account"] == account.name
    assert requested[0]["profiles"] == {
        "retail": {"game": str(retail), "shared": True},
        "forever": {"game": str(game), "shared": True},
    }
    assert requested[0]["device"]["guilds"] == guilds
    assert "Retail | Website Retail Guild | US / senjin" in displayed_guilds
    assert "Setup is complete for Retail and Forever" in dialogs[0]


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


def test_one_installer_keeps_the_legacy_forever_profile_when_adding_retail(
    client, tmp_path, monkeypatch
):
    forever, forever_account = client
    retail = forever.parent / "_retail_"
    retail_account = retail / "WTF" / "Account" / "Synthetic Retail"
    (retail_account / "SavedVariables").mkdir(parents=True)
    (retail / "Wow.exe").touch()
    exe = tmp_path / "Setup.exe"
    exe.write_bytes(b"bundled companion")
    root = tmp_path / "App Data"
    root.mkdir()
    original = setup.settings_for(
        forever, forever_account, "Example Guild", "us", "normal"
    )
    original.pop("client")
    original["upload_device"] = {
        "installation_id": "1" * 32,
        "url": "https://dev.pullallthethings.com/api/guild-sync/forever-upload",
    }
    (root / "settings.json").write_text(json.dumps(original), encoding="utf-8")

    configured = setup.settings_for(
        retail, retail_account, "Example Guild", "us", "live", client="retail"
    )
    configured.update(
        client="retail",
        upload_device={
            "game": "retail",
            "installation_id": "2" * 32,
            "url": "https://dev.pullallthethings.com/api/guild-sync/forever-upload",
        },
    )
    monkeypatch.setattr(setup.watch_forever_notes, "load_device", lambda device: device)
    tasks = []
    setup.install(root, configured, exe, configure=lambda *args: tasks.append(args))
    saved_path = root / "settings.json"
    settings = json.loads(saved_path.read_text(encoding="utf-8"))
    assert settings["profiles"]["forever"] == original
    assert settings["profiles"]["retail"]["account"] == str(retail_account)
    assert (
        retail / "Interface" / "AddOns" / "GuildSyncRetail" / "GuildSyncRetail.lua"
    ).is_file()
    assert not (retail / "Interface" / "AddOns" / "GuildSync").exists()
    assert len(tasks) == 1

    seen = []

    class ImmediateThread:
        def __init__(self, *, target, args, daemon):
            assert daemon
            self.call = lambda: target(*args)

        def start(self):
            self.call()

    monkeypatch.setattr(setup, "Thread", ImmediateThread)
    monkeypatch.setattr(setup.watch_forever_roster, "main", lambda args: None)
    monkeypatch.setattr(
        setup.watch_forever_notes,
        "watch",
        lambda source, receipt, connection: seen.append((source.name, receipt.name)),
    )
    setup.watch_installed(saved_path)
    assert set(seen) == {
        ("GuildSyncForever.lua", "last-upload.json"),
        ("GuildSyncRetail.lua", "retail-last-upload.json"),
    }


def test_shared_install_starts_both_games_and_keeps_pve_as_normal_in_local_json(
    client, tmp_path, monkeypatch
):
    forever, account = client
    retail = forever.parent / "_retail_"
    retail.mkdir()
    (retail / "Wow.exe").touch()
    (retail / "WTF" / "Account" / account.name / "SavedVariables").mkdir(parents=True)
    root = tmp_path / "Installer"
    exe = tmp_path / "Setup.exe"
    exe.write_bytes(b"synthetic installer")
    device = {
        "url": "https://dev.pullallthethings.com/api/guild-sync/forever-upload",
        "installation_id": "a" * 32,
        "guilds": [
            dict(
                game="forever",
                guild_name="Example Guild",
                region="us",
                ruleset="pve",
                scope_key="forever-fixture",
            ),
            dict(
                game="retail",
                guild_name="Example Guild",
                region="us",
                ruleset="live",
                scope_key="retail-fixture",
                realm_slug="senjin",
            ),
        ],
    }
    config = setup.shared_settings(
        {"forever": forever, "retail": retail}, account.name, device
    )
    monkeypatch.setattr(
        setup.forever_pairing, "read_secret", lambda _: {"key": "fixture-key"}
    )
    task_actions = []
    installed = setup.install(
        root, config, exe, configure=lambda *args: task_actions.append(args)
    )
    assert task_actions == [(root, installed)]
    assert (
        forever / "Interface" / "AddOns" / "GuildSyncForever" / "GuildSyncForever.toc"
    ).is_file()
    assert (
        retail / "Interface" / "AddOns" / "GuildSyncRetail" / "GuildSyncRetail.toc"
    ).is_file()
    config_file = root / "settings.json"
    persisted = json.loads(config_file.read_text(encoding="utf-8"))
    assert persisted["account"] == account.name and persisted["device"] == device
    assert "fixture-key" not in config_file.read_text(encoding="utf-8")

    class InlineThread:
        def __init__(self, *, target, args, daemon):
            self.target = target
            self.args = args

        def start(self):
            self.target(*self.args)

    observed = {}
    monkeypatch.setattr(setup, "Thread", InlineThread)
    monkeypatch.setattr(
        setup.watch_forever_notes,
        "watch_shared",
        lambda source, receipt, connections: observed.update(
            {source.name: (receipt, connections)}
        ),
    )
    monkeypatch.setattr(
        setup.watch_forever_roster, "main", lambda argv: observed.update(local=argv)
    )
    setup.watch_installed(config_file)
    for client_name, receipt in (
        ("Forever", "last-upload.json"),
        ("Retail", "retail-last-upload.json"),
    ):
        actual_receipt, connections = observed[f"GuildSync{client_name}.lua"]
        assert actual_receipt.name == receipt
        assert connections[0].api_key == "fixture-key"
        assert connections[0].scope["game"] == client_name.lower()
    assert observed["GuildSyncForever.lua"][1][0].scope["ruleset"] == "pve"
    assert observed["local"][-2:] == ["--ruleset", "normal"]

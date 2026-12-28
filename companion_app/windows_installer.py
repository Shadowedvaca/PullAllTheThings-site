"""Windows setup and background launcher for the Retail and Forever companion."""

import contextlib
import ctypes
import hashlib
import json
import os
import re
import stat
import subprocess
import sys
import time
from pathlib import Path
from tempfile import NamedTemporaryFile, mkdtemp
from threading import Thread

from companion_app import forever_pairing, watch_forever_notes, watch_forever_roster

APP = "GuildSync"
ADDON = "ForeverRosterExport"
NOTES_ADDON = "GuildSyncForever"
CLIENT_ADDONS = {"forever": NOTES_ADDON, "retail": "GuildSyncRetail"}
TASK = "PATT Forever Roster Export"
ADDON_FILES = ("Config.lua", "ForeverRosterExport.lua", "ForeverRosterExport.toc")
NOTES_ADDON_FILES = ("GuildSyncForever.lua", "GuildSyncForever.toc")

TASK_SCRIPT = r"""
$ErrorActionPreference = 'Stop'
$name = $env:PATT_ROSTER_TASK
$root = $env:PATT_ROSTER_ROOT
$existing = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
if ($existing) {
    $actions = @($existing.Actions)
    if ($actions.Count -ne 1) { throw 'The task name is already in use.' }
    $action = $actions[0]
    $legacy = $action.WorkingDirectory -eq $root -and
        $action.Arguments -like '-m companion_app.watch_forever_roster *' -and
        $action.Arguments.Contains((Join-Path $root 'forever-roster-latest.json'))
    $managed = $action.WorkingDirectory -eq $root -and
        $action.Execute -like (([WildcardPattern]::Escape((Join-Path $root 'bin\'))) + 'ForeverRosterExport-*.exe') -and
        $action.Arguments -eq ('--watch "' + (Join-Path $root 'settings.json') + '"')
    if (-not ($legacy -or $managed)) { throw 'The task name is already in use.' }
}

function Stop-OwnedWatcher($task) {
    if ($task.State -eq 'Running') { Stop-ScheduledTask -TaskName $name -TaskPath '\' }
    $command = $task.Actions[0]
    $image = [IO.Path]::GetFileName($command.Execute).Replace("'", "''")
    for ($attempt = 0; $attempt -lt 10; $attempt++) {
        $processes = @(Get-CimInstance Win32_Process -Filter "Name = '$image'" | Where-Object {
            $_.ExecutablePath -eq $command.Execute -and $_.CommandLine -and
            $_.CommandLine.EndsWith($command.Arguments, [StringComparison]::OrdinalIgnoreCase)
        })
        if (-not $processes.Count) { return }
        foreach ($process in $processes) {
            Stop-Process -Id $process.ProcessId -ErrorAction SilentlyContinue
        }
        Start-Sleep -Milliseconds 250
    }
    throw 'The previous roster watcher could not be stopped.'
}

if ($env:PATT_ROSTER_ACTION -eq 'remove') {
    if ($existing) {
        Stop-OwnedWatcher $existing
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
    }
    exit
}

$original = $null
if ($existing) {
    $original = Export-ScheduledTask -TaskName $name -TaskPath '\'
}
$user = [Security.Principal.WindowsIdentity]::GetCurrent().Name
$principal = New-ScheduledTaskPrincipal -UserId $user -LogonType Interactive -RunLevel Limited
$trigger = New-ScheduledTaskTrigger -AtLogOn -User $user
$settings = New-ScheduledTaskSettingsSet -MultipleInstances IgnoreNew -ExecutionTimeLimit ([TimeSpan]::Zero) -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries
$arguments = '--watch "' + (Join-Path $root 'settings.json') + '"'
$action = New-ScheduledTaskAction -Execute $env:PATT_ROSTER_EXE -Argument $arguments -WorkingDirectory $root
try {
    if ($existing) { Stop-OwnedWatcher $existing }
    Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Upload public WoW guild notes and update the local Forever roster JSON.' -Force | Out-Null
    Start-ScheduledTask -TaskName $name -TaskPath '\'
    for ($attempt = 0; $attempt -lt 20; $attempt++) {
        if ((Get-ScheduledTask -TaskName $name -TaskPath '\').State -eq 'Running') { exit }
        Start-Sleep -Milliseconds 250
    }
    throw 'The installed companion did not stay running.'
} catch {
    $failed = Get-ScheduledTask -TaskName $name -TaskPath '\' -ErrorAction SilentlyContinue
    if ($failed -and $failed.Actions[0].Execute -eq $env:PATT_ROSTER_EXE) { Stop-OwnedWatcher $failed }
    if ($original) {
        Register-ScheduledTask -TaskName $name -TaskPath '\' -Xml $original -Force | Out-Null
    } elseif ($failed) {
        Unregister-ScheduledTask -TaskName $name -TaskPath '\' -Confirm:$false
    }
    throw
}
"""


def app_directory():
    return Path(os.environ["LOCALAPPDATA"]) / "PATT" / ADDON


def addon_payload(name=ADDON):
    base = (
        Path(sys._MEIPASS)
        if getattr(sys, "frozen", False)
        else Path(__file__).resolve().parents[1]
    )
    return base / "wow_addon" / name


def game_folder(path, client="forever"):
    path = Path(path).resolve()
    folder = f"_{client}_"
    if path.name.lower() != folder:
        path = path / folder
    executable_names = (
        ("Wow.exe", "WowForever.exe") if client == "forever" else ("Wow.exe",)
    )
    if not any((path / exe).is_file() for exe in executable_names):
        raise ValueError(f"Choose the World of Warcraft or {folder} folder.")
    return path


def forever_folder(path):
    return game_folder(path)


def detected_game(client="forever"):
    roots = []
    if os.name == "nt":
        drives = ctypes.windll.kernel32.GetLogicalDrives()
        for index in range(26):
            if drives & (1 << index):
                drive = Path(f"{chr(65 + index)}:\\")
                roots.extend(
                    (
                        drive,
                        drive / "Games",
                        drive / "Program Files",
                        drive / "Program Files (x86)",
                    )
                )
    matches = set()
    for root in roots:
        try:
            matches.add(game_folder(root / "World of Warcraft", client))
        except (OSError, ValueError):
            continue
    return next(iter(matches)) if len(matches) == 1 else None


def accounts(path):
    root = path / "WTF" / "Account"
    if not root.is_dir():
        return []
    return sorted(
        folder.resolve()
        for folder in root.iterdir()
        if (folder / "SavedVariables").is_dir()
    )


def settings_for(game, account, guild, region, ruleset, *, client="forever"):
    if client not in CLIENT_ADDONS:
        raise ValueError("Choose Retail or Forever.")
    game = game_folder(game, client)
    if client == "retail":
        ruleset = "live"
    guild = guild.strip()
    if not guild:
        raise ValueError("Enter the guild name as it appears in WoW.")
    if region not in watch_forever_roster._REGIONS or (
        client == "forever" and ruleset not in watch_forever_roster._RULESETS
    ):
        raise ValueError("Choose the guild's region and ruleset.")
    account = Path(account).resolve() if account else None
    if account is not None and account not in accounts(game):
        raise ValueError("Choose an account from the selected WoW installation.")
    return {
        "client": client,
        "game": str(game),
        "account": str(account) if account else None,
        "guild": guild,
        "region": region,
        "ruleset": ruleset,
    }


def task_action(root, executable=None, *, task_name=TASK):
    import base64

    powershell = (
        Path(os.environ["SystemRoot"])
        / "System32/WindowsPowerShell/v1.0/powershell.exe"
    )
    env = dict(os.environ)
    env.update(
        PATT_ROSTER_ROOT=str(root),
        PATT_ROSTER_EXE=str(executable or ""),
        PATT_ROSTER_TASK=task_name,
        PATT_ROSTER_ACTION="install" if executable else "remove",
    )
    result = subprocess.run(
        [
            str(powershell),
            "-NoProfile",
            "-NonInteractive",
            "-EncodedCommand",
            base64.b64encode(TASK_SCRIPT.encode("utf-16-le")).decode("ascii"),
        ],
        env=env,
        capture_output=True,
        text=True,
        timeout=45,
        creationflags=subprocess.CREATE_NO_WINDOW,
    )
    if result.returncode:
        details = result.stderr.strip()
        if "already in use" in details:
            raise OSError(
                "The Windows sign-in task name is already used by another program."
            )
        raise OSError(
            "Windows could not start the background companion. Check Task Scheduler and try again."
        )


def replace_bytes(path, content):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = None
    try:
        with NamedTemporaryFile(dir=path.parent, delete=False) as output:
            temporary = Path(output.name)
            output.write(content)
        os.replace(temporary, path)
    finally:
        if temporary is not None:
            temporary.unlink(missing_ok=True)


def restore_addon_backup(addon, backup, *, remove_new_folder=False):
    try:
        if remove_new_folder:
            addon.rmdir()
        backup.rename(addon)
    except OSError as exc:
        raise OSError(
            f"Setup could not restore the previous addon entry. It is saved at {backup}."
        ) from exc
    backup.parent.rmdir()


def prepare_addon_folder(addon):
    """Preserve a file or broken link occupying the addon directory name."""
    try:
        addon.mkdir(parents=True, exist_ok=True)
        return None
    except FileExistsError as exc:
        if not addon.parent.is_dir():
            raise OSError(f"WoW AddOns must be a folder: {addon.parent}") from exc
        if addon.is_dir():
            return None
        entry = addon.lstat()
        is_reparse_point = (
            getattr(entry, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT
        )
        if stat.S_ISDIR(entry.st_mode) and not is_reparse_point:
            raise OSError(
                f"Setup could not open the existing addon folder: {addon}"
            ) from exc

    backup_folder = Path(mkdtemp(prefix=f"{addon.name}-backup-", dir=addon.parent))
    backup = backup_folder / addon.name
    try:
        addon.rename(backup)
    except OSError:
        backup_folder.rmdir()
        raise
    try:
        addon.mkdir()
    except OSError:
        restore_addon_backup(addon, backup)
        raise
    return backup


def profiles_from(settings):
    if "profiles" in settings:
        return settings["profiles"]
    return {settings.get("client", "forever"): settings} if settings else {}


def notes_files(client):
    name = CLIENT_ADDONS[client]
    return f"{name}.lua", f"{name}.toc"


def plan_client(client, settings, old, root, shared_device=None):
    if old and old["game"] != settings["game"]:
        raise ValueError(
            "Remove the previous setup before choosing a different folder for this WoW client."
        )
    if (
        client == "forever"
        and not shared_device
        and old
        and (root / "forever-roster-latest.json").exists()
        and any(old.get(key) != settings[key] for key in ("guild", "region", "ruleset"))
    ):
        raise ValueError(
            "Move the existing JSON to a safe location before changing its guild or game scope."
        )

    addons = game_folder(settings["game"], client) / "Interface" / "AddOns"
    folders = []
    files = {}
    hashes = {}
    if client == "forever":
        addon = addons / ADDON
        folders.append(addon)
        for name in ADDON_FILES:
            target = addon / name
            content = (addon_payload() / name).read_bytes()
            if name == "Config.lua" and target.exists():
                previous_config = (old or {}).get("addon_hashes", {}).get(name)
                if previous_config:
                    hashes[name] = previous_config
                continue
            files[target] = content
            hashes[name] = hashlib.sha256(content).hexdigest()

    notes_hashes = (old or {}).get("notes_addon_hashes", {})
    profile = settings.get("upload_profile")
    device = settings.get("upload_device")
    if client == "retail" and not (device or shared_device):
        raise ValueError("Enter a Retail guild pairing code in Setup.")
    if shared_device or device or profile:
        if shared_device:
            if not watch_forever_notes.load_shared_device(shared_device, client):
                raise ValueError(
                    f"The pairing does not include a {client.title()} guild."
                )
        elif device:
            if device.get("game", "forever") != client:
                raise ValueError("This pairing code belongs to the other WoW client.")
            watch_forever_notes.load_device(device)
        else:
            watch_forever_notes.load_connection(
                Path(profile), region=settings["region"]
            )
        addon_name = CLIENT_ADDONS[client]
        notes_addon = addons / addon_name
        folders.append(notes_addon)
        notes_file, toc = notes_files(client)
        packaged_files = {
            notes_file: (
                addon_payload(NOTES_ADDON) / NOTES_ADDON_FILES[0]
            ).read_bytes(),
            toc: (addon_payload(addon_name) / toc).read_bytes(),
        }
        notes_hashes = {}
        for name, content in packaged_files.items():
            files[notes_addon / name] = content
            notes_hashes[name] = hashlib.sha256(content).hexdigest()

    return (
        folders,
        files,
        dict(settings, addon_hashes=hashes, notes_addon_hashes=notes_hashes),
    )


def install(root, settings, executable, *, configure=task_action):
    existing_path = root / "settings.json"
    existing = (
        json.loads(existing_path.read_text(encoding="utf-8"))
        if existing_path.exists()
        else {}
    )
    profiles = profiles_from(existing)
    shared_device = settings.get("device")
    additions = (
        settings["profiles"]
        if shared_device
        else {settings.get("client", "forever"): settings}
    )
    receipt = {"profiles": profiles}
    if "device" in existing:
        receipt.update(device=existing["device"], account=existing["account"])
    if shared_device:
        receipt.update(device=shared_device, account=settings["account"])
        if any(
            p.get("shared") and client not in additions
            for client, p in profiles.items()
        ):
            raise ValueError(
                "Remove the previous setup before removing a configured WoW folder."
            )
    folders = []
    files = {}
    for client, setup in additions.items():
        addon_folders, addon_files, profile = plan_client(
            client, setup, profiles.get(client), root, shared_device
        )
        folders.extend(addon_folders)
        files.update(addon_files)
        profiles[client] = profile
    app = executable.read_bytes()
    app_hash = hashlib.sha256(app).hexdigest()
    installed = root / "bin" / f"ForeverRosterExport-{app_hash[:16]}.exe"
    if not installed.exists():
        files[installed] = app
    elif hashlib.sha256(installed.read_bytes()).hexdigest() != app_hash:
        raise OSError("The installed executable differs from the setup package.")
    receipt["executable"] = installed.name
    files[existing_path] = json.dumps(receipt, indent=2).encode("utf-8")
    changed = {}
    backups = []
    try:
        for folder in folders:
            backup = prepare_addon_folder(folder)
            if backup is not None:
                backups.append((folder, backup))
        for path, content in files.items():
            before = path.read_bytes() if path.exists() else None
            if before != content:
                replace_bytes(path, content)
                changed[path] = before
        configure(root, installed)
    except (OSError, subprocess.SubprocessError):
        for path, before in reversed(list(changed.items())):
            if before is None:
                path.unlink(missing_ok=True)
            else:
                replace_bytes(path, before)
        for folder, backup in reversed(backups):
            restore_addon_backup(folder, backup, remove_new_folder=True)
        raise
    return installed


def remove(root, *, configure=task_action):
    config = root / "settings.json"
    if not config.is_file():
        raise ValueError("This installer has no setup to remove.")
    saved = json.loads(config.read_text(encoding="utf-8"))
    profiles = profiles_from(saved)
    game_folders = {
        client: game_folder(settings["game"], client)
        for client, settings in profiles.items()
    }
    configure(root)
    for client, settings in profiles.items():
        addons = game_folders[client] / "Interface" / "AddOns"
        managed = [
            (
                CLIENT_ADDONS[client],
                notes_files(client),
                settings.get("notes_addon_hashes", {}),
            )
        ]
        if client == "forever":
            managed.append((ADDON, ADDON_FILES, settings.get("addon_hashes", {})))
        for addon, names, hashes in managed:
            for name, digest in hashes.items():
                path = addons / addon / name
                if (
                    name in names
                    and path.is_file()
                    and hashlib.sha256(path.read_bytes()).hexdigest() == digest
                ):
                    path.unlink()
    bin_dir = root / "bin"
    if bin_dir.is_dir():
        for path in bin_dir.iterdir():
            if (
                re.fullmatch(r"ForeverRosterExport-[0-9a-f]{16}\.exe", path.name)
                and path.resolve() != Path(sys.executable).resolve()
            ):
                path.unlink()
    devices = [
        saved.get("device"),
        *(p.get("upload_device") for p in profiles.values()),
    ]
    targets = {
        forever_pairing.device_target(d["url"], d["installation_id"])
        for d in devices
        if d
    }
    for target in targets:
        forever_pairing.delete_secret(target)
    config.unlink()


def watch_installed(config):
    saved = json.loads(config.read_text(encoding="utf-8"))
    profiles = profiles_from(saved)
    if not profiles:
        raise ValueError("Run Setup to install GuildSync.")
    primary = "forever" if "forever" in profiles else "retail"

    def run(client, settings):
        if settings.get("shared"):
            watch_shared_profile(
                config, client, settings, saved["account"], saved["device"]
            )
        else:
            watch_profile(config, client, settings)

    for client, settings in profiles.items():
        if client != primary:
            Thread(target=run, args=(client, settings), daemon=True).start()
    run(primary, profiles[primary])


def receipt_filename(client):
    return "last-upload.json" if client == "forever" else "retail-last-upload.json"


def watch_profile(config, client, settings):
    game = Path(settings["game"])
    if settings["account"]:
        account = Path(settings["account"])
    else:
        while True:
            candidates = accounts(game)
            if len(candidates) == 1:
                account = candidates[0]
                break
            time.sleep(2)
    saved = account / "SavedVariables"
    profile = settings.get("upload_profile")
    device = settings.get("upload_device")
    if device or profile:
        try:
            connection = (
                watch_forever_notes.load_device(device)
                if device
                else watch_forever_notes.load_connection(
                    Path(profile), region=settings["region"]
                )
            )
        except (OSError, ValueError, KeyError, TypeError):
            print(
                f"{client.title()} upload needs a valid connection. Run Setup to pair this client.",
                flush=True,
            )
        else:
            args = (
                saved / notes_files(client)[0],
                config.parent / receipt_filename(client),
                connection,
            )
            if client == "retail":
                watch_forever_notes.watch(*args)
                return
            Thread(target=watch_forever_notes.watch, args=args, daemon=True).start()
    if client == "retail":
        return
    source = saved / f"{ADDON}.lua"
    output = config.parent / "forever-roster-latest.json"
    watch_forever_roster.main(
        [
            str(source),
            str(output),
            "--guild",
            settings["guild"],
            "--region",
            settings["region"],
            "--ruleset",
            settings["ruleset"],
        ]
    )


def account_name(value):
    name = value.strip()
    if (
        not name
        or len(name) > 128
        or name in (".", "..")
        or any(c in name for c in '<>:"/\\|?*')
        or any(ord(c) < 32 for c in name)
        or name.endswith(".")
    ):
        raise ValueError("Choose or enter the WoW account folder name.")
    return name


def shared_settings(paths, name, device):
    name = account_name(name)
    authorized = {guild["game"] for guild in device["guilds"]}
    profiles = {
        client: {"game": str(game_folder(path, client)), "shared": True}
        for client, path in paths.items()
        if path and client in authorized
    }
    if not profiles:
        raise ValueError(
            "Choose the installation folder for at least one game in the pairing."
        )
    return {"account": name, "device": device, "profiles": profiles}


def watch_shared_profile(config, client, settings, name, device):
    game = Path(settings["game"])
    name = account_name(name)
    while True:
        account = next(
            (
                path
                for path in accounts(game)
                if path.name.casefold() == name.casefold()
            ),
            None,
        )
        if account is not None:
            break
        time.sleep(2)
    saved = account / "SavedVariables"
    connections = watch_forever_notes.load_shared_device(device, client)
    if not connections:
        raise ValueError(f"No authorized {client.title()} guilds. Run Setup again.")
    args = (
        saved / notes_files(client)[0],
        config.parent / receipt_filename(client),
        connections,
    )
    local_rosters = []
    if client == "forever":
        for connection in connections:
            guild = connection.scope
            # The site's PvE scope uses the existing local JSON "normal" label.
            ruleset = "normal" if guild["ruleset"] == "pve" else guild["ruleset"]
            if (
                ruleset not in watch_forever_roster._RULESETS
                or guild["region"] not in watch_forever_roster._REGIONS
            ):
                print(
                    f"Local roster JSON is unavailable for {guild['scope_key']}.",
                    flush=True,
                )
                continue
            filename = (
                "forever-roster-latest.json"
                if len(connections) == 1
                else ("forever-roster-" + guild["scope_key"] + ".json")
            )
            local_rosters.append(
                [
                    str(saved / f"{ADDON}.lua"),
                    str(config.parent / filename),
                    "--guild",
                    guild["guild_name"],
                    "--region",
                    guild["region"],
                    "--ruleset",
                    ruleset,
                ]
            )
    for argv in local_rosters:
        Thread(target=watch_forever_roster.main, args=(argv,), daemon=True).start()
    watch_forever_notes.watch_shared(*args)


def setup_window():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    base = app_directory()
    receipt = base / "settings.json"
    saved = json.loads(receipt.read_text(encoding="utf-8")) if receipt.exists() else {}
    profiles = profiles_from(saved)
    environments = {
        name: host
        for name, host in forever_pairing.UPLOAD_HOSTS.items()
        if name != forever_pairing.SITE_PASSWORD_ENVIRONMENT
    }
    saved_device = saved.get("device", {})
    default_env = next(
        (
            name
            for name, host in environments.items()
            if saved_device.get("url") == f"https://{host}{forever_pairing.UPLOAD_PATH}"
        ),
        "Production",
    )

    window = tk.Tk()
    window.title(APP + " Setup")
    window.resizable(False, False)
    panel = ttk.Frame(window, padding=20)
    panel.grid()
    panel.columnconfigure(1, weight=1)
    environment = tk.StringVar(value=default_env)
    pairing_code = tk.StringVar()
    account = tk.StringVar()
    paths = {}
    device = None
    loaded_for = None

    ttk.Label(panel, text=APP, font=("Segoe UI", 16, "bold")).grid(
        row=0, columnspan=3, sticky="w", pady=(0, 14)
    )

    def label(text, row):
        ttk.Label(panel, text=text).grid(
            row=row, column=0, sticky="w", padx=(0, 12), pady=5
        )

    label("Website environment", 1)
    ttk.Combobox(
        panel, textvariable=environment, values=tuple(environments), state="readonly"
    ).grid(row=1, column=1, sticky="ew")
    label("Pairing code", 2)
    ttk.Entry(panel, textvariable=pairing_code, show="•", width=48).grid(
        row=2, column=1, sticky="ew"
    )

    label("Guilds from Player Manager", 3)
    guild_list = tk.Listbox(panel, height=5, width=52, exportselection=False)
    guild_list.grid(row=3, column=1, sticky="ew", pady=(6, 6))
    scrollbar = ttk.Scrollbar(panel, orient="vertical", command=guild_list.yview)
    scrollbar.grid(row=3, column=2, sticky="nsw", pady=(6, 6))
    guild_list.configure(yscrollcommand=scrollbar.set)
    guild_list.insert(tk.END, "Load guilds using your pairing code.")

    def browse(client):
        selected = filedialog.askdirectory(
            title=f"Choose the {client.title()} or World of Warcraft folder",
            parent=window,
        )
        if selected:
            paths[client].set(selected)
            refresh_accounts()

    for row, client in enumerate(("retail", "forever"), start=4):
        initial = profiles.get(client, {}).get("game") or detected_game(client)
        paths[client] = tk.StringVar(value=str(initial or ""))
        label(f"{client.title()} folder", row)
        field = ttk.Entry(panel, textvariable=paths[client])
        field.grid(row=row, column=1, sticky="ew")
        field.bind("<FocusOut>", lambda _event: refresh_accounts())
        ttk.Button(panel, text="Browse…", command=lambda c=client: browse(c)).grid(
            row=row, column=2, padx=(8, 0)
        )

    label("WoW account", 6)
    choices = ttk.Combobox(panel, textvariable=account)
    choices.grid(row=6, column=1, sticky="ew")

    def refresh_accounts():
        by_game = []
        for client, path in paths.items():
            if not path.get().strip():
                continue
            try:
                found = {
                    p.name.casefold(): p.name
                    for p in accounts(game_folder(path.get().strip(), client))
                }
            except (OSError, ValueError):
                continue
            if found:
                by_game.append(found)
        names = {key: label for found in by_game for key, label in found.items()}
        choices["values"] = sorted(names.values())
        if not account.get() and by_game:
            shared = set(by_game[0]).intersection(*by_game[1:])
            if len(shared) == 1:
                account.set(names[shared.pop()])

    if saved.get("account"):
        account.set(saved["account"])
    else:
        old_accounts = {
            Path(p["account"]).name for p in profiles.values() if p.get("account")
        }
        if len(old_accounts) == 1:
            account.set(old_accounts.pop())
    refresh_accounts()

    def load_guilds():
        nonlocal device, loaded_for
        selection = environment.get(), pairing_code.get().strip()
        if loaded_for == selection and device:
            return device
        url = f"https://{environments[selection[0]]}{forever_pairing.UPLOAD_PATH}"
        if selection[1]:
            configuration = forever_pairing.pair_guilds(*selection)
        elif saved_device.get("url") == url:
            configuration = forever_pairing.refresh_guilds(saved_device)
        else:
            raise ValueError("Enter the pairing code from Player Manager.")
        device, loaded_for = configuration, selection
        guild_list.delete(0, tk.END)
        for guild in device["guilds"]:
            location = (
                guild["realm_slug"] if guild["game"] == "retail" else guild["ruleset"]
            )
            guild_list.insert(
                tk.END,
                f"{guild['game'].title()} | {guild['guild_name']} | {guild['region'].upper()} / {location}",
            )
        return device

    def show_guilds():
        try:
            load_guilds()
        except (OSError, ValueError) as exc:
            guild_list.delete(0, tk.END)
            messagebox.showerror(APP, str(exc), parent=window)

    ttk.Button(panel, text="Load guilds", command=show_guilds).grid(
        row=2, column=2, padx=(8, 0)
    )

    def finish():
        try:
            if not getattr(sys, "frozen", False):
                raise ValueError("Run the bundled Windows setup executable.")
            setup = shared_settings(
                {client: field.get().strip() for client, field in paths.items()},
                account.get(),
                load_guilds(),
            )
            install(base, setup, Path(sys.executable))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            messagebox.showerror(APP, str(exc), parent=window)
            return
        games = " and ".join(client.title() for client in setup["profiles"])
        messagebox.showinfo(
            APP,
            f"Setup is complete for {games}. Restart each game when ready to load its addon. "
            "Log in and out to send the first roster.",
            parent=window,
        )
        os.startfile(base)
        window.destroy()

    def uninstall():
        if not messagebox.askyesno(
            APP,
            "Remove GuildSync for all configured games? Your roster JSON and WoW saves will be kept.",
            parent=window,
        ):
            return
        try:
            remove(base)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            messagebox.showerror(APP, str(exc), parent=window)
            return
        messagebox.showinfo(APP, "GuildSync has been removed.", parent=window)
        window.destroy()

    buttons = ttk.Frame(panel)
    buttons.grid(row=7, columnspan=3, sticky="e", pady=(14, 0))
    if receipt.exists():
        ttk.Button(buttons, text="Remove All", command=uninstall).grid(
            row=0, column=0, padx=8
        )
    ttk.Button(buttons, text="Install", command=finish).grid(row=0, column=1)
    window.mainloop()


def main():
    if len(sys.argv) == 3 and sys.argv[1] == "--watch":
        config = Path(sys.argv[2])
        with (config.parent / "watcher.log").open("w", encoding="utf-8") as log:
            with contextlib.redirect_stdout(log), contextlib.redirect_stderr(log):
                watch_installed(config)
    else:
        setup_window()


if __name__ == "__main__":
    main()

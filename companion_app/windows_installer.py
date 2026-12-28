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
DEFAULT_GUILD = "Pull All The Things"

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


def install(root, settings, executable, *, configure=task_action):
    existing_path = root / "settings.json"
    existing = (
        json.loads(existing_path.read_text(encoding="utf-8"))
        if existing_path.exists()
        else {}
    )
    profiles = profiles_from(existing)
    client = settings.get("client", "forever")
    old = profiles.get(client)
    if old and old["game"] != settings["game"]:
        raise ValueError(
            "Remove the previous setup before choosing a different folder for this WoW client."
        )
    if (
        client == "forever"
        and old
        and (root / "forever-roster-latest.json").exists()
        and any(old.get(key) != settings[key] for key in ("guild", "region", "ruleset"))
    ):
        raise ValueError(
            "Move the existing JSON to a safe location before changing its guild or game scope."
        )

    app = executable.read_bytes()
    app_hash = hashlib.sha256(app).hexdigest()
    installed = root / "bin" / f"ForeverRosterExport-{app_hash[:16]}.exe"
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
    if client == "retail" and not device:
        raise ValueError("Enter a Retail guild pairing code in Setup.")
    if device or profile:
        if device:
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

    if not installed.exists():
        files[installed] = app
    elif hashlib.sha256(installed.read_bytes()).hexdigest() != app_hash:
        raise OSError("The installed executable differs from the setup package.")
    profiles[client] = dict(
        settings, addon_hashes=hashes, notes_addon_hashes=notes_hashes
    )
    receipt = {"profiles": profiles, "executable": installed.name}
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
    for settings in profiles.values():
        if device := settings.get("upload_device"):
            forever_pairing.delete_secret(
                forever_pairing.device_target(device["url"], device["installation_id"])
            )
    config.unlink()


def watch_installed(config):
    profiles = profiles_from(json.loads(config.read_text(encoding="utf-8")))
    if not profiles:
        raise ValueError("Run Setup to install GuildSync.")
    primary = "forever" if "forever" in profiles else "retail"
    for client, settings in profiles.items():
        if client != primary:
            Thread(
                target=watch_profile, args=(config, client, settings), daemon=True
            ).start()
    watch_profile(config, primary, profiles[primary])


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


def setup_window():
    import tkinter as tk
    from tkinter import filedialog, messagebox, ttk

    base = app_directory()
    receipt = base / "settings.json"
    profiles = (
        profiles_from(json.loads(receipt.read_text(encoding="utf-8")))
        if receipt.exists()
        else {}
    )
    detected = {client: detected_game(client) for client in CLIENT_ADDONS}
    default_client = (
        "retail"
        if (
            "forever" not in profiles
            and (
                "retail" in profiles
                or detected["forever"] is None
                and detected["retail"]
            )
        )
        else "forever"
    )
    window = tk.Tk()
    window.title(APP + " Setup")
    window.resizable(False, False)
    panel = ttk.Frame(window, padding=20)
    panel.grid()
    panel.columnconfigure(1, weight=1)
    client_name = tk.StringVar(value=default_client.title())
    game = tk.StringVar()
    account = tk.StringVar()
    guild = tk.StringVar()
    region = tk.StringVar()
    ruleset = tk.StringVar()
    environment = tk.StringVar(value="Production")
    pairing_code = tk.StringVar()
    gateway_user = tk.StringVar()
    gateway_password = tk.StringVar()

    ttk.Label(panel, text=APP, font=("Segoe UI", 16, "bold")).grid(
        row=0, columnspan=3, sticky="w", pady=(0, 14)
    )

    def label(text, row):
        ttk.Label(panel, text=text).grid(
            row=row, column=0, sticky="w", padx=(0, 12), pady=5
        )

    def combo(text, row, value, values):
        label(text, row)
        widget = ttk.Combobox(
            panel, textvariable=value, values=values, state="readonly"
        )
        widget.grid(row=row, column=1, sticky="ew")
        return widget

    combo("WoW version", 1, client_name, ("Forever", "Retail"))
    label("WoW folder", 2)
    ttk.Entry(panel, textvariable=game, width=48).grid(row=2, column=1, sticky="ew")
    choices = combo("WoW account", 3, account, ())

    def refresh(preferred=None):
        try:
            available = (
                accounts(game_folder(game.get(), client_name.get().lower()))
                if game.get()
                else []
            )
        except (OSError, ValueError):
            available = []
        names = [path.name for path in available]
        choices["values"] = names or ["Detect after first login"]
        preferred_name = Path(preferred).name if preferred else None
        account.set(
            preferred_name
            if preferred_name in names
            else (choices["values"][0] if len(names) <= 1 else "")
        )

    def browse():
        selected = filedialog.askdirectory(
            title="Choose the World of Warcraft folder", parent=window
        )
        if selected:
            game.set(selected)
            refresh()

    ttk.Button(panel, text="Browse…", command=browse).grid(row=2, column=2, padx=(8, 0))
    label("Guild name", 4)
    ttk.Entry(panel, textvariable=guild).grid(row=4, column=1, sticky="ew")
    combo("Region", 5, region, watch_forever_roster._REGIONS)
    ruleset_field = combo("Ruleset", 6, ruleset, watch_forever_roster._RULESETS)
    combo("Website environment", 7, environment, tuple(forever_pairing.UPLOAD_HOSTS))

    label("Pairing code", 8)
    ttk.Entry(panel, textvariable=pairing_code, show="•").grid(
        row=8, column=1, sticky="ew"
    )
    gateway = ttk.Frame(panel)
    gateway.grid(row=9, columnspan=3, sticky="ew", pady=(6, 0))
    ttk.Label(gateway, text="Site username").grid(row=0, column=0, sticky="w")
    ttk.Entry(gateway, textvariable=gateway_user).grid(row=0, column=1, sticky="ew")
    ttk.Label(gateway, text="Site password").grid(row=1, column=0, sticky="w")
    ttk.Entry(gateway, textvariable=gateway_password, show="•").grid(
        row=1, column=1, sticky="ew"
    )
    gateway.columnconfigure(1, weight=1)

    def show_gateway(*_args):
        if environment.get() == forever_pairing.SITE_PASSWORD_ENVIRONMENT:
            gateway.grid()
        else:
            gateway.grid_remove()

    def load_selected(*_args):
        client = client_name.get().lower()
        saved = profiles.get(client, {})
        game.set(saved.get("game") or str(detected[client] or ""))
        guild.set(saved.get("guild", DEFAULT_GUILD))
        region.set(saved.get("region", "us"))
        if client == "retail":
            ruleset_field["values"] = ("live",)
            ruleset_field["state"] = "disabled"
            ruleset.set("live")
        else:
            ruleset_field["values"] = watch_forever_roster._RULESETS
            ruleset_field["state"] = "readonly"
            ruleset.set(saved.get("ruleset", "normal"))
        saved_url = saved.get("upload_device", {}).get("url")
        environment.set(
            next(
                (
                    name
                    for name, host in forever_pairing.UPLOAD_HOSTS.items()
                    if saved_url == f"https://{host}{forever_pairing.UPLOAD_PATH}"
                ),
                "Production",
            )
        )
        pairing_code.set("")
        gateway_user.set("")
        gateway_password.set("")
        show_gateway()
        refresh(saved.get("account"))

    environment.trace_add("write", show_gateway)
    client_name.trace_add("write", load_selected)
    load_selected()

    def finish():
        try:
            if not getattr(sys, "frozen", False):
                raise ValueError("Run the bundled Windows setup executable.")
            client = client_name.get().lower()
            saved = profiles.get(client, {})
            folder = game_folder(game.get(), client)
            available = accounts(folder)
            chosen = next(
                (path for path in available if path.name == account.get()), None
            )
            if len(available) > 1 and chosen is None:
                refresh()
                raise ValueError("Choose the WoW account that belongs to your guild.")
            chosen = chosen or (available[0] if len(available) == 1 else None)
            setup = settings_for(
                folder, chosen, guild.get(), region.get(), ruleset.get(), client=client
            )
            if pairing_code.get().strip():
                auth = None
                if environment.get() == forever_pairing.SITE_PASSWORD_ENVIRONMENT:
                    if not gateway_user.get() or not gateway_password.get():
                        raise ValueError(
                            "Enter both sign-in fields for the protected website."
                        )
                    auth = (gateway_user.get(), gateway_password.get())
                setup["upload_device"] = forever_pairing.pair(
                    environment.get(),
                    pairing_code.get(),
                    guild=setup["guild"],
                    region=setup["region"],
                    game=client,
                    auth=auth,
                )
            elif saved.get("upload_device"):
                device = saved["upload_device"]
                host = forever_pairing.UPLOAD_HOSTS[environment.get()]
                if (
                    device["url"] != f"https://{host}{forever_pairing.UPLOAD_PATH}"
                    or device["guild_name"].casefold() != setup["guild"].casefold()
                    or device["region"] != setup["region"]
                ):
                    raise ValueError(
                        "Enter a pairing code for the selected guild and environment."
                    )
                setup["upload_device"] = device
            elif saved.get("upload_profile"):
                setup["upload_profile"] = saved["upload_profile"]
            install(base, setup, Path(sys.executable))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            messagebox.showerror(APP, str(exc), parent=window)
            return
        if setup.get("upload_device") or setup.get("upload_profile"):
            result = f"After a reload or logout, check {receipt_filename(client)} for the website receipt."
        else:
            result = (
                "The companion will update the local JSON when you log out normally."
            )
        messagebox.showinfo(
            APP,
            f"Setup is complete for {client.title()}. Restart WoW once to load the addon. {result}",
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
    buttons.grid(row=10, columnspan=3, sticky="e", pady=(14, 0))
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

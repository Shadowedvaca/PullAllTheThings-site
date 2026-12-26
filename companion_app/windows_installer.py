"""Windows setup and background launcher for the Forever roster companion."""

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

APP = "Forever Roster Export"
ADDON = "ForeverRosterExport"
NOTES_ADDON = "GuildSyncForever"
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
    Register-ScheduledTask -TaskName $name -TaskPath '\' -Action $action -Trigger $trigger -Principal $principal -Settings $settings -Description 'Update the local WoW Forever roster JSON.' -Force | Out-Null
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


def forever_folder(path):
    path = Path(path).resolve()
    if path.name.lower() != "_forever_":
        path = path / "_forever_"
    if not any((path / exe).is_file() for exe in ("Wow.exe", "WowForever.exe")):
        raise ValueError("Choose the World of Warcraft or _forever_ folder.")
    return path


def detected_game():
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
            matches.add(forever_folder(root / "World of Warcraft"))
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


def settings_for(game, account, guild, region, ruleset):
    game = forever_folder(game)
    guild = guild.strip()
    if not guild:
        raise ValueError("Enter the guild name as it appears in WoW.")
    if (
        region not in watch_forever_roster._REGIONS
        or ruleset not in watch_forever_roster._RULESETS
    ):
        raise ValueError("Choose the guild's region and ruleset.")
    account = Path(account).resolve() if account else None
    if account is not None and account not in accounts(game):
        raise ValueError("Choose an account from the selected Forever installation.")
    return {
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


def install(root, settings, executable, *, configure=task_action):
    existing_path = root / "settings.json"
    if existing_path.exists():
        old = json.loads(existing_path.read_text(encoding="utf-8"))
        if old.get("game") != settings["game"]:
            raise ValueError(
                "Remove the previous setup before choosing a different WoW installation."
            )
        if (root / "forever-roster-latest.json").exists() and any(
            old.get(key) != settings[key] for key in ("guild", "region", "ruleset")
        ):
            raise ValueError(
                "Move the existing JSON to a safe location before changing its guild or game scope."
            )

    app = executable.read_bytes()
    app_hash = hashlib.sha256(app).hexdigest()
    installed = root / "bin" / f"ForeverRosterExport-{app_hash[:16]}.exe"
    addons = Path(settings["game"]) / "Interface" / "AddOns"
    addon = addons / ADDON
    folders = [addon]
    files = {}
    hashes = {}
    for name in ADDON_FILES:
        target = addon / name
        content = (addon_payload() / name).read_bytes()
        if name == "Config.lua" and target.exists():
            continue
        files[target] = content
        hashes[name] = hashlib.sha256(content).hexdigest()
    if existing_path.exists():
        previous_config = old.get("addon_hashes", {}).get("Config.lua")
        if previous_config and (addon / "Config.lua").exists():
            hashes.setdefault("Config.lua", previous_config)
    notes_hashes = old.get("notes_addon_hashes", {}) if existing_path.exists() else {}
    profile = settings.get("upload_profile")
    device = settings.get("upload_device")
    if device or profile:
        if device:
            watch_forever_notes.load_device(device)
        else:
            watch_forever_notes.load_connection(
                Path(profile), region=settings["region"]
            )
        notes_addon = addons / NOTES_ADDON
        folders.append(notes_addon)
        notes_hashes = {}
        for name in NOTES_ADDON_FILES:
            content = (addon_payload(NOTES_ADDON) / name).read_bytes()
            files[notes_addon / name] = content
            notes_hashes[name] = hashlib.sha256(content).hexdigest()

    if not installed.exists():
        files[installed] = app
    elif hashlib.sha256(installed.read_bytes()).hexdigest() != app_hash:
        raise OSError("The installed executable differs from the setup package.")
    receipt = dict(
        settings,
        addon_hashes=hashes,
        notes_addon_hashes=notes_hashes,
        executable=installed.name,
    )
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
    game = forever_folder(saved["game"])
    addons = game / "Interface" / "AddOns"
    configure(root)
    for addon, names, hashes in (
        (ADDON, ADDON_FILES, saved["addon_hashes"]),
        (NOTES_ADDON, NOTES_ADDON_FILES, saved.get("notes_addon_hashes", {})),
    ):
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
    if device := saved.get("upload_device"):
        forever_pairing.delete_secret(
            forever_pairing.device_target(device["url"], device["installation_id"])
        )
    config.unlink()


def watch_installed(config):
    settings = json.loads(config.read_text(encoding="utf-8"))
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
                "Website upload needs a valid connection. Run Setup to pair this installation.",
                flush=True,
            )
        else:
            Thread(
                target=watch_forever_notes.watch,
                args=(
                    saved / f"{NOTES_ADDON}.lua",
                    config.parent / "last-upload.json",
                    connection,
                ),
                daemon=True,
            ).start()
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
    saved = json.loads(receipt.read_text(encoding="utf-8")) if receipt.exists() else {}
    window = tk.Tk()
    window.title(APP + " Setup")
    window.resizable(False, False)
    panel = ttk.Frame(window, padding=20)
    panel.grid()
    panel.columnconfigure(1, weight=1)
    game = tk.StringVar(value=saved.get("game") or str(detected_game() or ""))
    account = tk.StringVar()
    guild = tk.StringVar(value=saved.get("guild", DEFAULT_GUILD))
    region = tk.StringVar(value=saved.get("region", "us"))
    ruleset = tk.StringVar(value=saved.get("ruleset", "normal"))
    environment = tk.StringVar(value="Production")
    pairing_code = tk.StringVar()
    gateway_user = tk.StringVar()
    gateway_password = tk.StringVar()
    for name, host in forever_pairing.UPLOAD_HOSTS.items():
        if saved.get("upload_device", {}).get("url", "").startswith(f"https://{host}/"):
            environment.set(name)

    ttk.Label(panel, text=APP, font=("Segoe UI", 16, "bold")).grid(
        row=0, columnspan=3, sticky="w", pady=(0, 14)
    )

    def label(text, row):
        ttk.Label(panel, text=text).grid(
            row=row, column=0, sticky="w", padx=(0, 12), pady=5
        )

    label("WoW Forever folder", 1)
    ttk.Entry(panel, textvariable=game, width=48).grid(row=1, column=1, sticky="ew")
    label("WoW account", 2)
    choices = ttk.Combobox(panel, textvariable=account, state="readonly", width=36)
    choices.grid(row=2, column=1, sticky="ew")

    def refresh(preferred=None):
        try:
            available = accounts(forever_folder(game.get())) if game.get() else []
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
            title="Choose the World of Warcraft or _forever_ folder", parent=window
        )
        if selected:
            game.set(selected)
            refresh()

    ttk.Button(panel, text="Browse…", command=browse).grid(row=1, column=2, padx=(8, 0))
    refresh(saved.get("account"))
    label("Guild name", 3)
    ttk.Entry(panel, textvariable=guild).grid(row=3, column=1, sticky="ew")
    label("Region", 4)
    ttk.Combobox(
        panel,
        textvariable=region,
        values=watch_forever_roster._REGIONS,
        state="readonly",
    ).grid(row=4, column=1, sticky="ew")
    label("Ruleset", 5)
    ttk.Combobox(
        panel,
        textvariable=ruleset,
        values=watch_forever_roster._RULESETS,
        state="readonly",
    ).grid(row=5, column=1, sticky="ew")

    label("Website environment", 6)
    ttk.Combobox(
        panel,
        textvariable=environment,
        values=tuple(forever_pairing.UPLOAD_HOSTS),
        state="readonly",
    ).grid(row=6, column=1, sticky="ew")
    label("Pairing code", 7)
    ttk.Entry(panel, textvariable=pairing_code, show="•").grid(
        row=7, column=1, sticky="ew"
    )
    ttk.Label(panel, text="Add a code to connect to the website.").grid(
        row=8, column=1, sticky="w"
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

    environment.trace_add("write", show_gateway)
    show_gateway()

    def finish():
        try:
            if not getattr(sys, "frozen", False):
                raise ValueError("Run the bundled Windows setup executable.")
            folder = forever_folder(game.get())
            available = accounts(folder)
            chosen = next(
                (path for path in available if path.name == account.get()), None
            )
            if len(available) > 1 and chosen is None:
                refresh()
                raise ValueError("Choose the WoW account that belongs to your guild.")
            chosen = chosen or (available[0] if len(available) == 1 else None)
            setup = settings_for(
                folder, chosen, guild.get(), region.get(), ruleset.get()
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
                    auth=auth,
                )
            elif saved.get("upload_device"):
                setup["upload_device"] = saved["upload_device"]
            elif saved.get("upload_profile"):
                setup["upload_profile"] = saved["upload_profile"]
            install(base, setup, Path(sys.executable))
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            messagebox.showerror(APP, str(exc), parent=window)
            return
        messagebox.showinfo(
            APP,
            (
                "Setup is complete. Restart WoW once to load the addons. "
                "After a reload or logout, check last-upload.json for the website receipt."
                if setup.get("upload_device") or setup.get("upload_profile")
                else "Setup is complete. Restart WoW once to load the addon. The companion will update the JSON when you log out normally."
            ),
            parent=window,
        )
        os.startfile(base)
        window.destroy()

    def uninstall():
        if not messagebox.askyesno(
            APP,
            "Remove the addon and Windows sign-in task? Your roster JSON and WoW saves will be kept.",
            parent=window,
        ):
            return
        try:
            remove(base)
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            messagebox.showerror(APP, str(exc), parent=window)
            return
        messagebox.showinfo(
            APP, "The automatic exporter has been removed.", parent=window
        )
        window.destroy()

    buttons = ttk.Frame(panel)
    buttons.grid(row=10, columnspan=3, sticky="e", pady=(14, 0))
    if receipt.exists():
        ttk.Button(buttons, text="Remove", command=uninstall).grid(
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

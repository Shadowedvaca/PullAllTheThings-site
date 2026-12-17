# Guild Sync Companion App

Watches for World of Warcraft addon exports and uploads guild roster data
to the guild API server automatically.

## Setup

1. Install Python 3.10+
2. Install dependencies: `pip install -r requirements.txt`
3. Copy `.env.example` to `.env` and fill in your values
4. Run: `python guild_sync_watcher.py`

## Finding Your SavedVariables Path

1. Open File Explorer
2. Navigate to your WoW install (usually `C:\Program Files (x86)\World of Warcraft`)
3. Go to: `_retail_\WTF\Account\`
4. Find your account folder (it's a number or your account name)
5. The full path should look like:
   ```
   C:\Program Files (x86)\World of Warcraft\_retail_\WTF\Account\12345678\SavedVariables
   ```

## Running on Startup (Windows)

**Option 1 — Startup folder:**
1. Press `Win+R`, type `shell:startup`, hit Enter
2. Create a shortcut to `guild_sync_watcher.py` in that folder

**Option 2 — Batch file:**
Create a `.bat` file with:
```batch
@echo off
cd /d "C:\path\to\companion_app"
python guild_sync_watcher.py
```
Place the `.bat` file in your startup folder.

## How It Works

1. The GuildSync WoW addon exports guild roster data to SavedVariables
2. SavedVariables are written to disk on `/reload` or logout
3. This companion app detects the file change via `watchdog`
4. It parses the Lua data and uploads it to the guild API
5. The server processes the data and updates the identity system

## Forever public guild notes

Install the repository's **GuildSyncForever** folder in the Forever client's
AddOns folder. Run the companion with a separate Forever profile. Set
`GUILD_SYNC_PROFILE` to `forever` and point `WOW_SAVED_VARIABLES_PATH` at that
client's SavedVariables folder. Use the configured Forever guild key, region,
and ruleset and that guild's notes upload credential. The protected Development
endpoint also accepts HTTP Basic credentials through the optional companion
settings. Store credentials in the local companion configuration.

Use `/guildsyncforever self` for a one-character check or
`/guildsyncforever export` for the readable public notes in the current
roster. Reload or log out after the export to write `GuildSyncForever.lua`.
The manual command requests the roster directly and can read cached data if
no update event arrives. A cache export reports its source separately.

The Forever profile saves an archive copy after receiving a matching
completed website import. It keeps the game's SavedVariables file in place.
The completion log shows updated, unchanged, unmatched, older, and
conflicting notes. An unmatched character needs a verified membership in
the configured guild before a later export can apply its note.

## Troubleshooting

| Symptom | Fix |
|---------|-----|
| "No existing file found" | Export from the addon first (`/guildsync` in WoW) |
| "Cannot connect to API" | Check `GUILD_SYNC_API_URL` in `.env` |
| "Invalid API key" | Check `GUILD_SYNC_API_KEY` in `.env` |
| Data not updating | Do `/reload` or log out after exporting to flush SavedVariables to disk |
| Seeing stale data | Run `/guildsync force` in WoW to bypass the 6-hour cooldown |

## Export a saved Forever diagnostic snapshot as JSON

For the Forever diagnostic addon used in the guild notes trace, run
`/guildsync force`, wait for the successful export message, then run
`/reload` to save the result. The diagnostic saves the current character
only, and it leaves the previous snapshot in place when it cannot read the
current row or note. Check the export message before converting the file.

From the repository root, use Python 3.11 or later. Supply the correct region
and ruleset for the game client that produced the file.

```powershell
python -m companion_app.export_roster_json "C:\path\to\_forever_\WTF\Account\ACCOUNT\SavedVariables\GuildSync.lua" "C:\path\to\forever-roster.json" --region us --ruleset normal
```

Choose a new output filename on a local filesystem that supports hard links,
such as NTFS. The command reads the SavedVariables file and writes UTF-8 JSON
without starting the watcher or connecting to a service. It keeps the input
file intact. Add `--include-member-notes` only when the note is intended for
the people or tools receiving the file. Keep officer notes out of the export.

See the [JSON schema](roster_snapshot.schema.json) and
[synthetic example](roster_snapshot.example.json). Both use schema version 1.

| Field | Meaning |
| --- | --- |
| `game`, `region`, `ruleset`, `guild.name` | Scope of the observation. The operator supplies the region and ruleset. The saved file supplies the guild name without a guild ID. |
| `snapshot.observed_at` | UTC capture time recorded by the addon, which can be older than the file's modification time. |
| `snapshot.roster_source` | `roster_event` from a roster update or `client_cache` from a cache read. |
| `snapshot.partial` | Always `true` for this single-character diagnostic. |
| `characters[].identity` | The observed display name. It carries no verified game or Blizzard ID. Keep the enclosing scope with the display name and avoid merging records on name alone. |
| `characters[].member_note` | `withheld` by default. With explicit inclusion it is `observed` with a value, `empty` for a saved blank string, or `unavailable` when the snapshot has no readable value. |

This command accepts the `forever-note-trace` diagnostic format. The Retail
watcher and the dedicated Forever notes upload format have separate contracts.

## Automatically export the Forever guild roster

Install the `wow_addon/ForeverRosterExport` folder in the Forever client's
`Interface\AddOns` folder. Set up the desktop companion once with the exact
guild name, game scope, SavedVariables path, and desired JSON destination.
Run this command from the repository root with Python 3.11 or later.

```powershell
python -m companion_app.watch_forever_roster "C:\path\to\_forever_\WTF\Account\ACCOUNT\SavedVariables\ForeverRosterExport.lua" "C:\path\to\forever-roster.json" --guild "Example Guild" --region us --ruleset normal
```

For automatic Windows startup, save that command in a `.cmd` file with
`cd /d C:\path\to\PullAllTheThings-site` on the preceding line and place a
shortcut to it in `shell:startup`. Use a local destination folder that
already exists and supports hard links, such as NTFS. The watcher keeps one
latest JSON file per configured guild and scope. Start with a fresh filename.

The addon requests the roster after login and every five minutes, and captures
it when the client signals an update. The companion checks for saved changes
every two seconds. WoW writes SavedVariables during normal logout, exit, or UI
reload. The JSON refreshes when that write arrives.

Automatic snapshots use schema version 2 in the same
[JSON schema](roster_snapshot.schema.json) and include
`snapshot.reported_members`. A snapshot is partial when the number of unique,
readable rows is below the count reported by the client. Duplicate display
names are omitted as ambiguous. The output is scoped by the configured game,
region, ruleset, and exact guild name.

To include readable guild member notes, enable `includeMemberNotes` in the
addon's `Config.lua` and add `--include-member-notes` to the watcher.
Officer notes are excluded.

## Windows installer

Run **ForeverRosterExportSetup.exe** and select **Install**. Setup includes the
Python runtime, copies the Forever addon, and starts the companion in the
background at setup and at future Windows sign-ins. The installer pre-fills the
PATT guild, US region, and Normal ruleset. Use **Browse** if WoW isn't detected.
Windows installations with more than one WoW account need an account selection.

Restart WoW once after installation. The JSON appears under
`%LOCALAPPDATA%\PATT\ForeverRosterExport\forever-roster-latest.json` after a normal
logout or game exit. Run Setup again to change the account or remove the Windows
task and addon. Existing roster JSON and WoW saves are kept.

Setup reuses an existing addon folder and preserves its configuration. If a file
or broken link occupies the folder name, Setup saves that entry in a
`ForeverRosterExport-backup-*` folder beside the addon before installing it.

### Send public guild notes to the website

Choose your existing guild-scoped connection file in **Website upload profile**
during Setup. It uses the Forever fields in `.env.example`. Keep the connection
file in your own Windows account. Setup stores its path and leaves the
credential in that file.

With a profile selected, Setup also installs the Forever public notes addon.
Restart WoW after setup. The addon requests the guild roster automatically on
login and periodically during play. After a normal logout or reload, the
companion submits readable public notes to the configured website. The target
must accept the scoped Forever notes API and have verified memberships for
the exported characters. The client uses the website's configured ruleset
from the connection file.

Open `last-upload.json` in the companion's output folder to see the website's
completion time and counts for updated, unchanged, and unmatched notes. The
receipt appears after the site's database transaction commits. Keep the local
JSON export for roster checks.

### Build and smoke-test on Windows

```powershell
python -m pip install PyInstaller==6.22.3 -r companion_app/requirements.txt
.\scripts\build-forever-roster-installer.ps1
.\scripts\smoke-forever-roster-installer.ps1
```

The executable is written to `artifacts/forever-roster-installer`. The smoke
check launches it against a synthetic SavedVariables file.

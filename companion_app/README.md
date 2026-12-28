# Guild Sync Companion App

The [Windows installer](#windows-installer) runs one companion for Retail and
Forever. The legacy Retail officer watcher below still supports its existing
rank and officer-note workflow.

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

## Public guild notes

Use the [Windows installer](#windows-installer) to pair a guild member with the
website. Each pairing is tied to a configured Retail or Forever guild. The
companion uses the existing `/api/guild-sync/forever-upload` path in every
environment. Production uses the dedicated `uploads.pullallthethings.com`
hostname. Development pairing uses the upload route on the Development site.

For a controlled diagnostic on protected Development or Test, the Python watcher
also supports the legacy Forever profile. Set `GUILD_SYNC_PROFILE=forever`,
point `WOW_SAVED_VARIABLES_PATH` at the Forever account's SavedVariables folder,
and supply the scoped diagnostic credentials in `.env`. The legacy POST
`/api/guild-sync/addon-upload/v2` and its scoped status GET are disabled in
Production.

For diagnosis, `/guildsyncforever self` captures one character, and
`/guildsyncforever export` captures readable public notes across the roster.
The addon requests the roster directly. Its export distinguishes a fresh
roster event from the client cache. Reload or log out to flush the
`GuildSyncForever.lua` SavedVariables file.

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

Run **ForeverRosterExportSetup.exe**. In GuildSync Setup, choose **Retail** or
**Forever**, select the WoW folder and account, and choose the environment that
issued the code. On a PC with both games, run the same Setup again for the
second game and enter its code. Each WoW client has its own saved configuration,
and one Windows sign-in task watches both. Setup can discover the installed
WoW folder, or you can choose it with **Browse**. When several WoW accounts are
present, choose the one used for that guild.

Setup installs **GuildSync Retail** or **GuildSync Forever** in the selected
client. Retail Setup uses its own addon folder, so the established Retail
**GuildSync** addon continues to handle its existing workflow. Forever Setup
also installs its local roster exporter and reuses existing settings. It writes
`forever-roster-latest.json` in `%LOCALAPPDATA%\PATT\ForeverRosterExport`. If a
file or broken link occupies a managed addon folder, Setup backs up that entry
before installing.

### Send public guild notes to the website

1. In **Admin → Player Manager**, the Guild Leader expands **Upload Key** for
   the player, selects the correct game and guild, and chooses **Generate Key**.
   Share that guild's code privately.
2. In Setup, choose the matching WoW version and environment, paste the code,
   and click **Install** within 24 hours of issuance. **Development** and
   **Production** use only the pairing code. **Test** also requires its site
   username and password.
3. Restart that WoW client. The addon requests the roster automatically on
   login and saves observations on logout, game exit or UI reload. The
   background companion sends readable public guild notes. Retail verifies the
   guild's home realm and region in addition to its name. Captures use the
   exact roster character GUID. Officer notes and ranks are outside this upload.

The uploader validates HTTPS using the operating system's trusted certificate
authorities and hostname checks. Windows certificate and security updates
should be current before setup.

Setup stores the installation credential in Windows Credential Manager under
the Windows account that runs the companion. The same installer can be shared
with other guild members. Each player can have one current key per guild. For a replacement
installation, revoke the current key from the owner's **Upload Key** panel in
Player Manager, then generate a new code. Existing
active unassigned installations can be assigned to a player there.

Open `last-upload.json` for Forever or `retail-last-upload.json` for Retail in
the companion's output folder to see the website completion time and counts for updated, unchanged, stale, and conflicting observations. Captured notes and upload activity are visible in **GuildSync Activity** below the three Player Manager columns. Verified character-to-site membership links are tracked independently. The
receipt appears after the site's database transaction commits. If the website
is unreachable or rate-limits a request, the watcher retries with increasing
delays. The local JSON refresh continues. For persistent HTTP 401 responses,
check the chosen environment and ask the Guild Leader to verify the
installation's status before pairing again.

### Build and smoke-test on Windows

```powershell
python -m pip install PyInstaller==6.22.3 -r companion_app/requirements.txt
.\scripts\build-forever-roster-installer.ps1
.\scripts\smoke-forever-roster-installer.ps1
```

The executable is written to `artifacts/forever-roster-installer`. The smoke
check launches it against a synthetic SavedVariables file.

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

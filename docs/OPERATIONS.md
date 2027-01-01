# PATT Platform — Operations Guide

> This guide is for Mike (Trog). Everything you need to run the platform
> day-to-day, without touching code.

---

## Quick Reference

| What | URL / Command |
|------|--------------|
| Guild website | https://pullallthethings.com |
| Admin panel | https://pullallthethings.com/admin/campaigns |
| Health check | https://pullallthethings.com/api/health |
| Server SSH | `ssh hetzner` |
| App directory | `/opt/guild-portal/` |
| App logs | `docker logs guild-portal-app-prod-1 -f` |
| Restart app | `docker compose -f /opt/guild-portal/docker-compose.guild.yml restart app-prod` |
| Run migration | `docker exec guild-portal-app-prod-1 alembic upgrade head` |

---

## Admin Panel Pages

| Page | URL | Purpose |
|------|-----|---------|
| Campaigns | `/admin/campaigns` | Create/manage voting campaigns |
| Player Manager | `/admin/players` | Link Discord ↔ players ↔ characters; set hiatus |
| Users | `/admin/users` | Website account management |
| Availability | `/admin/availability` | 7-day raid availability grid + event day config |
| Raid Tools | `/admin/raid-tools` | Raid-Helper event builder, roster preview |
| Attendance | `/admin/attendance` | Voice attendance tracking, season grid, settings |
| Data Quality | `/admin/data-quality` | Coverage stats, unmatched players/chars, drift issues |
| Crafting Sync | `/admin/crafting-sync` | Force recipe sync, configure season |
| AH Pricing | `/admin/ah-pricing` | Auction House price tracking |
| Warcraft Logs | `/admin/warcraft-logs` | WCL parse sync, raid reports |
| Progression | `/admin/progression` | Tracked achievements, M+ season config |
| Guild Quotes | `/admin/quotes` | Per-person quote collections, Discord commands |
| Bot Settings | `/admin/bot-settings` | DM feature toggles |
| Site Config | `/admin/site-config` | Guild name, branding, feature flags (GL only) |
| Gear Plan | `/admin/gear-plan` | BIS sync dashboard — loot tables, enrichment, BIS scraping (GL only) |
| Blizzard API | `/admin/blizzard-api` | Blizzard API explorer proxy (GL only) |
| Reference Tables | `/admin/reference-tables` | Ranks, guide sites, WoW rank mapping, season ilvl maps |

---

## Gear Plan Admin

The gear plan feature tracks BIS item recommendations for each guild member. It requires running several sync steps to populate its item and source data. These steps live on **Admin → Gear Plan** (Guild Leader only).

### Correct sync order

Always run these steps in order. Each step depends on the previous.

```
1. Sync Loot Tables
   Fetches raid and dungeon encounters + loot lists from Blizzard API.
   Populates wow_items and item_sources for all current-season instances.
   Also discovers crafted items via recipe links.

2. Enrich Items
   Fetches Wowhead tooltips for each item.
   Fills in armor_type, weapon_type, class restrictions.
   Also fetches Blizzard API metadata for Midnight tier pieces (armor_type for
   items that lack a Wowhead tooltip).
   Run this after every Sync Loot Tables.

3. Enrich & Classify automatically processes Tier Tokens
   Classifies tier pieces and catalyst items, then publishes active-season
   token attributes while preserving inline manual overrides.

4. Sync BIS Lists
   Scrapes Archon, Wowhead, and Icy Veins for per-spec BIS recommendations.
   Only run after the item catalog (steps 1–3) is current.
```

### When to re-run

| Trigger | Steps to re-run |
|---------|----------------|
| New patch adds items | 1 → 2 → 3 → 4 |
| Wowhead indexed a new item | 2 only |
| BIS lists changed (tier list update) | 4 only |
| Tier sourcing looks wrong | 3 only |
| Legacy M+ dungeons missing | Run "Sync Legacy Dungeons" once, then 2 → 3 |

### Re-sync errors

If the initial BIS sync hit rate limits (Archon/u.gg), use the **Re-sync Errors** button on Admin → Gear Plan to retry only failed targets. Do not re-run a full Sync BIS Lists unless you need all specs refreshed.

### Catalyst items

Back, Wrist, Waist, and Feet tier slots can be obtained via the Revival Catalyst from other slots' drops. These items have `item_sources.instance_type = 'catalyst'` and show in the "Tier / Catalyst" section of slot drawers — not in the Raid section. If they appear in the wrong section, re-run Process Tier Tokens (step 3).

---

## Member Onboarding & Character Verification

When a new member joins the Discord server, the bot automatically starts an onboarding conversation
(if `enable_onboarding` is enabled in Admin → Site Config).

### Flow overview

1. Member joins Discord → bot sends DM asking for their main character name
2. Member replies with character name → bot asks for confirmation
3. Bot sends a Battle.net OAuth link for account verification
4. Member clicks the link, authorizes on Blizzard's site → their characters are auto-linked
5. Bot sends a completion DM confirming their account is set up

### Officer commands (Discord slash commands)

| Command | Purpose |
|---------|---------|
| `/onboard-start {member}` | Manually start onboarding for a member |
| `/onboard-simulate-oauth {member}` | Mark as OAuth complete (for testing without second BNet account) |
| `/resend-oauth {member}` | Resend the Battle.net verification link |

### Data Quality page — OAuth Coverage

`/admin/data-quality` now shows a **Battle.net Verification Coverage** panel at the top:

- Summary bar showing verified vs total active members
- Table of unverified members (present in Discord but not linked to Battle.net)
- **Send Reminder** button — sends a DM to the member with their verification link

The bot must be running for Send Reminder to work. If the bot is offline the endpoint returns 503.

### Manual character add (Settings page)

Members can add a character by name via Settings → Characters → "Add by name" form.
This looks up the character in the local DB first, then falls back to the Blizzard API.
Manually added characters use `link_source='manual_claim'` and `confidence='medium'`.
They are visible to officers in Player Manager with the standard character display.

---

## Creating a Campaign

### Via the Admin Panel (recommended)

1. Log in at https://pullallthethings.com/login
2. Go to **Admin → Campaigns → New Campaign**
3. Fill in the form:
   - **Title** — the campaign name
   - **Description** — shown on the vote page
   - **Type** — Ranked Choice (voters pick top 3)
   - **Picks per voter** — usually 3
   - **Min rank to vote** — Veteran (3) for most campaigns
   - **Min rank to view** — leave blank for public results
   - **Start date/time** — when voting opens (or click Activate manually)
   - **Duration** — use the preset buttons (1 day, 3 days, 1 week, etc.)
   - **Early close** — checked by default (closes when 100% have voted)
   - **Contest agent** — enabled by default with "hype" chattiness
4. Click **Save as Draft**
5. Go to the Entries section and add each entry (name + image URL)
6. When ready, click **Activate** — voting opens immediately

### Getting Google Drive Image URLs

Images must be shared publicly ("Anyone with the link can view").

1. Upload the image to Google Drive
2. Right-click → **Share** → **Anyone with the link** → Copy link
3. Extract the file ID (the part between `/d/` and `/view`)
4. Build the direct image URL:
   `https://drive.google.com/uc?id=FILE_ID&export=view`
5. Paste that URL into the Image URL field

---

## Inviting a New Member

1. Go to **Admin → Player Manager**
2. Find the player card (they should already be visible from Discord sync)
3. If not present, use the **+ Add Player** button
4. Click the **✉** (envelope) button on their card to send a Discord DM invite
5. They'll receive their personal registration link

Invite codes expire in 7 days. If it expires, click ✉ again.

---

## Pairing and verifying GuildSync uploads

The Guild Leader opens **Admin → Player Manager**, finds the intended player
(any guild rank), and expands **Upload Key** on that player's card. Select the
configured guilds and choose **Generate Key**. Share the single code
privately. The code is valid for 24 hours from issuance and pairs one
installation for the selected guilds. After the first successful pairing,
that same installation can retry a lost response for up to 15 minutes within
the original deadline. The credential remains valid until revoked. A player
can have one current shared key. Both games use the same WoW account folder
name and website environment, with separate paths to the game clients.
Use **Revoke Key** on the player card before issuing or assigning a replacement.
An expired code can be replaced directly. A reinstall under the same Windows
account can reuse the stored credential. Existing paired
devices remain usable after upgrade; select **Assign existing key** on the
intended player's card to associate one with that player. The association
identifies the uploader and the key continues to authorize the entire configured
guild. Deleting a player revokes their active keys.

Before a guild's first upload, configure its game, region, and ruleset in the database.
Setup fetches those details and the associated guild names and realms after
validating the pairing code.
Retail guilds also require the actual home realm slug and use the live ruleset. Each paired installation uploads the
guild's readable public notes. The importer persists every submitted note
by guild and exact game character ID. Verified memberships remain the
basis of the website identity projection. The **GuildSync Activity** section below the Discord, Players, and Characters
columns summarizes active and pending keys, the latest receipt by guild, and
unassigned installations. Filter the latest 100 events by player and guild to
review issuance, assignment, pairing, revocation, receipts and authenticated
upload failures. Expand the captured-notes list for each guild to inspect all
records, including characters without a linked membership.
The standalone JSON roster is available independently.

For the first end-to-end validation, use an approved fixture on Development
and an officer's Windows PC that can reach the intended HTTPS endpoint.
In the [Windows installer](../companion_app/README.md#windows-installer),
select Development, paste the shared code, and click **Install**. Setup loads
the configured guilds automatically. Then log in with the guild window closed, wait for the automatic roster capture,
and log out normally. Confirm the import receipt in `last-upload.json` for
Forever or `retail-last-upload.json` for Retail, and
compare the received count with the guild observations and the known
membership's projected note. A receipt reports separately how many of the
captured characters have yet to be linked. Verify a second device
continues to work after revoking the first. Confirm the revoked shared key
loses access to every assigned guild and verify the existing Retail rank and
officer-note data.

The public route is `POST /api/guild-sync/forever-upload` on
`uploads.pullallthethings.com`. Pairing and uploading use that one endpoint.
A successful upload returns a completed receipt with the time, source, and
counts. Previous membership-only receipts are retained, and resubmitting
their payloads fills the previously missing observations. The gateway returns HTTP 413 for an oversized body and HTTP 429 for
rate limits. A sustained 401 calls for checking revocation, pairing, and the
configured environment. The protected legacy diagnostic routes use their
separate scoped profile only in Development or Test.

Check logs using the installation ID, receipt ID, timestamps, and outcome
counts. Keep note text and credentials out of logs and issue evidence. See
[deployment and rollback](DEPLOY.md#forever-upload-ingress) for the gateway
and disable switch.

## Managing the Roster

**Rank changes:** Fresh verified Retail roster imports can refresh routine
website ranks. Officer-level changes and explicit overrides require officer
review. Scheduled Discord guild-role reconciliation remains paused under #51.
Blizzard and Discord imports continue to report mismatches. Verify the
underlying roster evidence before correcting a role. Restore scheduled Discord
writes only after the remaining #51 approval and validation gates.

### Diagnosing rank provenance

Start with the in-game guild roster and the timestamp of the observation.
Then compare the stored character rank, the effective website rank, and the
observed Discord roles. See [the rank provenance reference](RANK-PROVENANCE.md)
for the current writers, evidence to collect, and approved rules for #51.

### Reviewing rank discrepancies

Open **Data Quality → Role Mismatch → Review flagged ranks**. The section
lists discrepancies at every guild rank, missing evidence, and held decisions.
**All recorded
ranks** also shows matches. A person's card lists the accepted WoW guild and
winning character, observation time and raw rank, expected rank, effective
website rank, and tracked Discord roles. Each differing current linked
character gets a row that recommends a promotion, demotion, or evidence review.

```mermaid
flowchart TD
    A["Read the configured guild roster and verified links"] --> B{"Is the observation current and mapped?"}
    B -- No --> C["Hold access changes and review the source"]
    B -- Yes --> D["Compare every linked character and both access systems"]
    D --> E{"Do the recorded ranks agree?"}
    E -- Yes --> F["Record no action or verify a prior correction"]
    E -- No --> G["Apply the approved routine website rule or review the case"]
    C --> H["Record the reviewer, observed state, and outcome"]
    F --> H
    G --> H
    H --> I["Recheck after a fresh roster or Discord member import"]
```

- **Routine website changes** use the verified roster rules in [Rank
  provenance](RANK-PROVENANCE.md). Explicit rank edits use the existing
  authorized Roster controls. An override has no automatic expiry. To resume
  routine updates, an authorized officer can clear the override using the
  member update API's `guild_rank_source` field and verify the next accepted
  roster.
- **WoW and Discord differences** remain visible during the scheduled pause.
  Officers correct character ranks in WoW, resolve ownership in Player
  Manager, or check mappings in Reference Tables. Use the Role Mismatch card to
  record decisions and verify evidence. Officers exercise
  separately authorized role changes in Discord and preserve unrelated roles.
- **After a Discord permission or partial-write failure**, record the failure
  under Role Mismatch and check the bot's permissions, role hierarchy, and the
  member's current tracked roles in Discord. Wait for a fresh Discord member
  import before rechecking. The audit keeps the failure pending across
  successive rechecks until newer evidence confirms the outcome. **Audit Log
  → Rank Reviews** records the reviewer, action, previous and current observed
  roles, and verification result.
- **Scheduled Discord policy for #166** includes Initiate, Member, Veteran,
  and Officer in the managed correction set. A current, complete, unambiguous
  WoW observation of a player promoted to Officer can authorize the matching
  Discord role. The automated path exchanges one existing tracked role for
  another in that set and preserves unrelated roles. Missing or multiple
  tracked roles, Guild Leader changes, overrides, and unresolved evidence
  require human review. Privileged website changes retain their separate
  review requirement. Both sync jobs log report-only counts. Onboarding
  continues to send website invitations, and officers review initial Discord
  rank assignments. A correction verifies the roles after each attempted
  exchange and records failures and partial results for review. Scheduled restoration still
  requires the reviewed policy, non-production evidence, and the #51 promotion
  gates.

**Putting someone on raid hiatus:** In **Admin → Player Manager**, find their card
and check the **Hiatus** checkbox. This hides them from the public roster and the
availability grid without deactivating their account.

**Removing a member:** Set `is_active = false` via the DB or deactivate their
website account in **Admin → Users**.

---

## Raid Tools & Auto-Booking

### Raid-Helper Configuration
Go to **Admin → Raid Tools** → **Raid-Helper Configuration** and ensure these are set:
- API Key (from `/apikey show` in Discord)
- Server ID
- Raid Leader Discord ID
- Raid Channel
- Raid Voice Channel

### Manual Event Creation
Use the **Event Builder** section in Admin → Raid Tools to preview roster availability
and create a Raid-Helper event with one click.

### Auto-Booking
The platform automatically creates next week's raid event 10–20 minutes after the
current raid's start time on each raid day. It posts an announcement in the configured
raid channel. No action needed from you — just ensure Raid-Helper config is set.

---

## Checking on Things

### Is the bot online?
- Look for Guild Bot in your Discord server member list — it should appear online
- If offline: `docker compose -f /opt/guild-portal/docker-compose.guild.yml restart app-prod`

### Is the platform healthy?
```bash
curl https://pullallthethings.com/api/health
```
Should return: `{"status": "ok"}`

### View live logs
```bash
ssh hetzner
docker logs guild-portal-app-prod-1 -f
```
Press `Ctrl+C` to stop.

### Check app status
```bash
ssh hetzner
docker ps | grep guild-portal-app-prod
```

---

## Deploying Updates

`reference/development-and-release.md` owns promotion authorization and release
procedure. This table is an operational trigger inventory only:

| Environment | How it deploys |
|-------------|---------------|
| **dev** | Manual — `gh workflow run deploy-dev.yml -f branch=your-branch` |
| **test** | Exact approved `main` integration commit |
| **prod** | Exact approved `prod-v*` attempt tag matching `VERSION`, enabled readiness, and an exact-SHA successful test deployment |

Watch runs at: https://github.com/Shadowedvaca/PullAllTheThings-site/actions

Production readiness is enabled after the reviewed #54/#55 foundation. This is
not deployment authority: exact-SHA Test evidence and Mike's separate Promotion
to production approval remain mandatory, and a tag plus `main` ancestry alone
cannot bypass them. A successfully deployed or released tag is permanently
immutable. See `reference/development-and-release.md` before any exceptional
retirement of a failed unpublished attempt tag; deletion and recreation are
manual and separately gated.

To manually restart dev (SSH only — never SSH-deploy prod):
```bash
ssh my-web-apps-dev
docker compose -f /opt/guild-portal/docker-compose.dev.yml restart app
```

---

## Backups

See `docs/BACKUPS.md` for full backup and restore procedures.

**Quick version:** every repository deployment now fails closed unless it creates,
inspects, checksums, and atomically records an environment-specific
custom-format pre-deployment backup and rollback manifest before the new
migration-running container starts. The repository does not automatically
delete these archives. A live restore is destructive and always requires Mike's
exact authorization and the compatibility/evidence plan in `docs/BACKUPS.md`.

---

## What the Contest Agent Does

When a campaign has **Agent Enabled** checked, Guild Bot automatically posts
updates to the campaign's Discord channel as milestones are reached:

| Chattiness | What it posts |
|-----------|--------------|
| **Quiet** | Launch announcement + final results only |
| **Normal** | + first vote, 50% participation, 24h warning, 1h warning, all voted |
| **Hype** | + every lead change, 25%/75% milestones |

The agent checks every 5 minutes. It never posts the same event twice.

---

## Common Issues

### "Guild Bot is offline"
```bash
docker compose -f /opt/guild-portal/docker-compose.guild.yml restart app-prod
```
If it keeps going offline: `docker logs guild-portal-app-prod-1 -n 50`

### "The website isn't loading"
1. Check if the container is running: `docker ps | grep guild-portal-app-prod`
2. Check Nginx: `systemctl status nginx`
3. Check health from the server: `curl http://localhost:8100/api/health`

### "Someone can't log in"
- Verify their Discord username matches (case-insensitive — stored as email)
- They may not have registered yet — send a new invite from Player Manager
- If their invite code expired, click ✉ again on their player card

### "A campaign isn't showing up"
- Check if it's in draft status — only live campaigns show on the homepage
- Check the min_rank_to_view setting

### Chrome shows "GitHub 404" after a deploy
Chrome is serving a stale connection from when the repo used GitHub Pages.
Fix: Go to `chrome://net-internals/#sockets` → click **Flush socket pools**, then reload.

---

## Environment Variables

These live in `/opt/guild-portal/.env` on the server. Never commit this file.

```bash
DATABASE_URL=postgresql+asyncpg://patt_user:PASSWORD@localhost:5432/patt_db
JWT_SECRET_KEY=your-secret-key
JWT_MEMBER_EXPIRE_MINUTES=10080
JWT_PRIVILEGED_EXPIRE_MINUTES=720
JWT_PRIVILEGED_RANK_LEVEL=4
DISCORD_BOT_TOKEN=your-bot-token
DISCORD_GUILD_ID=your-server-id
BLIZZARD_CLIENT_ID=your-blizzard-client-id
BLIZZARD_CLIENT_SECRET=your-blizzard-client-secret
GUILD_REALM_SLUG=senjin
GUILD_NAME_SLUG=pull-all-the-things
GUILD_SYNC_API_KEY=your-companion-app-api-key
BNET_TOKEN_ENCRYPTION_KEY=your-fernet-key
APP_ENV=production
APP_PORT=8100
```

> **Note:** Channel IDs (audit channel, crafters corner, raid channel) are configured
> via the Admin UI and stored in `common.discord_config` — not in `.env`.

## Authentication sessions and JWT key incidents

Member sessions have a 7-day absolute lifetime. Rank level 4 and above sessions
have a 12-hour absolute lifetime. Sessions do not renew automatically and are
stored in `common.auth_sessions`, so logout and officer "Sign Out All" actions
can revoke them independently. Password changes/resets, deactivation, deletion,
and rank changes revoke all affected sessions and require login again.

Do not rotate `JWT_SECRET_KEY` as routine session cleanup. Rotation immediately
invalidates every session and also makes Discord, Raid-Helper, Blizzard, and WCL
credentials encrypted with the JWT-key-derived context unreadable. Treat it as a
separately authorized incident operation: coordinate user re-login, capture the
required credential values through approved secret-handling channels, rotate the
key, restore/re-enter affected credentials, redeploy, and verify authentication
and each provider integration. Never place secret values in issues, logs, or the
release record.

---

## BNET_TOKEN_ENCRYPTION_KEY

**What it is:** A Fernet symmetric encryption key used exclusively to encrypt
Battle.net OAuth tokens stored in `guild_identity.battlenet_accounts`. This is
a **separate key** from `JWT_SECRET_KEY` so that rotating one does not affect
the other.

**How to generate:**
```bash
python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"
```

**What happens when you rotate it:** All stored Battle.net tokens become unreadable
(Fernet will raise `InvalidToken` on decrypt). Members will see their Battle.net
account as still linked but any attempt to use the tokens will fail silently until
they re-link. Currently this only affects the stored tokens — the link row itself
is kept. Members can simply click "Unlink" and then "Connect Battle.net" again to
re-establish the link with fresh tokens.

**How to rotate safely:**
1. Generate a new key: `python -c "from cryptography.fernet import Fernet; print(Fernet.generate_key().decode())"`
2. Update `BNET_TOKEN_ENCRYPTION_KEY` in `.env` on the server
3. Redeploy (tokens from before the rotation will fail; members must re-link once)

---

## Contact

If something is deeply broken:
- GitHub: https://github.com/Shadowedvaca/PullAllTheThings-site
- Logs: `docker logs guild-portal-app-prod-1 -n 200`
- DB: `ssh hetzner && docker exec guild-portal-db-prod-1 psql -U guild_user guild_db_prod`

## Blizzard guild rosters and Battle.net ownership

Use Player Manager → GuildSync Activity to refresh a configured Retail or
Forever guild's API roster and open its character ranks. The Guild Leader's
session is required. The protected roster endpoint is
`/admin/players/guildsync/rosters/{scope_key}`. GET reads the accepted roster.
POST fetches and validates a fresh provider snapshot for that scope. The
existing upload URLs and credentials still serve the public-note path during
the transition.

The import uses Blizzard's client credentials. It verifies the configured
guild against both the guild summary and the roster. Retail uses the guild's
home realm and the member's own realm. Forever's actual ruleset comes from
the guild summary. Rank and roster freshness come from a complete snapshot.
A failed or held import keeps the last accepted data and records its reason.
Production schedules this read-only provider sync and database refresh every
six hours. Development and Test use manual triggers.

The existing Battle.net account-link and character-refresh actions reconcile
ownership by scoped character ID. A complete profile that omits a previously
verified character clears the affected link. Provider failures keep the previous
evidence. Disputed claims are visible for review and excluded from verified
counts. Blizzard's roster may include characters the user profile omits, and
those rows stay visible with unresolved ownership. This feed does not issue
website or Discord rank updates.

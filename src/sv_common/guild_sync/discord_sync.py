"""
Discord server member and role synchronization.

Writes to guild_identity.discord_users (renamed from discord_members).
"""

import logging
from datetime import datetime, timezone
from typing import Optional

import asyncpg
import discord

logger = logging.getLogger(__name__)

GUILD_ROLE_PRIORITY = ["GM", "Officer", "Veteran", "Member", "Initiate"]

DISCORD_TO_INGAME_RANK = {
    "GM": "Guild Leader",
    "Officer": "Officer",
    "Veteran": "Veteran",
    "Member": "Member",
    "Initiate": "Initiate",
}


def get_highest_guild_role(member: discord.Member) -> Optional[str]:
    member_role_names = [r.name for r in member.roles]
    for role_name in GUILD_ROLE_PRIORITY:
        for mr in member_role_names:
            if mr.lower() == role_name.lower():
                return role_name
    return None


def get_all_guild_roles(member: discord.Member) -> list[str]:
    result = []
    member_role_names = [r.name.lower() for r in member.roles]
    for role_name in GUILD_ROLE_PRIORITY:
        if role_name.lower() in member_role_names:
            result.append(role_name)
    return result


async def sync_discord_members(
    pool: asyncpg.Pool,
    guild: discord.Guild,
) -> dict:
    """Full sync of all Discord server members into guild_identity.discord_users."""
    now = datetime.now(timezone.utc)
    stats = {"found": 0, "updated": 0, "new": 0, "departed": 0}

    current_ids = set()

    async with pool.acquire() as conn:
        async with conn.transaction():

            async for member in guild.fetch_members(limit=None):
                if member.bot:
                    continue

                stats["found"] += 1
                discord_id = str(member.id)
                current_ids.add(discord_id)

                highest_role = get_highest_guild_role(member)
                all_roles = get_all_guild_roles(member)
                display = member.nick or member.display_name

                existing = await conn.fetchrow(
                    """SELECT id, highest_guild_role, is_present
                       FROM guild_identity.discord_users
                       WHERE discord_id = $1""",
                    discord_id,
                )

                if existing:
                    await conn.execute(
                        """UPDATE guild_identity.discord_users SET
                            username = $2,
                            display_name = $3,
                            highest_guild_role = $4,
                            all_guild_roles = $5,
                            last_sync = $6,
                            is_present = TRUE,
                            removed_at = NULL,
                            no_guild_role_since = CASE
                                WHEN $4::varchar IS NOT NULL THEN NULL
                                WHEN $4::varchar IS NULL AND highest_guild_role IS NOT NULL THEN $6
                                ELSE no_guild_role_since
                            END
                           WHERE discord_id = $1""",
                        discord_id,
                        member.name,
                        display,
                        highest_role,
                        all_roles,
                        now,
                    )
                    stats["updated"] += 1
                else:
                    await conn.execute(
                        """INSERT INTO guild_identity.discord_users
                           (discord_id, username, display_name, highest_guild_role,
                            all_guild_roles, joined_server_at, last_sync, is_present,
                            no_guild_role_since)
                           VALUES ($1, $2, $3, $4, $5, $6, $7, TRUE,
                                   CASE WHEN $4::varchar IS NULL THEN $7 ELSE NULL END)""",
                        discord_id,
                        member.name,
                        display,
                        highest_role,
                        all_roles,
                        member.joined_at,
                        now,
                    )
                    stats["new"] += 1

            # Mark members who left
            all_present = await conn.fetch(
                """SELECT id, discord_id FROM guild_identity.discord_users
                   WHERE is_present = TRUE"""
            )

            for row in all_present:
                if row["discord_id"] not in current_ids:
                    await conn.execute(
                        """UPDATE guild_identity.discord_users SET
                            is_present = FALSE, removed_at = $2
                           WHERE id = $1""",
                        row["id"], now,
                    )
                    stats["departed"] += 1

    logger.info(
        "Discord sync: %d found, %d updated, %d new, %d departed",
        stats["found"], stats["updated"], stats["new"], stats["departed"],
    )
    return stats


async def on_member_join(pool: asyncpg.Pool, member: discord.Member):
    """Handle a new member joining the Discord server."""
    if member.bot:
        return

    async with pool.acquire() as conn:
        await conn.execute(
            """INSERT INTO guild_identity.discord_users
               (discord_id, username, display_name, joined_server_at, last_sync, is_present)
               VALUES ($1, $2, $3, $4, NOW(), TRUE)
               ON CONFLICT (discord_id) DO UPDATE SET
                 is_present = TRUE, removed_at = NULL, last_sync = NOW()""",
            str(member.id), member.name, member.nick or member.display_name,
            member.joined_at,
        )
    logger.info("Discord member joined: %s (%s)", member.name, member.id)


async def on_member_remove(pool: asyncpg.Pool, member: discord.Member):
    """Handle a member leaving the Discord server."""
    if member.bot:
        return

    async with pool.acquire() as conn:
        await conn.execute(
            """UPDATE guild_identity.discord_users SET
                is_present = FALSE, removed_at = NOW()
               WHERE discord_id = $1""",
            str(member.id),
        )
    logger.info("Discord member left: %s (%s)", member.name, member.id)


async def on_member_update(pool: asyncpg.Pool, before: discord.Member, after: discord.Member):
    """Handle role changes or nickname changes."""
    if after.bot:
        return

    old_roles = get_all_guild_roles(before)
    new_roles = get_all_guild_roles(after)

    if old_roles != new_roles or before.nick != after.nick:
        highest = get_highest_guild_role(after)
        display = after.nick or after.display_name

        async with pool.acquire() as conn:
            await conn.execute(
                """UPDATE guild_identity.discord_users SET
                    username = $2, display_name = $3,
                    highest_guild_role = $4, all_guild_roles = $5,
                    last_sync = NOW()
                   WHERE discord_id = $1""",
                str(after.id), after.name, display, highest, new_roles,
            )

        if old_roles != new_roles:
            logger.info(
                "Discord role change for %s: %s → %s",
                after.name, old_roles, new_roles,
            )


# ---------------------------------------------------------------------------
# Fully-departed player purge
# ---------------------------------------------------------------------------


async def purge_fully_departed_players(pool: asyncpg.Pool) -> dict:
    """Delete player records that have no Discord presence AND no characters.

    When someone leaves both Discord and the WoW guild roster their player
    record is dead weight — no rank, no chars, no Discord link.  This purge
    removes them immediately (no waiting period).

    Cascade order:
      1. Null out NO-ACTION FK references in patt.* and common.* tables
      2. Delete the player row (cascades player_characters, aliases, action_log)
      3. Delete the linked discord_users row (if present)
      4. Delete the linked common.users row (website account) (if present)

    Players with guild_rank_source = 'admin_override' are NOT protected —
    if they have no chars and no Discord, they're gone.
    """
    stats = {"purged": 0, "errors": 0, "names": []}

    async with pool.acquire() as conn:
        candidates = await conn.fetch(
            """
            SELECT
                p.id           AS player_id,
                p.display_name,
                p.website_user_id,
                du.id          AS discord_user_id,
                du.username    AS discord_username
            FROM guild_identity.players p
            LEFT JOIN guild_identity.discord_users du ON du.id = p.discord_user_id
            WHERE p.is_active = TRUE
              AND (du.id IS NULL OR du.is_present = FALSE)
              AND NOT EXISTS (
                  SELECT 1 FROM guild_identity.player_characters pc
                  WHERE pc.player_id = p.id
              )
            """
        )

        for row in candidates:
            player_id = row["player_id"]
            name = row["display_name"] or row["discord_username"] or str(player_id)

            try:
                # Null out NO ACTION FK refs before deleting player
                for stmt, param in [
                    ("UPDATE common.invite_codes SET player_id = NULL WHERE player_id = $1", player_id),
                    ("UPDATE common.invite_codes SET created_by_player_id = NULL WHERE created_by_player_id = $1", player_id),
                    ("UPDATE guild_identity.onboarding_sessions SET verified_player_id = NULL WHERE verified_player_id = $1", player_id),
                    ("UPDATE patt.campaign_entries SET player_id = NULL WHERE player_id = $1", player_id),
                    ("UPDATE patt.campaigns SET created_by_player_id = NULL WHERE created_by_player_id = $1", player_id),
                    ("DELETE FROM patt.player_availability WHERE player_id = $1", player_id),
                    ("UPDATE patt.raid_attendance SET player_id = NULL WHERE player_id = $1", player_id),
                    ("UPDATE patt.raid_events SET created_by_player_id = NULL WHERE created_by_player_id = $1", player_id),
                    ("UPDATE patt.votes SET player_id = NULL WHERE player_id = $1", player_id),
                ]:
                    await conn.execute(stmt, param)

                await conn.execute(
                    "DELETE FROM guild_identity.players WHERE id = $1", player_id
                )

                if row["discord_user_id"]:
                    await conn.execute(
                        "DELETE FROM guild_identity.discord_users WHERE id = $1",
                        row["discord_user_id"],
                    )

                if row["website_user_id"]:
                    await conn.execute(
                        "DELETE FROM common.users WHERE id = $1",
                        row["website_user_id"],
                    )

                stats["purged"] += 1
                stats["names"].append(name)
                logger.info("Purged fully-departed player %d (%s)", player_id, name)

            except Exception as exc:
                logger.error(
                    "Purge failed for player %d (%s): %s", player_id, name, exc
                )
                stats["errors"] += 1

    if stats["purged"]:
        logger.info(
            "Departed player purge: %d removed, %d errors — %s",
            stats["purged"], stats["errors"], ", ".join(stats["names"]),
        )
    return stats


# ---------------------------------------------------------------------------
# Roleless member prune
# ---------------------------------------------------------------------------

NO_ROLE_PRUNE_DAYS = 30


async def prune_roleless_members(
    pool: asyncpg.Pool,
    guild: Optional[discord.Guild],
    prune_days: int = NO_ROLE_PRUNE_DAYS,
) -> dict:
    """Kick Discord members who have had no guild role for prune_days days.

    Only acts on members whose linked player record has NO characters attached.
    For those members:
      1. Null out any dangling FKs in patt.* tables
      2. Delete the player record (cascades aliases, action_log, player_characters)
      3. Kick the Discord member
      4. Log the action

    Members with characters linked are never touched, even if roleless.
    Members not linked to any player record are also never touched.
    """
    stats = {"checked": 0, "pruned": 0, "skipped_has_chars": 0, "skipped_no_player": 0, "errors": 0}

    if not guild:
        logger.warning("prune_roleless_members: no guild available, skipping")
        return stats

    now = datetime.now(timezone.utc)
    cutoff = now.replace(tzinfo=now.tzinfo) if now.tzinfo else now
    # Use interval arithmetic in SQL for the cutoff

    async with pool.acquire() as conn:
        candidates = await conn.fetch(
            """
            SELECT
                du.id AS discord_user_id,
                du.discord_id,
                du.username,
                du.display_name,
                du.no_guild_role_since,
                p.id AS player_id,
                (
                    SELECT COUNT(*) FROM guild_identity.player_characters pc
                    WHERE pc.player_id = p.id
                ) AS character_count
            FROM guild_identity.discord_users du
            JOIN guild_identity.players p ON p.discord_user_id = du.id
            WHERE du.is_present = TRUE
              AND du.highest_guild_role IS NULL
              AND du.no_guild_role_since IS NOT NULL
              AND du.no_guild_role_since < NOW() - ($1 || ' days')::INTERVAL
            """,
            str(prune_days),
        )

        for row in candidates:
            stats["checked"] += 1
            player_id = row["player_id"]
            discord_id = row["discord_id"]
            username = row["username"] or row["display_name"] or discord_id

            if row["character_count"] > 0:
                stats["skipped_has_chars"] += 1
                logger.info(
                    "Prune skipped for %s (player %d): has %d character(s) linked",
                    username, player_id, row["character_count"],
                )
                continue

            try:
                # Null out NO ACTION FK references before deleting the player
                await conn.execute(
                    "UPDATE common.invite_codes SET player_id = NULL WHERE player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE common.invite_codes SET created_by_player_id = NULL WHERE created_by_player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE guild_identity.onboarding_sessions SET verified_player_id = NULL WHERE verified_player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE patt.campaign_entries SET player_id = NULL WHERE player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE patt.campaigns SET created_by_player_id = NULL WHERE created_by_player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "DELETE FROM patt.player_availability WHERE player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE patt.raid_attendance SET player_id = NULL WHERE player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE patt.raid_events SET created_by_player_id = NULL WHERE created_by_player_id = $1",
                    player_id,
                )
                await conn.execute(
                    "UPDATE patt.votes SET player_id = NULL WHERE player_id = $1",
                    player_id,
                )

                # Delete the player record (cascades player_characters, aliases, action_log)
                await conn.execute(
                    "DELETE FROM guild_identity.players WHERE id = $1",
                    player_id,
                )

                # Kick from Discord
                kicked = False
                try:
                    discord_member = guild.get_member(int(discord_id))
                    if discord_member is None:
                        discord_member = await guild.fetch_member(int(discord_id))
                    await discord_member.kick(
                        reason=f"No guild role for {prune_days}+ days (auto-prune)"
                    )
                    kicked = True
                    logger.info(
                        "Kicked Discord member %s (player %d was deleted)",
                        username, player_id,
                    )
                except discord.NotFound:
                    logger.info(
                        "Discord member %s already gone, player %d deleted",
                        username, player_id,
                    )
                    kicked = True  # Already gone, treat as success
                except discord.Forbidden:
                    logger.error(
                        "Missing Kick Members permission for %s", username
                    )
                    stats["errors"] += 1

                if kicked:
                    stats["pruned"] += 1

            except Exception as exc:
                logger.error(
                    "Prune failed for discord_id=%s player_id=%s: %s",
                    discord_id, player_id, exc,
                )
                stats["errors"] += 1

    logger.info(
        "Roleless prune: %d checked, %d pruned, %d skipped (has chars), %d errors",
        stats["checked"], stats["pruned"], stats["skipped_has_chars"], stats["errors"],
    )
    return stats

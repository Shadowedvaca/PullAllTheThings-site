"""
Mitigation functions for data quality rules.

Each function takes (pool, issue_row) and returns True if the issue was resolved.
Successful mitigations mark the audit_issue as resolved with a descriptive resolved_by.

Also contains run_auto_mitigations() which processes all pending auto-mitigate issues.
"""

import logging
from datetime import datetime, timezone

import asyncpg

from .identity_engine import (
    _attribution_for_match,
    _extract_note_key,
    _find_discord_for_key,
    _note_still_matches_player,
    initial_website_rank,
)
from .integrity_checker import upsert_note_alias

logger = logging.getLogger(__name__)


async def mitigate_orphan_wow(pool: asyncpg.Pool, issue_row: dict) -> bool:
    """
    Attempt note-key match to existing player. Returns True if linked.

    Looks at the character's guild_note and tries to find a player whose
    Discord username or display_name matches the note key.
    """
    char_id = issue_row.get("wow_character_id")
    if not char_id:
        return False

    now = datetime.now(timezone.utc)

    async with pool.acquire() as conn:
        char_row = await conn.fetchrow(
            """SELECT id, character_name, guild_note
               FROM guild_identity.wow_characters
               WHERE id = $1 AND removed_at IS NULL""",
            char_id,
        )
        if not char_row:
            return False

        # Already linked — resolve as stale issue
        existing = await conn.fetchval(
            "SELECT player_id FROM guild_identity.player_characters WHERE character_id = $1",
            char_id,
        )
        if existing:
            await conn.execute(
                """UPDATE guild_identity.audit_issues SET
                    resolved_at = $1, resolved_by = 'mitigate_orphan_wow:already_linked'
                   WHERE id = $2""",
                now, issue_row["id"],
            )
            return True

        note_key = _extract_note_key(dict(char_row))
        if not note_key:
            logger.info(
                "orphan_wow: '%s' has no guild note — cannot auto-match",
                char_row["character_name"],
            )
            return False

        # Find a Discord user who has a linked player
        all_discord = await conn.fetch(
            """SELECT du.id, du.discord_id, du.username, du.display_name,
                      p.id AS player_id
               FROM guild_identity.discord_users du
               JOIN guild_identity.players p ON p.discord_user_id = du.id
               WHERE du.is_present = TRUE"""
        )
        discord_match, match_type = _find_discord_for_key(
            note_key, [dict(r) for r in all_discord]
        )
        if not discord_match or not discord_match.get("player_id"):
            logger.info(
                "orphan_wow: '%s' note key '%s' — no matching player found",
                char_row["character_name"], note_key,
            )
            return False

        player_id = discord_match["player_id"]
        _, confidence = _attribution_for_match(match_type, discord_match, from_note=True)
        async with conn.transaction():
            await conn.execute(
                """INSERT INTO guild_identity.player_characters
                       (player_id, character_id, link_source, confidence)
                   VALUES ($1, $2, $3, $4) ON CONFLICT (character_id) DO NOTHING""",
                player_id, char_id, "note_key", confidence,
            )
            await conn.execute(
                """UPDATE guild_identity.audit_issues SET
                    resolved_at = $1, resolved_by = $2
                   WHERE id = $3""",
                now, f"mitigate_orphan_wow:linked_to_{player_id}", issue_row["id"],
            )
        await upsert_note_alias(conn, player_id, note_key, source="note_match")

        logger.info(
            "orphan_wow: linked '%s' to player %d via note key '%s'",
            char_row["character_name"], player_id, note_key,
        )
        return True


async def mitigate_orphan_discord(pool: asyncpg.Pool, issue_row: dict) -> bool:
    """
    Attempt to match Discord username/display_name to unlinked character note keys.

    If matching characters are found, creates a player and links them.
    """
    discord_member_id = issue_row.get("discord_member_id")
    if not discord_member_id:
        return False

    now = datetime.now(timezone.utc)

    async with pool.acquire() as conn:
        du_row = await conn.fetchrow(
            """SELECT id, discord_id, username, display_name
               FROM guild_identity.discord_users WHERE id = $1""",
            discord_member_id,
        )
        if not du_row:
            return False

        # Already linked — resolve as stale issue
        existing = await conn.fetchval(
            "SELECT id FROM guild_identity.players WHERE discord_user_id = $1",
            discord_member_id,
        )
        if existing:
            await conn.execute(
                """UPDATE guild_identity.audit_issues SET
                    resolved_at = $1, resolved_by = 'mitigate_orphan_discord:already_linked'
                   WHERE id = $2""",
                now, issue_row["id"],
            )
            return True

        # Find unlinked characters whose note key matches this Discord user
        unlinked_chars = await conn.fetch(
            """SELECT id, character_name, guild_note, guild_rank_id
               FROM guild_identity.wow_characters
               WHERE removed_at IS NULL AND in_guild = TRUE
                 AND id NOT IN (SELECT character_id FROM guild_identity.player_characters)"""
        )

        discord_username = (du_row["username"] or "").lower().strip()
        discord_display = (du_row["display_name"] or "").lower().strip()

        matched_chars = []
        for char in unlinked_chars:
            note_key = _extract_note_key(dict(char))
            if not note_key:
                continue
            if _note_still_matches_player(
                note_key,
                discord_display,
                discord_username,
                discord_display,
            ):
                matched_chars.append(char)

        if not matched_chars:
            logger.info(
                "orphan_discord: Discord '%s' — no matching unlinked characters found",
                du_row["username"],
            )
            return False

        display = du_row["display_name"] or du_row["username"]
        best_rank_id = await initial_website_rank(conn, matched_chars)

        async with conn.transaction():
            player_id = await conn.fetchval(
                """INSERT INTO guild_identity.players
                       (display_name, discord_user_id, guild_rank_id, guild_rank_source)
                   VALUES ($1, $2, $3, $4) RETURNING id""",
                display, discord_member_id, best_rank_id,
                "wow_character" if best_rank_id else None,
            )
            for char in matched_chars:
                await conn.execute(
                    """INSERT INTO guild_identity.player_characters
                           (player_id, character_id, link_source, confidence)
                       VALUES ($1, $2, $3, $4) ON CONFLICT (character_id) DO NOTHING""",
                    player_id, char["id"], "note_key", "medium",
                )
            await conn.execute(
                """UPDATE guild_identity.audit_issues SET
                    resolved_at = $1, resolved_by = $2
                   WHERE id = $3""",
                now, f"mitigate_orphan_discord:created_player_{player_id}", issue_row["id"],
            )

        # Record note aliases for all linked characters
        for char in matched_chars:
            char_note_key = _extract_note_key(dict(char))
            if char_note_key:
                await upsert_note_alias(conn, player_id, char_note_key, source="note_match")

        logger.info(
            "orphan_discord: created player '%s' (id=%d) for Discord '%s', linked %d char(s)",
            display, player_id, du_row["username"], len(matched_chars),
        )
        return True


async def run_auto_mitigations(pool: asyncpg.Pool) -> dict:
    """
    Process all unresolved audit issues where the rule has auto_mitigate=True.

    Returns stats: {processed, resolved, failed}
    """
    from .rules import RULES

    auto_rules = {k: v for k, v in RULES.items() if v.auto_mitigate and v.mitigate_fn}
    if not auto_rules:
        return {"processed": 0, "resolved": 0, "failed": 0}

    stats = {"processed": 0, "resolved": 0, "failed": 0}

    async with pool.acquire() as conn:
        issues = await conn.fetch(
            """SELECT id, issue_type, severity, wow_character_id, discord_member_id,
                      summary, details, issue_hash, created_at, resolved_at, resolved_by
               FROM guild_identity.audit_issues
               WHERE resolved_at IS NULL
                 AND issue_type = ANY($1::text[])
               ORDER BY created_at""",
            list(auto_rules.keys()),
        )

    for issue in issues:
        issue_type = issue["issue_type"]
        rule = auto_rules.get(issue_type)
        if not rule:
            continue

        stats["processed"] += 1
        try:
            resolved = await rule.mitigate_fn(pool, dict(issue))
            if resolved:
                stats["resolved"] += 1
                logger.info("Auto-mitigated %s issue %d", issue_type, issue["id"])
            else:
                stats["failed"] += 1
        except Exception as exc:
            stats["failed"] += 1
            logger.error(
                "Auto-mitigation error for %s issue %d: %s",
                issue_type, issue["id"], exc,
            )

    if stats["processed"]:
        logger.info(
            "Auto-mitigations complete: %d processed, %d resolved, %d failed",
            stats["processed"], stats["resolved"], stats["failed"],
        )
    return stats

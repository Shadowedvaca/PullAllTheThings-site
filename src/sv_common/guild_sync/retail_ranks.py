"""Provenance and website rank decisions for the configured Retail roster."""

import json
from collections import defaultdict
from datetime import datetime, timedelta, timezone

import asyncpg

from .blizzard_client import BlizzardRoster
from .discord_sync import DISCORD_TO_INGAME_RANK


ROSTER_MAX_AGE = timedelta(hours=6)
DISCORD_MAX_AGE = timedelta(minutes=15)


async def load_rank_mapping(conn: asyncpg.Connection) -> dict[int, asyncpg.Record]:
    rows = await conn.fetch(
        """
        WITH mappings AS (
            SELECT wow_rank_index, id AS guild_rank_id
            FROM common.guild_ranks WHERE wow_rank_index IS NOT NULL
            UNION
            SELECT wow_rank_index, guild_rank_id FROM common.rank_wow_mapping
        )
        SELECT m.wow_rank_index, max(r.id) AS id, max(r.name) AS name
        FROM mappings m JOIN common.guild_ranks r ON r.id = m.guild_rank_id
        GROUP BY m.wow_rank_index HAVING count(*) = 1
        """
    )
    return {row["wow_rank_index"]: row for row in rows}


async def _has_identity_conflict(
    conn: asyncpg.Connection, roster: BlizzardRoster
) -> bool:
    rows = await conn.fetch(
        """
        WITH incoming AS (
            SELECT * FROM unnest($1::bigint[], $2::text[], $3::text[])
                AS i(blizzard_id, name, realm)
        )
        SELECT c.id, c.blizzard_character_id AS blizzard_id,
               lower(c.character_name) AS name, lower(c.realm_slug) AS realm
        FROM guild_identity.wow_characters c
        WHERE EXISTS (
            SELECT 1 FROM incoming i WHERE c.blizzard_character_id = i.blizzard_id
                OR (lower(c.character_name), lower(c.realm_slug)) = (i.name, i.realm)
        )
        FOR UPDATE OF c
        """,
        [char.blizzard_character_id for char in roster.characters],
        [char.character_name.lower() for char in roster.characters],
        [char.realm_slug.lower() for char in roster.characters],
    )
    by_id = {
        row["blizzard_id"]: row["id"] for row in rows if row["blizzard_id"] is not None
    }
    by_name = defaultdict(list)
    for row in rows:
        by_name[(row["name"], row["realm"])].append(row)
    for char in roster.characters:
        named = by_name[(char.character_name.lower(), char.realm_slug.lower())]
        if len(named) > 1:
            return True
        if named:
            stable_match = by_id.get(char.blizzard_character_id)
            if named[0]["blizzard_id"] not in (None, char.blizzard_character_id):
                return True
            if stable_match is not None and named[0]["id"] != stable_match:
                return True
    return False


def privileged_website_rank_level() -> int:
    from guild_portal.config import get_settings

    return min(4, get_settings().jwt_privileged_rank_level)


async def lock_rank_roster(conn: asyncpg.Connection) -> None:
    await conn.execute(
        "SELECT pg_advisory_xact_lock(hashtext('guild_identity'), hashtext('retail_rank_roster'))"
    )


async def record_roster_attempt(
    conn: asyncpg.Connection, roster: BlizzardRoster, log_id: int
) -> str | None:
    # Match the single configured Retail writer and serialize overlapping imports.
    await lock_rank_roster(conn)
    now = datetime.now(timezone.utc)
    latest = await conn.fetchval(
        """
        SELECT max(rank_observed_at) FROM guild_identity.sync_log
        WHERE rank_guild = $1 AND id <> $2
          AND rank_reason IS DISTINCT FROM 'stale_snapshot'
        """,
        roster.guild,
        log_id,
    )
    reason = roster.hold_reason
    if not now - ROSTER_MAX_AGE <= roster.observed_at <= now or (
        latest is not None and roster.observed_at <= latest
    ):
        reason = "stale_snapshot"
    elif not reason:
        if not roster.characters:
            reason = "empty_or_incomplete"
        elif await _has_identity_conflict(conn, roster):
            reason = "ambiguous_identity"

    await conn.execute(
        """
        UPDATE guild_identity.sync_log
        SET rank_guild = $2, rank_observed_at = $3, rank_status = $4, rank_reason = $5
        WHERE id = $1
        """,
        log_id,
        roster.guild,
        roster.observed_at,
        "held" if reason else "accepted",
        reason,
    )
    return reason


def character_observation(
    roster: BlizzardRoster, raw_rank: int, mapping: asyncpg.Record | None, now: datetime
) -> str:
    return json.dumps(
        {
            "source": "blizzard_api",
            "guild": roster.guild,
            "observed_at": roster.observed_at.isoformat(),
            "imported_at": now.isoformat(),
            "raw_rank": raw_rank,
            "mapped_rank_id": mapping["id"] if mapping else None,
            "mapped_rank": mapping["name"] if mapping else None,
        }
    )


def is_verified_rank_link(source: str, confidence: str) -> bool:
    return source == "battlenet_oauth" or (
        source == "manual" and confidence == "confirmed"
    )


def wow_candidate(
    characters: list[asyncpg.Record], guild: str, observed_at: datetime
) -> tuple[asyncpg.Record | None, str | None]:
    current = []
    for char in characters:
        if not char["in_guild"] or char["removed_at"] is not None:
            continue
        if not is_verified_rank_link(char["link_source"], char["confidence"]):
            return None, "unverified_link"
        if char["observed_at"] != observed_at.isoformat() or char["guild"] != guild:
            return None, "stale_character"
        if char["rank_level"] is None:
            return None, "unmapped_or_conflicting_rank"
        current.append(char)
    if current:
        return max(
            current, key=lambda char: (char["rank_level"], -char["character_id"])
        ), None
    if not characters or not all(
        is_verified_rank_link(char["link_source"], char["confidence"])
        for char in characters
    ):
        return None, "unverified_absence"
    return None, None


async def load_rank_links(
    conn: asyncpg.Connection, player_ids: list[int], *, lock: bool
):
    links = await conn.fetch(
        """
        SELECT pc.player_id, pc.character_id, pc.link_source, pc.confidence,
               c.in_guild, c.removed_at, c.guild_rank_id,
               c.wow_rank_observation->>'observed_at' AS observed_at,
               c.wow_rank_observation->>'guild' AS guild,
               (c.wow_rank_observation->>'raw_rank')::integer AS raw_rank,
               r.level AS rank_level
        FROM guild_identity.player_characters pc
        JOIN guild_identity.wow_characters c ON c.id = pc.character_id
        LEFT JOIN common.guild_ranks r ON r.id = c.guild_rank_id
        WHERE pc.player_id = ANY($1::integer[])
        """
        + (" FOR SHARE OF pc" if lock else ""),
        player_ids,
    )
    by_player = defaultdict(list)
    for link in links:
        by_player[link["player_id"]].append(link)
    return by_player


async def record_website_ranks(
    conn: asyncpg.Connection,
    roster: BlizzardRoster,
    now: datetime,
    privileged_level: int,
) -> None:
    players = await conn.fetch(
        """
        SELECT p.id, p.guild_rank_id, p.guild_rank_source, p.website_user_id,
               current.level AS rank_level, d.last_sync AS discord_seen, d.all_guild_roles
        FROM guild_identity.players p
        LEFT JOIN common.guild_ranks current ON current.id = p.guild_rank_id
        LEFT JOIN guild_identity.discord_users d ON d.id = p.discord_user_id AND d.is_present
        WHERE p.is_active AND EXISTS (
            SELECT 1 FROM guild_identity.player_characters pc WHERE pc.player_id = p.id
        )
        ORDER BY p.id
        FOR UPDATE OF p
        """
    )
    by_player = await load_rank_links(
        conn, [player["id"] for player in players], lock=True
    )
    guild_ranks = {
        row["name"].casefold(): row
        for row in await conn.fetch("SELECT id, name, level FROM common.guild_ranks")
    }
    discord_ranks = {
        discord_role.casefold(): guild_ranks[rank_name.casefold()]
        for discord_role, rank_name in DISCORD_TO_INGAME_RANK.items()
        if rank_name.casefold() in guild_ranks
    }

    for player in players:
        characters = by_player[player["id"]]
        candidate, hold = wow_candidate(characters, roster.guild, roster.observed_at)
        rank_id = candidate["guild_rank_id"] if candidate else None
        rank_level = candidate["rank_level"] if candidate else None
        winner = candidate["character_id"] if candidate else None
        source = "blizzard_api" if candidate else None
        if rank_id is None and not hold and characters:
            seen = player["discord_seen"]
            if seen is not None and now - DISCORD_MAX_AGE <= seen <= now:
                held_ranks = [
                    discord_ranks[role.casefold()]
                    for role in player["all_guild_roles"] or []
                    if role.casefold() in discord_ranks
                ]
                if held_ranks:
                    highest = max(held_ranks, key=lambda rank: rank["level"])
                    rank_id, rank_level = highest["id"], highest["level"]
                    source = "discord_continuity"
            hold = "continuity_review" if rank_id is not None else "no_current_rank"

        before = player["guild_rank_id"]
        effective = before
        if player["guild_rank_source"] == "admin_override":
            hold = "manual_override"
        if not hold and rank_id is not None and rank_id != before:
            if max(player["rank_level"] or 0, rank_level) >= privileged_level:
                hold = "privileged_review"
            else:
                effective = rank_id

        evidence = json.dumps(
            {
                "guild": roster.guild,
                "observed_at": roster.observed_at.isoformat(),
                "source": source,
                "winning_character_id": winner,
                "candidate_rank_id": rank_id,
                "previous_rank_id": before,
                "effective_rank_id": effective,
                "outcome": "held"
                if hold
                else "applied"
                if effective != before
                else "unchanged",
                "reason": hold or ("fresh_roster" if candidate else "no_current_rank"),
            }
        )
        if effective != before:
            await conn.execute(
                """
                UPDATE guild_identity.players
                SET guild_rank_id = $2, guild_rank_source = 'wow_character',
                    wow_rank_decision = $3, updated_at = $4
                WHERE id = $1
                """,
                player["id"],
                effective,
                evidence,
                now,
            )
            if player["website_user_id"] is not None:
                await conn.execute(
                    """
                    UPDATE common.auth_sessions
                    SET revoked_at = $2, revoked_reason = 'privilege_change'
                    WHERE user_id = $1 AND revoked_at IS NULL
                    """,
                    player["website_user_id"],
                    now,
                )
        else:
            await conn.execute(
                "UPDATE guild_identity.players SET wow_rank_decision = $2 WHERE id = $1",
                player["id"],
                evidence,
            )

"""Plan and verify Discord role changes from current WoW rank evidence."""

import asyncio
import json
from collections import Counter
from dataclasses import dataclass
from datetime import datetime, timezone

import asyncpg
import discord

from .discord_sync import DISCORD_TO_INGAME_RANK, get_all_guild_roles
from .retail_ranks import (
    DISCORD_MAX_AGE,
    ROSTER_MAX_AGE,
    load_rank_links,
    load_rank_mapping,
    lock_rank_roster,
    wow_candidate,
)

_MANAGED = frozenset({"Initiate", "Member", "Veteran", "Officer"})
_ROLE_NAMES = {rank: role for role, rank in DISCORD_TO_INGAME_RANK.items()}
_PLAYERS = """
SELECT p.id, p.guild_rank_source, p.wow_rank_decision,
       d.discord_id, d.is_present, d.last_sync, d.all_guild_roles
FROM guild_identity.players p
JOIN guild_identity.discord_users d ON d.id = p.discord_user_id
WHERE p.is_active AND ($1::integer IS NULL OR p.id = $1)
"""
_AUDIT_ACTION = "rank_discord_reconciliation"
_DISCORD_ERRORS = (discord.HTTPException, TimeoutError)
_REASON = "Guild rank reconciliation from verified WoW roster"


@dataclass(frozen=True)
class RankPlan:
    player_id: int
    discord_id: str
    reason: str
    before: tuple[str, ...]
    target: str | None = None
    character_id: int | None = None
    observed_at: datetime | None = None
    discord_seen: datetime | None = None


def _plan(player, links, ranks, wow_mapping, guild_key, attempt, now) -> RankPlan:
    before = tuple(player["all_guild_roles"] or ())
    decision = json.loads(player["wow_rank_decision"] or "{}")

    observed_at = attempt["rank_observed_at"] if attempt else None

    def result(reason, target=None, character_id=None):
        return RankPlan(
            player["id"],
            player["discord_id"],
            reason,
            before,
            target,
            character_id,
            observed_at,
            player["last_sync"],
        )

    if player["guild_rank_source"] == "admin_override":
        return result("manual_override")
    if (
        not player["is_present"]
        or not player["last_sync"]
        or not (now - DISCORD_MAX_AGE <= player["last_sync"] <= now)
    ):
        return result("stale_discord")
    if not attempt or attempt["rank_status"] != "accepted":
        return result("unaccepted_roster")
    if not observed_at or not now - ROSTER_MAX_AGE <= observed_at <= now:
        return result("stale_snapshot")
    if (decision.get("guild"), decision.get("observed_at")) != (
        guild_key,
        observed_at.isoformat(),
    ):
        return result("unresolved_source")
    if decision.get("source") == "discord_continuity":
        role_levels = {
            _ROLE_NAMES[rank["name"]]: rank["level"]
            for rank in ranks.values()
            if rank["name"] in _ROLE_NAMES
        }
        retained = max(
            (role for role in before if role in role_levels),
            key=role_levels.get,
            default=None,
        )
        return result("continuity_review", retained)
    if decision.get("source") != "blizzard_api" or decision.get("reason") not in {
        "fresh_roster",
        "privileged_review",
    }:
        return result("unresolved_source")

    winner, hold = wow_candidate(links, guild_key, observed_at)
    if hold or not winner:
        return result(hold or "unresolved_source")
    if any(
        wow_mapping.get(link["raw_rank"]) is None
        or wow_mapping[link["raw_rank"]]["id"] != link["guild_rank_id"]
        for link in links
        if link["in_guild"] and link["removed_at"] is None
    ):
        return result("unmapped_or_conflicting_rank")
    if (winner["character_id"], winner["guild_rank_id"]) != (
        decision.get("winning_character_id"),
        decision.get("candidate_rank_id"),
    ):
        return result("unresolved_source")

    target = _ROLE_NAMES.get(ranks[winner["guild_rank_id"]]["name"])
    character_id = winner["character_id"]
    if len(before) != 1 or before[0] not in _MANAGED or target not in _MANAGED:
        return result("role_review", target, character_id)
    reason = "matched" if before == (target,) else "proposed"
    return result(reason, target, character_id)


async def _load_plans(conn, guild_key, player_id=None, *, lock=False):
    rows = await conn.fetch(_PLAYERS + (" FOR UPDATE OF p" if lock else ""), player_id)
    links = await load_rank_links(conn, [row["id"] for row in rows], lock=lock)
    ranks = {
        r["id"]: r
        for r in await conn.fetch(
            "SELECT id, name, level, discord_role_id FROM common.guild_ranks"
        )
    }
    wow_mapping = await load_rank_mapping(conn)
    attempt = await conn.fetchrow(
        """
        SELECT rank_status, rank_observed_at
        FROM guild_identity.sync_log
        WHERE rank_guild = $1 AND rank_reason IS DISTINCT FROM 'stale_snapshot'
        ORDER BY rank_observed_at DESC, id DESC LIMIT 1
        """,
        guild_key,
    )
    now = datetime.now(timezone.utc)
    plans = [
        _plan(row, links[row["id"]], ranks, wow_mapping, guild_key, attempt, now)
        for row in rows
    ]
    return plans, ranks


def _role_pair(guild, plan, ranks):
    """Resolve both references by guild-level role ID and reject duplicate names."""
    roles = []
    for name in (plan.before[0], plan.target):
        rank_name = DISCORD_TO_INGAME_RANK[name]
        mappings = [
            row["discord_role_id"] for row in ranks.values() if row["name"] == rank_name
        ]
        candidates = [
            role for role in guild.roles if role.name.casefold() == name.casefold()
        ]
        if len(mappings) != 1 or len(candidates) != 1:
            return None
        role = candidates[0]
        if (
            mappings[0] != str(role.id)
            or sum(row["discord_role_id"] == str(role.id) for row in ranks.values())
            != 1
            or not role.is_assignable()
        ):
            return None
        roles.append(role)
    return roles


async def report_discord_ranks(pool, guild, guild_key, *, configured_guild_id):
    """Report the proposed swaps from stored observations without provider writes."""
    if str(guild.id) != str(configured_guild_id):
        return {"wrong_discord_guild": 1}
    async with pool.acquire() as conn:
        async with conn.transaction(isolation="repeatable_read", readonly=True):
            plans, ranks = await _load_plans(conn, guild_key)

    return dict(
        Counter(
            "role_mapping_review"
            if plan.reason == "proposed" and not _role_pair(guild, plan, ranks)
            else plan.reason
            for plan in plans
        )
    )


def _role_ids(member):
    return {role.id for role in member.roles}


async def _fetch_member(guild, discord_id):
    async with asyncio.timeout(10):
        return await guild.fetch_member(int(discord_id))


async def _swap(guild, member, old_role, target_role):
    initial_ids = _role_ids(member)
    added_ids = initial_ids | {target_role.id}
    final_ids = added_ids - {old_role.id}
    action = "Discord roles changed during correction"
    try:
        async with asyncio.timeout(10):
            # Per-role requests preserve concurrent and unrelated role assignments.
            await member.add_roles(target_role, reason=_REASON)
        current = await _fetch_member(guild, member.id)
        if _role_ids(current) == added_ids:
            async with asyncio.timeout(10):
                await current.remove_roles(old_role, reason=_REASON)
            action = "Discord result differed from the planned role set"
    except _DISCORD_ERRORS:
        action = "Discord returned a role update error"
    try:
        observed = await _fetch_member(guild, member.id)
    except _DISCORD_ERRORS:
        return False, None, "Discord role state could not be verified"
    verified = _role_ids(observed) == final_ids
    return verified, get_all_guild_roles(observed), _REASON if verified else action


async def reconcile_discord_rank(
    pool: asyncpg.Pool,
    guild: discord.Guild,
    guild_key: str,
    player_id: int,
    *,
    configured_guild_id: str,
) -> str:
    """Apply a single swap. Scheduled callers only use the report-only entry point."""
    if str(guild.id) != str(configured_guild_id):
        return "wrong_discord_guild"

    async with pool.acquire() as conn:
        async with conn.transaction():
            # The lock order matches Blizzard roster ingestion.
            await lock_rank_roster(conn)
            plans, ranks = await _load_plans(conn, guild_key, player_id, lock=True)
            if not plans:
                return "player_missing"
            plan = plans[0]
            if plan.reason != "proposed":
                return plan.reason
            roles = _role_pair(guild, plan, ranks)
            if roles is None:
                return "role_mapping_review"
            old_role, target_role = roles
            try:
                member = await _fetch_member(guild, plan.discord_id)
            except _DISCORD_ERRORS:
                return "member_fetch_failed"
            mapped_ids = {row["discord_role_id"] for row in ranks.values()}
            held_ids = {
                str(role.id) for role in member.roles if str(role.id) in mapped_ids
            }
            observed = get_all_guild_roles(member)
            if (
                not member.bot
                and observed == [plan.target]
                and held_ids == {str(target_role.id)}
            ):
                return "matched"
            if (
                member.bot
                or observed != list(plan.before)
                or held_ids != {str(old_role.id)}
            ):
                return "changed_since_observation"

            now = datetime.now(timezone.utc)
            if (
                now - plan.observed_at > ROSTER_MAX_AGE
                or now - plan.discord_seen > DISCORD_MAX_AGE
            ):
                return "evidence_expired"

            verified, after, reason = await _swap(guild, member, old_role, target_role)
            outcome = "Verified" if verified else "Needs review"
            await conn.execute(
                """
                INSERT INTO guild_identity.player_action_log (player_id, action, details)
                VALUES ($1, $2, $3::jsonb)
                """,
                player_id,
                _AUDIT_ACTION,
                json.dumps(
                    {
                        "actor": "Discord bot",
                        "outcome": outcome,
                        "verified": verified,
                        "reason": reason,
                        "before": {"discord": list(plan.before)},
                        "after": {"discord": after, "observed": after is not None},
                        "expected_discord_role": plan.target,
                        "guild": guild_key,
                        "winning_character_id": plan.character_id,
                        "observed_at": plan.observed_at.isoformat(),
                        "discord_seen": datetime.now(timezone.utc).isoformat()
                        if after is not None
                        else None,
                        "discord_failure_at": datetime.now(timezone.utc).isoformat()
                        if not verified
                        else None,
                    }
                ),
            )
            return "verified" if verified else "write_needs_review"

"""Read current rank evidence and record scoped officer review decisions."""

from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from sv_common.db.models import GuildRank, GuildSyncLog, Player, PlayerActionLog
from sv_common.guild_sync.integrity_checker import INGAME_TO_DISCORD_ROLE
from sv_common.guild_sync.retail_ranks import (
    DISCORD_MAX_AGE,
    ROSTER_MAX_AGE,
    is_verified_rank_link,
)


REVIEW_ACTIONS = {
    "rank_no_change": "Record no access change",
    "rank_recheck": "Recheck stored evidence",
    "rank_discord_failure": "Record a Discord write failure",
}
AUDIT_ACTIONS = {
    **REVIEW_ACTIONS,
    "rank_discord_reconciliation": "Discord bot role correction",
}
REVIEW_REASONS = {
    "ambiguous_identity": "Confirm the character identity in Player Manager.",
    "continuity_review": "Verify guild absence and the recorded Discord roles.",
    "empty_or_incomplete": "Wait for a complete roster from the configured guild.",
    "invalid_rank": "Check the raw rank in the configured WoW roster.",
    "manual_override": "Review the website rank override in Roster.",
    "missing_source": "Confirm guild membership and wait for an accepted roster.",
    "no_current_rank": "Check guild membership, character links, and Discord presence.",
    "privileged_review": "Review the access change before applying a correction.",
    "provider_failed": "Check the guild roster sync and recheck after it succeeds.",
    "stale_character": "Refresh the roster before acting on this character.",
    "stale_snapshot": "Wait for a current roster before acting on this evidence.",
    "unmapped_or_conflicting_rank": "Check the raw WoW rank in Reference Tables.",
    "unverified_absence": "Verify linked character ownership and guild absence.",
    "unverified_link": "Verify ownership or correct the character link in Player Manager.",
}

_CASE_ROWS = text(
    """
    SELECT p.id AS player_id, p.display_name, p.guild_rank_id AS website_rank_id,
           p.guild_rank_source, p.wow_rank_decision,
           du.is_present, du.last_sync AS discord_seen, du.all_guild_roles,
           du.highest_guild_role,
           wc.id AS character_id, wc.character_name, wc.realm_slug,
           wc.wow_rank_observation, pc.link_source, pc.confidence
    FROM guild_identity.players p
    LEFT JOIN guild_identity.discord_users du ON du.id = p.discord_user_id
    LEFT JOIN guild_identity.player_characters pc ON pc.player_id = p.id
    LEFT JOIN guild_identity.wow_characters wc ON wc.id = pc.character_id
        AND wc.in_guild AND wc.removed_at IS NULL
    WHERE p.is_active AND (p.wow_rank_decision IS NOT NULL OR p.guild_rank_id IS NOT NULL
                           OR p.discord_user_id IS NOT NULL OR pc.character_id IS NOT NULL)
        AND (CAST(:player_id AS integer) IS NULL OR p.id = :player_id)
    ORDER BY lower(p.display_name), p.id, lower(wc.character_name), wc.id
    """
)


@dataclass(frozen=True)
class CharacterRankReview:
    name: str
    realm: str
    guild: str | None
    observed_at: datetime | None
    raw_rank: int | None
    actual_rank: str | None
    expected_rank: str | None
    recommendation: str


@dataclass(frozen=True)
class RankReview:
    player_id: int
    name: str
    guild: str | None
    source: str | None
    observed_at: datetime | None
    winning_character: str | None
    expected_rank: str | None
    expected_discord_role: str | None
    website_rank: str | None
    previous_website_rank: str | None
    website_source: str | None
    source_outcome: str | None
    discord_roles: tuple[str, ...]
    discord_seen: datetime | None
    discord_current: bool
    status: str
    reason: str
    characters: list[CharacterRankReview]
    last_action: PlayerActionLog | None


def can_review_ranks(actor: Player | None) -> bool:
    return (
        actor is not None
        and actor.guild_rank is not None
        and actor.guild_rank.level >= 4
    )


def _timestamp(value: str | None) -> datetime | None:
    if not value:
        return None
    try:
        timestamp = datetime.fromisoformat(value)
    except ValueError:
        return None
    return timestamp if timestamp.tzinfo is not None else None


def _character_reviews(rows, ranks, candidate, attempts, source_current, now):
    reviews = []
    for row in rows:
        if row["character_id"] is None:
            continue
        observation = row["wow_rank_observation"] or {}
        actual = observation.get("mapped_rank")
        actual_rank = ranks.get(observation.get("mapped_rank_id"))
        character_seen = _timestamp(observation.get("observed_at"))
        attempt = attempts.get(observation.get("guild"))
        current_observation = (
            character_seen is not None
            and now - ROSTER_MAX_AGE <= character_seen <= now
            and attempt is not None
            and attempt.rank_status == "accepted"
            and attempt.rank_observed_at == character_seen
        )
        if (
            not source_current
            or candidate is None
            or not is_verified_rank_link(row["link_source"], row["confidence"])
            or not current_observation
            or not actual
            or actual_rank is None
        ):
            recommendation = "Review evidence"
        elif actual_rank.id == candidate.id:
            continue
        else:
            recommendation = (
                "Promote in WoW"
                if actual_rank.level < candidate.level
                else "Demote in WoW"
            )
        reviews.append(
            CharacterRankReview(
                name=row["character_name"],
                realm=row["realm_slug"],
                guild=observation.get("guild"),
                observed_at=character_seen,
                raw_rank=observation.get("raw_rank"),
                actual_rank=actual,
                expected_rank=candidate.name if candidate else None,
                recommendation=recommendation,
            )
        )
    return reviews


def _build_case(rows, ranks, attempts, last_action, now):
    row = rows[0]
    decision = row["wow_rank_decision"] or {}
    guild = decision.get("guild")
    observed_at = _timestamp(decision.get("observed_at"))
    candidate = ranks.get(decision.get("candidate_rank_id"))
    website = ranks.get(row["website_rank_id"])
    previous_website = ranks.get(decision.get("previous_rank_id"))
    attempt = attempts.get(guild)
    source_reason = None
    if observed_at is None:
        source_reason = "missing_source"
    elif attempt is None or not now - ROSTER_MAX_AGE <= observed_at <= now:
        source_reason = "stale_snapshot"
    elif attempt.rank_status != "accepted":
        source_reason = attempt.rank_reason or "missing_source"
    elif attempt.rank_observed_at != observed_at:
        source_reason = "stale_snapshot"

    source_current = source_reason is None
    characters = _character_reviews(
        rows, ranks, candidate, attempts, source_current, now
    )
    discord_seen = row["discord_seen"]
    discord_current = bool(
        row["is_present"]
        and discord_seen
        and now - DISCORD_MAX_AGE <= discord_seen <= now
        and row["all_guild_roles"] is not None
    )
    roles = tuple(row["all_guild_roles"] or ())
    if row["all_guild_roles"] is None and row["highest_guild_role"]:
        roles = (row["highest_guild_role"],)
    expected_discord = INGAME_TO_DISCORD_ROLE.get(candidate.name) if candidate else None

    hold_reason = source_reason or (
        decision.get("reason") if decision.get("outcome") == "held" else None
    )
    if row["guild_rank_source"] == "admin_override" and not source_reason:
        hold_reason = "manual_override"
    if hold_reason or not candidate:
        status = "Held"
        reason = REVIEW_REASONS.get(hold_reason, REVIEW_REASONS["missing_source"])
    elif not discord_current or expected_discord is None:
        status = "Needs evidence"
        reason = "Refresh the Discord member observation and verify its tracked role mapping."
    elif (
        characters
        or row["website_rank_id"] != candidate.id
        or {role.casefold() for role in roles} != {expected_discord.casefold()}
    ):
        status = "Discrepancy"
        reason = (
            "Compare the observations before deciding how to correct the discrepancy."
        )
    else:
        status = "Verified"
        reason = "The recorded ranks and tracked Discord role agree."

    winner = next(
        (
            item["character_name"]
            for item in rows
            if item["character_id"] == decision.get("winning_character_id")
        ),
        None,
    )
    return RankReview(
        player_id=row["player_id"],
        name=row["display_name"],
        guild=guild,
        source=decision.get("source"),
        observed_at=observed_at,
        winning_character=winner,
        expected_rank=candidate.name if candidate else None,
        expected_discord_role=expected_discord,
        website_rank=website.name if website else None,
        previous_website_rank=previous_website.name if previous_website else None,
        website_source=row["guild_rank_source"],
        source_outcome=decision.get("outcome"),
        discord_roles=roles,
        discord_seen=discord_seen,
        discord_current=discord_current,
        status=status,
        reason=reason,
        characters=characters,
        last_action=last_action,
    )


async def load_rank_reviews(
    db: AsyncSession, player_id: int | None = None
) -> list[RankReview]:
    rows = (await db.execute(_CASE_ROWS, {"player_id": player_id})).mappings().all()
    if not rows:
        return []

    ranks = {rank.id: rank for rank in (await db.scalars(select(GuildRank))).all()}
    attempt_query = (
        select(GuildSyncLog)
        .where(
            GuildSyncLog.rank_guild.is_not(None),
            GuildSyncLog.rank_reason.is_distinct_from("stale_snapshot"),
        )
        .distinct(GuildSyncLog.rank_guild)
        .order_by(
            GuildSyncLog.rank_guild,
            GuildSyncLog.rank_observed_at.desc(),
            GuildSyncLog.id.desc(),
        )
    )
    attempts = {row.rank_guild: row for row in (await db.scalars(attempt_query)).all()}
    action_query = (
        select(PlayerActionLog)
        .where(PlayerActionLog.action.in_(AUDIT_ACTIONS))
        .distinct(PlayerActionLog.player_id)
        .order_by(
            PlayerActionLog.player_id,
            PlayerActionLog.created_at.desc(),
            PlayerActionLog.id.desc(),
        )
    )
    if player_id is not None:
        action_query = action_query.where(PlayerActionLog.player_id == player_id)
    actions = {
        action.player_id: action for action in (await db.scalars(action_query)).all()
    }
    groups = defaultdict(list)
    for row in rows:
        groups[row["player_id"]].append(row)
    now = datetime.now(timezone.utc)
    return [
        _build_case(group, ranks, attempts, actions.get(player_id), now)
        for player_id, group in groups.items()
    ]


async def rank_review_history(db: AsyncSession) -> list[PlayerActionLog]:
    query = (
        select(PlayerActionLog)
        .where(PlayerActionLog.action.in_(AUDIT_ACTIONS))
        .options(selectinload(PlayerActionLog.player))
        .order_by(PlayerActionLog.created_at.desc(), PlayerActionLog.id.desc())
        .limit(200)
    )
    return list((await db.scalars(query)).all())


async def record_rank_review(
    db: AsyncSession, actor: Player, player_id: int, action: str
) -> bool:
    if not can_review_ranks(actor):
        raise PermissionError("Officer access required")
    if action not in REVIEW_ACTIONS:
        raise ValueError("Unknown rank review action")
    # Serialize decisions for the same person so retries retain the previous outcome.
    await db.execute(select(Player.id).where(Player.id == player_id).with_for_update())
    cases = await load_rank_reviews(db, player_id)
    if not cases:
        return False

    case = cases[0]
    after = {"website": case.website_rank, "discord": list(case.discord_roles)}
    prior = case.last_action
    previous = (prior.details or {}) if prior else {}
    before = previous.get("after", after)
    now = datetime.now(timezone.utc)
    failure_at = _timestamp(previous.get("discord_failure_at"))
    if action == "rank_discord_failure":
        failure_at = now
    discord_observation_after_failure = failure_at is None or (
        case.discord_seen is not None and case.discord_seen > failure_at
    )
    verified = (
        action == "rank_recheck"
        and case.status == "Verified"
        and discord_observation_after_failure
    )
    if action == "rank_discord_failure":
        outcome = "Failure reported"
    elif action == "rank_no_change":
        outcome = "No action"
    elif verified:
        outcome = "Verified"
    elif case.status == "Held":
        outcome = "Suppressed"
    else:
        outcome = "Recheck needed"
    reason = case.reason
    if action == "rank_discord_failure" or not discord_observation_after_failure:
        reason = "A Discord write failure was reported. Recheck after a fresh Discord member observation."

    db.add(
        PlayerActionLog(
            player_id=case.player_id,
            action=action,
            created_at=now,
            details={
                "actor": actor.display_name,
                "outcome": outcome,
                "verified": verified,
                "reason": reason,
                "before": before,
                "after": after,
                "expected_rank": case.expected_rank,
                "expected_discord_role": case.expected_discord_role,
                "guild": case.guild,
                "winning_character": case.winning_character,
                "observed_at": case.observed_at.isoformat()
                if case.observed_at
                else None,
                "discord_seen": case.discord_seen.isoformat()
                if case.discord_seen
                else None,
                "discord_failure_at": failure_at.isoformat()
                if failure_at and not verified
                else None,
            },
        )
    )
    await db.flush()
    return True

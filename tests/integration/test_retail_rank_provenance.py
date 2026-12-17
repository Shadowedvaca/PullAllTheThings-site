import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

import pytest

from sv_common.guild_sync.blizzard_client import BlizzardRoster, CharacterProfileData
from sv_common.guild_sync.db_sync import sync_addon_data, sync_blizzard_roster
from sv_common.guild_sync.sync_logger import SyncLogEntry

GUILD = "retail:us:synthetic:fixture"


def character(name: str, stable_id: int, raw_rank: int) -> CharacterProfileData:
    return CharacterProfileData(
        character_name=name,
        realm_slug="synthetic",
        realm_name="Synthetic",
        character_class="Warrior",
        blizzard_character_id=stable_id,
        guild_rank=raw_rank,
    )


async def seed_ranks(conn):
    rows = await conn.fetch(
        """
        INSERT INTO common.guild_ranks (name, level, wow_rank_index)
        VALUES ('Initiate', 1, 4), ('Member', 2, 3), ('Veteran', 3, 2),
               ('Officer', 4, 1), ('Guild Leader', 5, 0)
        RETURNING id, level
        """
    )
    return {row["level"]: row["id"] for row in rows}


async def add_character(conn, observed, rank_id):
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.wow_characters (
            character_name, realm_slug, blizzard_character_id, guild_rank_id
        ) VALUES ($1, $2, $3, $4) RETURNING id
        """,
        observed.character_name,
        observed.realm_slug,
        observed.blizzard_character_id,
        rank_id,
    )


async def link(conn, player_id, character_id, *, verified=True):
    await conn.execute(
        """
        INSERT INTO guild_identity.player_characters (
            player_id, character_id, link_source, confidence
        ) VALUES ($1, $2, $3, $4)
        """,
        player_id,
        character_id,
        "battlenet_oauth" if verified else "fuzzy_name",
        "high" if verified else "low",
    )


async def create_player(conn, rank_id, *, user_id=None, source="wow_character"):
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.players (
            display_name, website_user_id, guild_rank_id, guild_rank_source
        ) VALUES ('Synthetic Member', $1, $2, $3) RETURNING id
        """,
        user_id,
        rank_id,
        source,
    )


async def ingest(pool, characters, *, when=None, hold=None, guild=GUILD):
    roster = BlizzardRoster(guild, when or datetime.now(timezone.utc), characters, hold)
    async with SyncLogEntry(pool, "blizzard_api") as log:
        stats = await sync_blizzard_roster(
            pool, roster.characters, roster=roster, rank_log_id=log.log_id
        )
    return stats, log.log_id


@pytest.mark.parametrize(("old_level", "new_level", "raw_rank"), [(2, 3, 2), (3, 2, 3)])
async def test_fresh_rank_resolves_site_access_without_removed_officer_alt(
    guild_db, old_level, new_level, raw_rank
):
    observed = character("Fixturemain", 8001, raw_rank)
    stale = character("Fixturealt", 8002, 1)
    now = datetime.now(timezone.utc)
    session_id = str(uuid4())
    async with guild_db.acquire() as conn:
        ranks = await seed_ranks(conn)
        user_id = await conn.fetchval(
            "INSERT INTO common.users (password_hash, is_active) VALUES ('synthetic', TRUE) RETURNING id"
        )
    try:
        async with guild_db.acquire() as conn:
            player = await create_player(conn, ranks[old_level], user_id=user_id)
            main_id = await add_character(conn, observed, ranks[old_level])
            alt_id = await add_character(conn, stale, ranks[4])
            await link(conn, player, main_id)
            await link(conn, player, alt_id)
            await conn.execute(
                """
                INSERT INTO common.auth_sessions
                    (id, user_id, rank_level_at_issue, issued_at, expires_at)
                VALUES ($1, $2, $3, $4, $5)
                """,
                session_id,
                user_id,
                old_level,
                now,
                now + timedelta(days=1),
            )

        stats, log_id = await ingest(guild_db, [observed], when=now)
        assert stats["removed"] == 1
        async with guild_db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT guild_rank_id, wow_rank_decision FROM guild_identity.players WHERE id = $1",
                player,
            )
            assert row["guild_rank_id"] == ranks[new_level]
            assert json.loads(row["wow_rank_decision"]) == {
                "guild": GUILD,
                "observed_at": now.isoformat(),
                "source": "blizzard_api",
                "winning_character_id": main_id,
                "candidate_rank_id": ranks[new_level],
                "previous_rank_id": ranks[old_level],
                "effective_rank_id": ranks[new_level],
                "outcome": "applied",
                "reason": "fresh_roster",
            }
            rank = json.loads(
                await conn.fetchval(
                    "SELECT wow_rank_observation FROM guild_identity.wow_characters WHERE id = $1",
                    main_id,
                )
            )
            assert rank["source"] == "blizzard_api"
            assert rank["guild"] == GUILD
            assert rank["observed_at"] == now.isoformat()
            assert rank["raw_rank"] == raw_rank
            assert rank["mapped_rank_id"] == ranks[new_level]
            assert (
                await conn.fetchval(
                    "SELECT rank_status FROM guild_identity.sync_log WHERE id = $1",
                    log_id,
                )
                == "accepted"
            )
            assert (
                await conn.fetchval(
                    "SELECT revoked_reason FROM common.auth_sessions WHERE id = $1",
                    session_id,
                )
                == "privilege_change"
            )

        await sync_addon_data(
            guild_db,
            [{"name": observed.character_name, "rank": 1, "guild_note": "fixture"}],
        )
        async with guild_db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT guild_note, guild_rank_id, wow_rank_observation FROM guild_identity.wow_characters WHERE id = $1",
                main_id,
            )
            assert row["guild_note"] == "fixture"
            assert row["guild_rank_id"] == ranks[new_level]
            assert json.loads(row["wow_rank_observation"]) == rank
    finally:
        async with guild_db.acquire() as conn:
            await conn.execute(
                "DELETE FROM guild_identity.players WHERE website_user_id = $1", user_id
            )
            await conn.execute("DELETE FROM common.users WHERE id = $1", user_id)


@pytest.mark.parametrize(
    ("reason", "raw_rank", "verified", "source"),
    [
        ("unmapped_or_conflicting_rank", 5, True, "wow_character"),
        ("unmapped_or_conflicting_rank", 6, True, "wow_character"),
        ("unverified_link", 2, False, "wow_character"),
        ("manual_override", 2, True, "admin_override"),
        ("privileged_review", 1, True, "wow_character"),
    ],
)
async def test_held_rank_leaves_effective_access_unchanged(
    guild_db, reason, raw_rank, verified, source
):
    observed = character("Fixturemain", 8001, raw_rank)
    lower = character("Fixturealt", 8002, 4)
    async with guild_db.acquire() as conn:
        ranks = await seed_ranks(conn)
        await conn.execute(
            "UPDATE common.guild_ranks SET wow_rank_index = 6 WHERE id = $1", ranks[3]
        )
        await conn.execute(
            "INSERT INTO common.rank_wow_mapping (wow_rank_index, guild_rank_id) VALUES (6, $1), (2, $2)",
            ranks[4],
            ranks[3],
        )
        player = await create_player(conn, ranks[2], source=source)
        await link(
            conn,
            player,
            await add_character(conn, observed, ranks[2]),
            verified=verified,
        )
        await link(conn, player, await add_character(conn, lower, ranks[1]))

    await ingest(guild_db, [observed, lower])
    async with guild_db.acquire() as conn:
        result = await conn.fetchrow(
            "SELECT guild_rank_id, guild_rank_source, wow_rank_decision FROM guild_identity.players WHERE id = $1",
            player,
        )
        assert result["guild_rank_id"] == ranks[2]
        assert result["guild_rank_source"] == source
        decision = json.loads(result["wow_rank_decision"])
        assert decision["reason"] == reason
        assert decision["outcome"] == "held"


async def test_incomplete_stale_and_conflicting_rosters_leave_membership_intact(
    guild_db,
):
    observed = character("Fixturemain", 8001, 3)
    now = datetime.now(timezone.utc)
    async with guild_db.acquire() as conn:
        ranks = await seed_ranks(conn)
    await ingest(guild_db, [observed], when=now - timedelta(minutes=2))
    async with guild_db.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT id, wow_rank_observation FROM guild_identity.wow_characters WHERE blizzard_character_id = 8001"
        )
        char_id = row["id"]
        assert json.loads(row["wow_rank_observation"])["raw_rank"] == 3
    cases = [
        ([observed], now - timedelta(minutes=2), None, "stale_snapshot"),
        ([observed], now - timedelta(hours=7), None, "stale_snapshot"),
        ([], now - timedelta(minutes=1), "provider_failed", "provider_failed"),
        ([observed], now - timedelta(minutes=3), None, "stale_snapshot"),
        ([character("Fixturemain", 8888, 1)], now, None, "ambiguous_identity"),
    ]
    for characters, when, provider_reason, expected in cases:
        stats, log_id = await ingest(
            guild_db, characters, when=when, hold=provider_reason
        )
        assert stats["rank_held"] == expected
        async with guild_db.acquire() as conn:
            row = await conn.fetchrow(
                "SELECT guild_rank_id, removed_at FROM guild_identity.wow_characters WHERE id = $1",
                char_id,
            )
            assert row["guild_rank_id"] == ranks[2]
            assert row["removed_at"] is None
            assert (
                await conn.fetchval(
                    "SELECT rank_reason FROM guild_identity.sync_log WHERE id = $1",
                    log_id,
                )
                == expected
            )


async def test_explicit_officer_rank_edit_records_manual_override(db_session):
    from sv_common.db.models import GuildRank, Player
    from sv_common.identity.members import update_player

    member = GuildRank(name="Override fixture member", level=2)
    veteran = GuildRank(name="Override fixture veteran", level=3)
    db_session.add_all([member, veteran])
    await db_session.flush()
    player = Player(
        display_name="Override fixture",
        guild_rank_id=member.id,
        guild_rank_source="wow_character",
    )
    db_session.add(player)
    await db_session.flush()

    renamed = await update_player(
        db_session, player.id, guild_rank_id=member.id, display_name="Renamed fixture"
    )
    assert renamed.guild_rank_source == "wow_character"
    ranked = await update_player(db_session, player.id, guild_rank_id=veteran.id)
    assert ranked.guild_rank_source == "admin_override"


@pytest.mark.parametrize(
    ("seen_minutes", "reason", "proposed_level"),
    [(5, "continuity_review", 5), (30, "no_current_rank", None)],
)
async def test_verified_absence_records_discord_continuity_without_changing_access(
    guild_db, seen_minutes, reason, proposed_level
):
    departed = character("Fixturedeparted", 9001, 3)
    current = character("Fixtureunrelated", 9002, 3)
    now = datetime.now(timezone.utc)
    async with guild_db.acquire() as conn:
        ranks = await seed_ranks(conn)
        player = await create_player(conn, ranks[2])
        discord_row = await conn.fetchval(
            """
            INSERT INTO guild_identity.discord_users (
                discord_id, username, is_present, all_guild_roles, last_sync
            ) VALUES ('synthetic-168', 'fixture', TRUE, ARRAY['Member', 'GM'], $1)
            RETURNING id
            """,
            now - timedelta(minutes=seen_minutes),
        )
        await conn.execute(
            "UPDATE guild_identity.players SET discord_user_id = $2 WHERE id = $1",
            player,
            discord_row,
        )
        await link(conn, player, await add_character(conn, departed, ranks[2]))

    await ingest(guild_db, [current], when=now)
    async with guild_db.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT guild_rank_id, wow_rank_decision FROM guild_identity.players WHERE id = $1",
            player,
        )
        decision = json.loads(row["wow_rank_decision"])
        assert decision["reason"] == reason
        assert decision["candidate_rank_id"] == ranks.get(proposed_level)
        assert decision["effective_rank_id"] == row["guild_rank_id"] == ranks[2]


@pytest.mark.parametrize("person_level", [1, 2, 3, 4, 5])
async def test_discrepancy_evidence_covers_each_website_rank(guild_db, person_level):
    website_level = 3 if person_level == 2 else 2
    roster = [
        character(f"Fixturetoon{level}", 9000 + level, 5 - level)
        for level in range(1, person_level + 1)
    ]
    async with guild_db.acquire() as conn:
        ranks = await seed_ranks(conn)
        player = await create_player(conn, ranks[website_level])
        for observed in roster:
            await link(
                conn, player, await add_character(conn, observed, ranks[website_level])
            )

    await ingest(guild_db, roster)
    async with guild_db.acquire() as conn:
        row = await conn.fetchrow(
            "SELECT wow_rank_decision FROM guild_identity.players WHERE id = $1",
            player,
        )
        decision = json.loads(row["wow_rank_decision"])
        assert decision["candidate_rank_id"] == ranks[person_level]
        assert decision["previous_rank_id"] == ranks[website_level]
        if person_level < 4:
            assert decision["effective_rank_id"] == ranks[person_level]
            assert decision["outcome"] == "applied"
        else:
            assert decision["effective_rank_id"] == ranks[website_level]
            assert decision["reason"] == "privileged_review"

        rows = await conn.fetch(
            """
            SELECT wc.id, wc.guild_rank_id, wc.wow_rank_observation
            FROM guild_identity.player_characters pc
            JOIN guild_identity.wow_characters wc ON wc.id = pc.character_id
            WHERE pc.player_id = $1 ORDER BY wc.blizzard_character_id
            """,
            player,
        )
        assert decision["winning_character_id"] == rows[-1]["id"]
        assert [row["guild_rank_id"] for row in rows] == [
            ranks[level] for level in range(1, person_level + 1)
        ]
        assert [
            json.loads(row["wow_rank_observation"])["raw_rank"] for row in rows
        ] == [5 - level for level in range(1, person_level + 1)]

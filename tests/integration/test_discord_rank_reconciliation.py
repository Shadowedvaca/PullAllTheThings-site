import json
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from unittest.mock import AsyncMock

import discord
import pytest

from sv_common.guild_sync.discord_rank_reconciliation import (
    reconcile_discord_rank,
    report_discord_ranks,
)
from sv_common.guild_sync.mitigations import mitigate_orphan_discord
from sv_common.guild_sync.onboarding.provisioner import AutoProvisioner
from tests.integration.test_retail_rank_provenance import (
    GUILD,
    add_character,
    character,
    create_player,
    ingest,
    link,
    seed_ranks,
)


@dataclass(frozen=True)
class Role:
    id: int
    name: str
    assignable: bool = True

    def is_assignable(self):
        return self.assignable


class FakeGuild:
    id = 100

    def __init__(self, held):
        self.roles = [
            Role(101, "Initiate"),
            Role(102, "Member"),
            Role(103, "Veteran"),
            Role(104, "Officer"),
            Role(105, "GM"),
            Role(106, "Raider"),
        ]
        self.held = set(held) | {"Raider"}
        self.events = []
        self.fail_operation = None
        self.fail_verification = False

    async def fetch_member(self, member_id):
        assert member_id == 200
        if self.fail_verification and self.events:
            raise TimeoutError()
        return FakeMember(self)

    def get_guild(self, guild_id):
        assert guild_id == self.id
        return self


class FakeMember:
    id = 200
    bot = False

    def __init__(self, guild):
        self.guild = guild
        self.roles = [role for role in guild.roles if role.name in guild.held]

    async def add_roles(self, role, *, reason):
        self.guild.events.append(("add", role.name))
        if self.guild.fail_operation == "add":
            raise discord.Forbidden(
                type("Response", (), {"status": 403, "reason": "Forbidden"})(), ""
            )
        self.guild.held.add(role.name)

    async def remove_roles(self, role, *, reason):
        self.guild.events.append(("remove", role.name))
        if self.guild.fail_operation == "remove":
            raise TimeoutError()
        self.guild.held.remove(role.name)


async def seed_case(
    pool,
    *,
    held=("Member",),
    raw_rank=1,
    stale=False,
    source="wow_character",
    guild_key=GUILD,
):
    guild = FakeGuild(held)
    main = character("Eldermain", 8101, raw_rank)
    alt = character("Formeralt", 8102, 1)
    currently_in_guild = (
        [main] if guild_key == GUILD else [main, character("Foreveralt", 8103, 3)]
    )
    now = datetime.now(timezone.utc)
    async with pool.acquire() as conn:
        ids = await seed_ranks(conn)
        await conn.execute(
            "UPDATE common.guild_ranks SET discord_role_id = (100 + level)::text"
        )
        player = await create_player(conn, ids[2], source=source)
        discord_row = await conn.fetchval(
            """
            INSERT INTO guild_identity.discord_users (discord_id, username, is_present, last_sync, all_guild_roles)
            VALUES ('200', 'example', TRUE, $1, $2) RETURNING id
            """,
            now,
            list(held),
        )
        await conn.execute(
            "UPDATE guild_identity.players SET discord_user_id = $1 WHERE id = $2",
            discord_row,
            player,
        )
        await link(conn, player, await add_character(conn, main, ids[2]))
        await link(conn, player, await add_character(conn, alt, ids[4]))
        if guild_key != GUILD:
            await link(
                conn, player, await add_character(conn, currently_in_guild[1], ids[2])
            )
    await ingest(pool, currently_in_guild, when=now, guild=guild_key)
    if stale:
        async with pool.acquire() as conn:
            await conn.execute(
                "UPDATE guild_identity.sync_log SET rank_observed_at = $1 WHERE rank_guild = $2",
                now - timedelta(hours=7),
                guild_key,
            )
    return guild, player


@pytest.mark.parametrize(
    ("held", "raw_rank", "stale", "source", "expected"),
    [
        (("Member",), 1, False, "wow_character", "proposed"),
        (("Officer",), 3, False, "wow_character", "proposed"),
        (("Member",), 2, False, "wow_character", "proposed"),
        (("Member",), 3, False, "wow_character", "matched"),
        (("Member",), 1, True, "wow_character", "stale_snapshot"),
        (("Member",), 1, False, "admin_override", "manual_override"),
        (("Member", "Officer"), 1, False, "wow_character", "role_review"),
        (("GM",), 2, False, "wow_character", "role_review"),
        (("Member",), 0, False, "wow_character", "role_review"),
        ((), 3, False, "wow_character", "role_review"),
        (("Member",), 9, False, "wow_character", "unresolved_source"),
    ],
)
async def test_report_only_matches_expected_policy(
    guild_db, held, raw_rank, stale, source, expected
):
    guild, player = await seed_case(
        guild_db, held=held, raw_rank=raw_rank, stale=stale, source=source
    )
    assert await report_discord_ranks(
        guild_db, guild, GUILD, configured_guild_id="100"
    ) == {expected: 1}
    assert guild.events == []
    assert guild.held == set(held) | {"Raider"}
    async with guild_db.acquire() as conn:
        assert not await conn.fetchval(
            "SELECT count(*) FROM guild_identity.player_action_log WHERE player_id = $1",
            player,
        )


@pytest.mark.parametrize(
    ("variant", "expected"),
    [
        ("wrong_discord_guild", "wrong_discord_guild"),
        ("wrong_wow_guild", "unaccepted_roster"),
        ("wrong_alt_guild", "stale_character"),
        ("missing_role_id", "role_mapping_review"),
        ("managed_role", "role_mapping_review"),
        ("stale_discord", "stale_discord"),
        ("conflicting_mapping", "unmapped_or_conflicting_rank"),
        ("provider_failed", "unaccepted_roster"),
    ],
)
async def test_report_only_holds_unusable_evidence(guild_db, variant, expected):
    guild, player = await seed_case(guild_db)
    guild_id, guild_key = "100", GUILD
    async with guild_db.acquire() as conn:
        if variant == "wrong_discord_guild":
            guild_id = "999"
        elif variant == "wrong_wow_guild":
            guild_key = "retail:eu:synthetic:another-guild"
        elif variant == "wrong_alt_guild":
            await conn.execute(
                """
                UPDATE guild_identity.wow_characters
                SET in_guild = TRUE, removed_at = NULL, wow_rank_observation = '{"guild": "archive"}'
                WHERE character_name = 'Formeralt'
                """,
            )
        elif variant == "missing_role_id":
            await conn.execute(
                "UPDATE common.guild_ranks SET discord_role_id = NULL WHERE name = 'Officer'"
            )
        elif variant == "managed_role":
            guild.roles[3] = Role(104, "Officer", assignable=False)
        elif variant == "stale_discord":
            await conn.execute(
                "UPDATE guild_identity.discord_users SET last_sync = clock_timestamp() - interval '1 hour'"
            )
        elif variant == "conflicting_mapping":
            await conn.execute(
                """
                INSERT INTO common.rank_wow_mapping (wow_rank_index, guild_rank_id)
                SELECT 1, id FROM common.guild_ranks WHERE name = 'Member'
                """,
            )
        elif variant == "provider_failed":
            await conn.execute(
                "UPDATE guild_identity.sync_log SET rank_status = 'held', rank_reason = 'provider_failed'"
            )
    assert await report_discord_ranks(
        guild_db, guild, guild_key, configured_guild_id=guild_id
    ) == {expected: 1}
    assert guild.events == []


async def test_report_only_scopes_resolved_forever_officer_and_member_alt(guild_db):
    forever = "forever:synthetic:fixture"
    guild, player = await seed_case(guild_db, guild_key=forever)
    assert await report_discord_ranks(
        guild_db, guild, forever, configured_guild_id="100"
    ) == {"proposed": 1}
    async with guild_db.acquire() as conn:
        assert (
            await conn.fetchval(
                "SELECT wow_rank_observation->>'mapped_rank' FROM guild_identity.wow_characters WHERE character_name = 'Foreveralt'"
            )
            == "Member"
        )
        assert (
            await conn.fetchval(
                "SELECT wow_rank_decision->>'reason' FROM guild_identity.players WHERE id = $1",
                player,
            )
            == "privileged_review"
        )


async def test_report_only_holds_discord_continuity_after_confirmed_absence(guild_db):
    guild, player = await seed_case(guild_db, held=("Member", "Veteran"))
    await ingest(guild_db, [character("Differentplayer", 8199, 3)])
    assert await report_discord_ranks(
        guild_db, guild, GUILD, configured_guild_id="100"
    ) == {"continuity_review": 1}
    async with guild_db.acquire() as conn:
        roles = await conn.fetchrow(
            """
            SELECT r.name, p.wow_rank_decision->>'source' AS source
            FROM guild_identity.players p JOIN common.guild_ranks r
                ON r.id = (p.wow_rank_decision->>'candidate_rank_id')::integer
            WHERE p.id = $1
            """,
            player,
        )
    assert dict(roles) == {"name": "Veteran", "source": "discord_continuity"}
    assert guild.events == []


@pytest.mark.parametrize(
    ("held", "raw_rank", "target"),
    [("Member", 1, "Officer"), ("Officer", 3, "Member"), ("Member", 2, "Veteran")],
)
async def test_verified_swap_preserves_unrelated_roles_and_retries(
    guild_db, held, raw_rank, target
):
    guild, player = await seed_case(guild_db, held=(held,), raw_rank=raw_rank)
    assert (
        await reconcile_discord_rank(
            guild_db, guild, GUILD, player, configured_guild_id="100"
        )
        == "verified"
    )
    assert guild.held == {target, "Raider"}
    assert (
        await reconcile_discord_rank(
            guild_db, guild, GUILD, player, configured_guild_id="100"
        )
        == "matched"
    )
    assert guild.events == [("add", target), ("remove", held)]
    async with guild_db.acquire() as conn:
        details = json.loads(
            await conn.fetchval(
                "SELECT details FROM guild_identity.player_action_log WHERE player_id = $1 AND action = 'rank_discord_reconciliation'",
                player,
            )
        )
        assert details["verified"] is True
        assert details["after"]["discord"] == [target]
        # Officer promotion and demotion in Discord do not authorize privileged website changes.
        assert await conn.fetchval(
            """
            SELECT r.name FROM guild_identity.players p
            JOIN common.guild_ranks r ON r.id = p.guild_rank_id WHERE p.id = $1
            """,
            player,
        ) == ("Veteran" if target == "Veteran" else "Member")


@pytest.mark.parametrize(
    ("failed", "verifiable", "after"),
    [
        ("add", True, ["Member"]),
        ("remove", True, ["Officer", "Member"]),
        (None, False, None),
    ],
)
async def test_failed_swap_records_observed_roles_and_stops_partial_retry(
    guild_db, failed, verifiable, after
):
    guild, player = await seed_case(guild_db)
    guild.fail_operation = failed
    guild.fail_verification = not verifiable
    assert (
        await reconcile_discord_rank(
            guild_db, guild, GUILD, player, configured_guild_id="100"
        )
        == "write_needs_review"
    )
    async with guild_db.acquire() as conn:
        details = json.loads(
            await conn.fetchval(
                "SELECT details FROM guild_identity.player_action_log WHERE player_id = $1 AND action = 'rank_discord_reconciliation'",
                player,
            )
        )
    assert details["verified"] is False
    assert details["after"] == {"discord": after, "observed": verifiable}
    if failed == "remove":
        assert (
            await reconcile_discord_rank(
                guild_db, guild, GUILD, player, configured_guild_id="100"
            )
            == "changed_since_observation"
        )
        assert guild.events == [("add", "Officer"), ("remove", "Member")]
    assert "Raider" in guild.held


async def test_manual_correction_survives_addon_import_and_later_discord_observation(
    guild_db,
):
    from sv_common.guild_sync.db_sync import sync_addon_data
    from sv_common.guild_sync.discord_sync import on_member_update

    guild, player = await seed_case(guild_db, held=("Officer",), raw_rank=3)
    await sync_addon_data(
        guild_db, [{"name": "Eldermain", "rank": 1, "guild_note": "fixture"}]
    )
    before = FakeMember(guild)
    guild.held = {"Member", "Raider"}
    before.nick = None
    after = FakeMember(guild)
    after.nick = None
    after.name = "example"
    after.display_name = "Example"
    await on_member_update(guild_db, before, after)
    assert await report_discord_ranks(
        guild_db, guild, GUILD, configured_guild_id="100"
    ) == {"matched": 1}
    assert (
        await reconcile_discord_rank(
            guild_db, guild, GUILD, player, configured_guild_id="100"
        )
        == "matched"
    )
    assert guild.events == []


async def test_legacy_onboarding_keeps_invites_without_granting_stored_rank(guild_db):
    guild, player = await seed_case(guild_db, held=(), raw_rank=1)
    bot = type("Bot", (), {"guilds": [guild]})()
    provisioner = AutoProvisioner(guild_db, bot)
    provisioner._send_invite_dm = AsyncMock()
    result = await provisioner.provision_player(player)
    assert result["characters_linked"] == 2
    assert result["discord_role_assigned"] is False
    assert result["invite_code"]
    provisioner._send_invite_dm.assert_awaited_once()
    assert guild.events == []


@pytest.mark.parametrize(("level", "expected"), [(2, "Member"), (4, None)])
async def test_orphan_repair_holds_privileged_website_access(guild_db, level, expected):
    async with guild_db.acquire() as conn:
        rank_ids = await seed_ranks(conn)
        char_id = await add_character(
            conn, character("Linkfixture", 8300, 5 - level), rank_ids[level]
        )
        await conn.execute(
            "UPDATE guild_identity.wow_characters SET guild_note = 'linkfixture' WHERE id = $1",
            char_id,
        )
        discord_id = await conn.fetchval(
            """
            INSERT INTO guild_identity.discord_users (discord_id, username, is_present)
            VALUES ('366011', 'linkfixture', TRUE) RETURNING id
            """
        )
        issue_id = await conn.fetchval(
            """
            INSERT INTO guild_identity.audit_issues
                (issue_type, discord_member_id, summary, issue_hash)
            VALUES ('orphan_discord', $1, 'Synthetic orphan', 'orphan-fixture')
            RETURNING id
            """,
            discord_id,
        )
    assert await mitigate_orphan_discord(
        guild_db, {"id": issue_id, "discord_member_id": discord_id}
    )
    async with guild_db.acquire() as conn:
        player = await conn.fetchrow(
            """
            SELECT r.name FROM guild_identity.players p
            LEFT JOIN common.guild_ranks r ON r.id = p.guild_rank_id
            WHERE p.discord_user_id = $1
            """,
            discord_id,
        )
    assert player is not None
    assert player["name"] == expected

"""Exercise the scoped Blizzard identity data contract in PostgreSQL."""

import asyncpg
import pytest
import pytest_asyncio


@pytest_asyncio.fixture
async def scope_db(guild_sync_pool):
    async with guild_sync_pool.acquire() as conn:
        transaction = conn.transaction()
        await transaction.start()
        try:
            yield conn
        finally:
            await transaction.rollback()


async def add_character(conn, game, source, *, ruleset=None, realm=None, surname=None):
    display = "Trog" if surname is None else f"Trog {surname}"
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.scoped_characters
            (game, region, ruleset, realm_slug, source_key, name, surname,
             character_name, blizzard_character_id)
        VALUES ($1, 'us', $2, $3, $4, 'Trog', $5, $6, 42)
        RETURNING id
        """,
        game,
        ruleset,
        realm,
        source,
        surname,
        display,
    )


@pytest.mark.asyncio
async def test_blizzard_names_and_ids_are_scoped(scope_db):
    retail = await add_character(scope_db, "retail", "retail-42", realm="senjin")
    forever = await add_character(
        scope_db, "forever", "forever-42", ruleset="pve", surname="Totem"
    )
    different_ruleset = await add_character(
        scope_db, "forever", "forever-42", ruleset="pvp", surname="Totem"
    )
    other_realm = await add_character(scope_db, "retail", "other-42", realm="illidan")
    classic = await add_character(scope_db, "classic", "classic-42", realm="era")
    assert len({retail, forever, different_ruleset, other_realm, classic}) == 5

    rows = await scope_db.fetch(
        """
        SELECT id, name, surname, character_name, ruleset, realm_slug
        FROM guild_identity.scoped_characters WHERE id = ANY($1::int[])
        """,
        [retail, forever],
    )
    by_id = {row["id"]: tuple(row)[1:] for row in rows}
    assert by_id[retail] == ("Trog", None, "Trog", None, "senjin")
    assert by_id[forever] == ("Trog", "Totem", "Trog Totem", "pve", None)

    with pytest.raises(asyncpg.UniqueViolationError) as exc:
        async with scope_db.transaction():
            await add_character(scope_db, "retail", "duplicate-42", realm="senjin")
    assert exc.value.constraint_name == "uq_scoped_character_blizzard_id"

    with pytest.raises(asyncpg.CheckViolationError) as exc:
        async with scope_db.transaction():
            await add_character(scope_db, "unknown", "bad-game")
    assert exc.value.constraint_name == "ck_scoped_character_game"

    with pytest.raises(asyncpg.CheckViolationError) as exc:
        async with scope_db.transaction():
            await scope_db.execute(
                "UPDATE guild_identity.scoped_characters SET character_name = name WHERE id = $1",
                forever,
            )
    assert exc.value.constraint_name == "ck_scoped_character_blizzard_fields"


@pytest.mark.asyncio
async def test_roster_rank_and_account_evidence_preserve_historical_notes(scope_db):
    character = await add_character(
        scope_db, "forever", "forever-42", ruleset="pve", surname="Totem"
    )
    guild = await scope_db.fetchval(
        """
        INSERT INTO guild_identity.guild_scopes
            (scope_key, game, region, ruleset, guild_name)
        VALUES ('model-test-guild', 'forever', 'us', 'pve', 'Fixture Guild')
        RETURNING id
        """
    )
    await scope_db.execute(
        """
        INSERT INTO guild_identity.guild_memberships (guild_id, character_id, public_note)
        VALUES ($1, $2, 'historical note')
        """,
        guild,
        character,
    )
    with pytest.raises(asyncpg.CheckViolationError):
        async with scope_db.transaction():
            await scope_db.execute(
                "UPDATE guild_identity.guild_memberships SET roster_rank = 0 WHERE guild_id = $1",
                guild,
            )
    await scope_db.execute(
        """
        UPDATE guild_identity.guild_memberships SET roster_rank = 0, rank_observed_at = now()
        WHERE guild_id = $1 AND character_id = $2
        """,
        guild,
        character,
    )
    player = await scope_db.fetchval(
        "INSERT INTO guild_identity.players (display_name) VALUES ('Fixture') RETURNING id"
    )
    account = await scope_db.fetchval(
        """
        INSERT INTO guild_identity.battlenet_accounts
            (player_id, bnet_id, battletag, access_token_encrypted)
        VALUES ($1, 'fixture-bnet-model', 'Synthetic#1', 'fixture-token') RETURNING id
        """,
        player,
    )
    await scope_db.execute(
        """
        INSERT INTO guild_identity.scoped_character_ownership
            (character_id, battlenet_account_id, verified_at)
        VALUES ($1, $2, now())
        """,
        character,
        account,
    )
    await scope_db.execute(
        "DELETE FROM guild_identity.battlenet_accounts WHERE id = $1", account
    )
    assert not await scope_db.fetchval(
        "SELECT EXISTS (SELECT FROM guild_identity.scoped_character_ownership WHERE character_id = $1)",
        character,
    )
    member = await scope_db.fetchrow(
        """
        SELECT roster_rank, rank_observed_at, public_note
        FROM guild_identity.guild_memberships WHERE guild_id = $1 AND character_id = $2
        """,
        guild,
        character,
    )
    assert member["roster_rank"] == 0
    assert member["rank_observed_at"] is not None
    assert member["public_note"] == "historical note"

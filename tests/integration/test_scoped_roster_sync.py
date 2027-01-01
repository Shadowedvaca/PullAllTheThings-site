"""Exercise the new roster and ownership imports against real PostgreSQL."""

from contextlib import asynccontextmanager

import httpx
import pytest
import pytest_asyncio
from cryptography.fernet import Fernet

from sv_common.crypto import encrypt_bnet_token
from sv_common.guild_sync import scoped_ownership, scoped_rosters
from sv_common.guild_sync.scoped_rosters import (
    refresh_scoped_rosters,
    roster_diagnostics,
    roster_members,
)


class FixturePool:
    def __init__(self, conn):
        self.conn = conn

    @asynccontextmanager
    async def acquire(self):
        yield self.conn

    async def fetch(self, *args):
        return await self.conn.fetch(*args)

    async def execute(self, *args):
        return await self.conn.execute(*args)


@pytest_asyncio.fixture
async def scoped_db(guild_sync_pool):
    async with guild_sync_pool.acquire() as conn:
        transaction = conn.transaction()
        await transaction.start()
        try:
            await conn.execute(
                """
                INSERT INTO guild_identity.guild_scopes
                    (scope_key, game, region, ruleset, guild_name, realm_slug)
                VALUES ('test-scope-retail','retail','us','live','Test Retail','senjin'),
                       ('test-scope-forever','forever','us','pve','Test Forever',NULL),
                       ('test-scope-pvp','forever','us','pvp','Test Forever',NULL)
                """
            )
            yield FixturePool(conn)
        finally:
            await transaction.rollback()


def retail_char(id_, *, realm="senjin", name="Fixture"):
    return {"id": id_, "name": name, "realm": {"slug": realm}, "level": 2}


def forever_char(id_, *, ruleset="Normal", name="Fixture"):
    return {
        "id": id_,
        "name": name,
        "surname": "Totem",
        "level": 3,
        "ruleset": {"name": ruleset},
    }


@pytest.fixture
def provider(monkeypatch):
    state = {
        "retail": [retail_char(501), retail_char(502, realm="illidan", name="Other")],
        "forever": [forever_char(501), forever_char(503, name="Unowned")],
        "retail_claims": [
            retail_char(501),
            retail_char(502, realm="senjin", name="Other"),
        ],
        "forever_claims": [forever_char(501), forever_char(503, ruleset="PvP")],
        "profile_error": False,
        "roster_delta": 0,
    }

    def respond(request):
        if request.url.host == "oauth.battle.net":
            assert request.method == "POST"
            return httpx.Response(200, json={"access_token": "app-fixture"})
        namespace = request.url.params.get("namespace")
        assert namespace in {"profile-us", "profile-forever-us"}
        game = "retail" if namespace == "profile-us" else "forever"
        if request.url.path == "/profile/user/wow":
            assert request.headers["Authorization"].startswith("Bearer owner-fixture")
            if game == "forever" and state["profile_error"]:
                return httpx.Response(503)
            return httpx.Response(
                200, json={"wow_accounts": [{"characters": state[f"{game}_claims"]}]}
            )

        assert request.headers["Authorization"] == "Bearer app-fixture"
        path = (
            "/data/wow/guild/senjin/test-retail"
            if game == "retail"
            else "/data/wow/guild/test-forever"
        )
        guild = {"id": 17, "slug": path.split("/")[-1]}
        if game == "retail":
            guild["realm"] = {"slug": "senjin"}
        if request.url.path == path:
            return httpx.Response(
                200,
                json={
                    **guild,
                    "member_count": len(state[game]) + state["roster_delta"],
                    "ruleset": {"name": "Normal"},
                },
            )
        assert request.url.path == f"{path}/roster"
        return httpx.Response(
            200,
            json={
                "guild": guild,
                "members": [
                    {"character": character, "rank": i}
                    for i, character in enumerate(state[game])
                ],
            },
        )

    client = httpx.AsyncClient
    monkeypatch.setattr(
        scoped_rosters.httpx,
        "AsyncClient",
        lambda **kwargs: client(**kwargs, transport=httpx.MockTransport(respond)),
    )
    return state


@pytest.mark.asyncio
async def test_full_roster_keeps_low_levels_and_holds_bad_snapshots(
    scoped_db, provider
):
    results = await refresh_scoped_rosters(scoped_db, "app", "secret")
    assert [(r["scope_key"], r["status"]) for r in results] == [
        ("test-scope-retail", "accepted"),
        ("test-scope-forever", "accepted"),
        ("test-scope-pvp", "held"),
    ]
    assert results[-1]["reason"] == "ruleset_mismatch"
    assert {
        row["character_name"]
        for row in await roster_members(scoped_db, "test-scope-forever")
    } == {
        "Fixture Totem",
        "Unowned Totem",
    }
    assert {
        row["realm_slug"]
        for row in await roster_members(scoped_db, "test-scope-retail")
    } == {
        "senjin",
        "illidan",
    }
    assert await roster_members(scoped_db, "test-scope-pvp") == []
    prior = await roster_members(scoped_db, "test-scope-forever")

    provider["forever"] = [forever_char(501, name="Renamed")]
    provider["roster_delta"] = 1
    [held] = await refresh_scoped_rosters(
        scoped_db, "app", "secret", scope_key="test-scope-forever"
    )
    assert held["reason"] == "incomplete_roster"
    assert await roster_members(scoped_db, "test-scope-forever") == prior
    [snapshot] = await roster_diagnostics(scoped_db, "test-scope-forever")
    assert (snapshot["status"], snapshot["members"]) == ("held", 2)
    provider["roster_delta"] = 0
    [accepted] = await refresh_scoped_rosters(
        scoped_db, "app", "secret", scope_key="test-scope-forever"
    )
    assert accepted["removed"] == 1
    scope = await scoped_db.conn.fetchrow(
        """
        SELECT id, scope_key, game, region, ruleset, guild_name, realm_slug
        FROM guild_identity.guild_scopes WHERE scope_key='test-scope-forever'
        """
    )
    with pytest.raises(scoped_rosters.RosterHeld, match="stale_snapshot"):
        await scoped_rosters._write_roster(
            scoped_db,
            scoped_rosters.GuildScope(**dict(scope)),
            accepted["observed_at"],
            [],
        )
    assert [
        r["character_name"]
        for r in await roster_members(scoped_db, "test-scope-forever")
    ] == [
        "Renamed Totem",
    ]
    assert len(await roster_members(scoped_db, "test-scope-retail")) == 2

    [held] = await refresh_scoped_rosters(
        scoped_db, "", "", scope_key="test-scope-retail"
    )
    assert held["reason"] == "blizzard_auth_unavailable"
    assert (
        await refresh_scoped_rosters(scoped_db, "app", "secret", scope_key="unknown")
        == []
    )


async def add_account(conn, token):
    player = await conn.fetchval(
        """INSERT INTO guild_identity.players (display_name) VALUES ($1) RETURNING id""",
        token,
    )
    await conn.execute(
        """
        INSERT INTO guild_identity.battlenet_accounts
            (player_id,bnet_id,battletag,access_token_encrypted)
        VALUES ($1,$2,$2,$3)
        """,
        player,
        token,
        encrypt_bnet_token(token),
    )
    return player


@pytest.mark.asyncio
async def test_oauth_uses_stable_ids_and_holds_disputes(
    scoped_db, provider, monkeypatch
):
    monkeypatch.setenv("BNET_TOKEN_ENCRYPTION_KEY", Fernet.generate_key().decode())
    player = await add_account(scoped_db.conn, "owner-fixture")
    assert (
        await scoped_ownership.sync_scoped_ownership(scoped_db, player, "owner-fixture")
        == []
    )
    await refresh_scoped_rosters(scoped_db, "app", "secret")
    wrong = await scoped_ownership.sync_scoped_ownership(scoped_db, player, "old-token")
    assert wrong == [{"status": "held", "reason": "account_changed"}]

    stats = await scoped_ownership.sync_scoped_ownership(
        scoped_db, player, "owner-fixture"
    )
    assert [(row["game"], row["verified"]) for row in stats] == [
        ("forever", 1),
        ("retail", 1),
    ]
    members = await roster_members(scoped_db, "test-scope-retail")
    assert {row["realm_slug"]: row["ownership"] for row in members} == {
        "senjin": "verified",
        "illidan": "unresolved",
    }
    assert [
        r["ownership"] for r in await roster_members(scoped_db, "test-scope-forever")
    ] == [
        "verified",
        "unresolved",
    ]
    provider["profile_error"] = True
    provider["retail_claims"] = []
    stats = await scoped_ownership.sync_scoped_ownership(
        scoped_db, player, "owner-fixture"
    )
    assert stats[0]["reason"] == "blizzard_http_503"
    assert [
        r["ownership"] for r in await roster_members(scoped_db, "test-scope-forever")
    ] == [
        "verified",
        "unresolved",
    ]
    assert all(
        r["ownership"] == "unresolved"
        for r in await roster_members(scoped_db, "test-scope-retail")
    )

    provider["profile_error"] = False
    second = await add_account(scoped_db.conn, "owner-fixture-2")
    stats = await scoped_ownership.sync_scoped_ownership(
        scoped_db, second, "owner-fixture-2"
    )
    assert stats[0]["conflicts"] == 1
    disputed, _ = await roster_members(scoped_db, "test-scope-forever")
    assert disputed["ownership"] == "disputed"
    assert disputed["player_name"] is None
    [diagnostic] = await roster_diagnostics(scoped_db, "test-scope-forever")
    assert diagnostic["verified"] == 0

    await scoped_db.conn.execute(
        "DELETE FROM guild_identity.battlenet_accounts WHERE player_id=$1", player
    )
    stats = await scoped_ownership.sync_scoped_ownership(
        scoped_db, second, "owner-fixture-2"
    )
    assert stats[0]["verified"] == 1

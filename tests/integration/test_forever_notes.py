"""Verify the scoped Forever upload against PostgreSQL and the website API."""

import asyncio
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from sv_common.guild_sync.api.routes import guild_sync_router

PATH = "/api/guild-sync/addon-upload/v2"
PVE_KEY = "isolated-pve-notes-credential"
PVP_KEY = "isolated-pvp-notes-credential"
CHARACTER = "Player-123-ABC"


def request_body(*notes, **changes):
    body = {
        "scope_key": "fixture-pve",
        "game": "forever",
        "region": "us",
        "ruleset": "pve",
        "guild_name": "Fixture Guild",
        "exported_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
        "roster_source": "client_cache",
        "notes": [{"character_key": key, "public_note": note} for key, note in notes],
    }
    return {**body, **changes}


async def add_guild(conn, key, game, ruleset, token):
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.guild_scopes
            (scope_key, game, region, ruleset, guild_name, notes_key_digest)
        VALUES ($1, $2, 'us', $3, 'Fixture Guild', $4) RETURNING id
        """,
        key,
        game,
        ruleset,
        sha256(token.encode()).hexdigest(),
    )


async def add_character(conn, game, ruleset, character_key=CHARACTER):
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.scoped_characters
            (game, region, ruleset, source_key, character_name, realm_name)
        VALUES ($1, 'us', $2, $3, 'Same Name', 'Fixture Realm') RETURNING id
        """,
        game,
        ruleset,
        character_key,
    )


async def add_member(conn, guild, character, note, *, verified=True, removed=False):
    await conn.execute(
        """
        INSERT INTO guild_identity.guild_memberships
            (guild_id, character_id, verified_at, removed_at, public_note)
        VALUES ($1, $2, CASE WHEN $4 THEN now() END, CASE WHEN $5 THEN now() END, $3)
        """,
        guild,
        character,
        note,
        verified,
        removed,
    )


@pytest_asyncio.fixture
async def site(guild_db):
    async with guild_db.acquire() as conn:
        await conn.execute(
            "TRUNCATE guild_identity.guild_scopes, guild_identity.scoped_characters CASCADE"
        )
        pve = await add_guild(conn, "fixture-pve", "forever", "pve", PVE_KEY)
        pvp = await add_guild(conn, "fixture-pvp", "forever", "pvp", PVP_KEY)
        retail = await add_guild(
            conn, "fixture-retail", "retail", "live", "retail-fixture-key"
        )
        pve_character = await add_character(conn, "forever", "pve")
        pvp_character = await add_character(conn, "forever", "pvp")
        retail_character = await add_character(
            conn, "retail", "live", "Player-123-RETAIL"
        )
        await add_member(conn, pve, pve_character, "old Forever note")
        await add_member(conn, pvp, pvp_character, "PvP note")
        await add_member(conn, retail, retail_character, "scoped Retail note")
        # Even a bad binding supplied by an external setup tool cannot let the
        # adapter write a Retail character's note in a Forever scope.
        await add_member(conn, pve, retail_character, "wrong-scope binding")
        for key, verified, removed in (
            ("Player-123-UNCERTAIN", False, False),
            ("Player-123-REMOVED", True, True),
        ):
            character = await add_character(conn, "forever", "pve", key)
            await add_member(
                conn,
                pve,
                character,
                "keep existing note",
                verified=verified,
                removed=removed,
            )
        await conn.execute(
            """
            INSERT INTO guild_identity.wow_characters
                (character_name, realm_slug, guild_note, officer_note)
            VALUES ('Same Name', 'fixture-realm', 'legacy Retail note', 'legacy officer note')
            """
        )

    app = FastAPI()
    app.include_router(guild_sync_router)
    app.state.guild_sync_pool = guild_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        async with guild_db.acquire() as conn:
            await conn.execute(
                "TRUNCATE guild_identity.guild_scopes, guild_identity.scoped_characters CASCADE"
            )


async def test_completed_forever_note_writes_only_verified_scoped_row(site, guild_db):
    headers = {"X-API-Key": PVE_KEY}
    response = await site.post(
        PATH,
        headers=headers,
        json=request_body(
            (CHARACTER, 'Fresh public note — "quoted"'),
            ("Player-123-RETAIL", "Wrong game"),
            ("Player-123-UNCERTAIN", "Unverified"),
            ("Player-123-REMOVED", "Removed"),
            ("Player-123-MISSING", "Unknown"),
        ),
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed"
    assert result["data"]["received"] == 5
    assert result["data"]["updated"] == 1
    assert result["data"]["unmatched"] == 4
    assert result["data"]["roster_source"] == "client_cache"
    assert result["data"]["replay"] is False
    status = await site.get(PATH + "/fixture-pve/status", headers=headers)
    assert status.json()["data"]["completed_at"] == result["data"]["completed_at"]

    async with guild_db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT g.scope_key, c.source_key, m.public_note
            FROM guild_identity.guild_memberships m
            JOIN guild_identity.guild_scopes g ON g.id = m.guild_id
            JOIN guild_identity.scoped_characters c ON c.id = m.character_id
            """
        )
        legacy = await conn.fetchrow(
            "SELECT guild_note, officer_note FROM guild_identity.wow_characters"
        )
    assert {
        (row["scope_key"], row["source_key"]): row["public_note"] for row in rows
    } == {
        ("fixture-pve", CHARACTER): 'Fresh public note — "quoted"',
        ("fixture-pvp", CHARACTER): "PvP note",
        ("fixture-retail", "Player-123-RETAIL"): "scoped Retail note",
        ("fixture-pve", "Player-123-RETAIL"): "wrong-scope binding",
        ("fixture-pve", "Player-123-UNCERTAIN"): "keep existing note",
        ("fixture-pve", "Player-123-REMOVED"): "keep existing note",
    }
    assert dict(legacy) == {
        "guild_note": "legacy Retail note",
        "officer_note": "legacy officer note",
    }


async def test_completed_response_is_replay_safe_and_old_notes_do_not_win(
    site, guild_db
):
    headers = {"X-API-Key": PVE_KEY}
    export = request_body((CHARACTER, ""))
    pair = await asyncio.gather(
        site.post(PATH, headers=headers, json=export),
        site.post(PATH, headers=headers, json=export),
    )
    results = [response.json()["data"] for response in pair]
    assert results[0]["id"] == results[1]["id"]
    assert {item["replay"] for item in results} == {False, True}
    original_time = datetime.fromisoformat(export["exported_at"])

    old = await site.post(
        PATH,
        headers=headers,
        json=request_body(
            (CHARACTER, "stale"),
            exported_at=(original_time - timedelta(seconds=1)).isoformat(),
        ),
    )
    assert old.json()["data"]["stale"] == 1
    conflict = await site.post(
        PATH,
        headers=headers,
        json=request_body(
            (CHARACTER, "same time, different text"),
            exported_at=export["exported_at"],
        ),
    )
    assert conflict.json()["data"]["conflicting"] == 1
    unchanged = await site.post(
        PATH,
        headers=headers,
        json={
            **export,
            "roster_source": "roster_update",
        },
    )
    assert unchanged.json()["data"]["unchanged"] == 1

    async with guild_db.acquire() as conn:
        assert (
            await conn.fetchval(
                """
            SELECT m.public_note FROM guild_identity.guild_memberships m
            JOIN guild_identity.guild_scopes g ON g.id=m.guild_id
            JOIN guild_identity.scoped_characters c ON c.id=m.character_id
            WHERE g.scope_key='fixture-pve' AND c.source_key=$1
            """,
                CHARACTER,
            )
            == ""
        )


@pytest.mark.parametrize(
    ("headers", "changes", "expected"),
    [
        ({}, {}, 401),
        ({"X-API-Key": PVP_KEY}, {}, 401),
        ({"X-API-Key": PVE_KEY}, {"scope_key": "unknown"}, 401),
        ({"X-API-Key": PVE_KEY}, {"ruleset": "pvp"}, 409),
        ({"X-API-Key": PVE_KEY}, {"region": "eu"}, 409),
        ({"X-API-Key": PVE_KEY}, {"guild_name": "Other guild"}, 409),
        ({"X-API-Key": PVE_KEY}, {"game": "retail"}, 422),
        (
            {"X-API-Key": PVE_KEY},
            {"notes": [{"character_key": CHARACTER, "public_note": "no\0"}]},
            422,
        ),
        ({"X-API-Key": PVE_KEY}, {"exported_at": "2999-01-01T00:00:00Z"}, 422),
        (
            {"X-API-Key": PVE_KEY},
            {
                "notes": [
                    {"character_key": CHARACTER, "public_note": "first"},
                    {"character_key": CHARACTER, "public_note": "second"},
                ]
            },
            422,
        ),
    ],
)
async def test_invalid_uploads_do_not_create_receipts(site, headers, changes, expected):
    response = await site.post(
        PATH, headers=headers, json=request_body((CHARACTER, "example"), **changes)
    )
    assert response.status_code == expected, response.text
    status = await site.get(
        PATH + "/fixture-pve/status", headers={"X-API-Key": PVE_KEY}
    )
    assert status.json()["data"] is None
    denied = await site.get(
        PATH + "/fixture-pve/status", headers={"X-API-Key": PVP_KEY}
    )
    assert denied.status_code == 401

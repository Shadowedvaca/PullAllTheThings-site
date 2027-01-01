"""Exercise Battle.net identity reconciliation against PostgreSQL constraints."""

from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import httpx
import pytest

from sv_common.guild_sync.bnet_character_sync import sync_bnet_characters


@pytest.mark.asyncio
async def test_retail_oauth_preserves_identity_on_rename_and_skips_conflicting_names(
    guild_db, monkeypatch
):
    def profile_character(name, identifier):
        return {
            "id": identifier,
            "name": name,
            "level": 80,
            "realm": {"slug": "senjin"},
        }

    response = httpx.Response(
        200,
        request=httpx.Request("GET", "https://us.api.blizzard.com/profile/user/wow"),
        json={
            "wow_accounts": [
                {
                    "characters": [
                        profile_character("OAuthCurrentName", 700000001),
                        profile_character("OAuthOccupiedName", 700000002),
                        profile_character("OAuthOccupiedName", 700000004),
                    ]
                }
            ]
        },
    )

    @asynccontextmanager
    async def client(**_kwargs):
        yield SimpleNamespace(get=AsyncMock(return_value=response))

    monkeypatch.setattr(
        "sv_common.guild_sync.bnet_character_sync.httpx.AsyncClient", client
    )
    async with guild_db.acquire() as conn:
        transaction = conn.transaction()
        await transaction.start()

        @asynccontextmanager
        async def acquire():
            yield conn

        try:
            player = await conn.fetchval(
                "INSERT INTO guild_identity.players(display_name) VALUES ($1) RETURNING id",
                "OAuth Identity Fixture",
            )
            await conn.execute(
                """
                INSERT INTO guild_identity.wow_characters
                    (character_name, realm_slug, blizzard_character_id, in_guild, guild_note)
                VALUES ('OAuthOldName', 'senjin', 700000001, TRUE, 'fixture history'),
                       ('OAuthOtherOld', 'senjin', 700000002, FALSE, NULL),
                       ('OAuthOccupiedName', 'senjin', 700000003, FALSE, NULL)
                """
            )
            original_id = await conn.fetchval(
                "SELECT id FROM guild_identity.wow_characters WHERE blizzard_character_id=700000001"
            )
            stats = await sync_bnet_characters(
                SimpleNamespace(acquire=acquire), player, "fixture"
            )
            assert stats == {"linked": 1, "new_characters": 0, "skipped": 2}
            existing = await conn.fetchrow(
                "SELECT character_name, in_guild, guild_note FROM guild_identity.wow_characters WHERE id=$1",
                original_id,
            )
            assert tuple(existing) == ("OAuthCurrentName", True, "fixture history")
            assert (
                await conn.fetchval(
                    "SELECT character_name FROM guild_identity.character_name_history WHERE wow_character_id=$1",
                    original_id,
                )
                == "OAuthOldName"
            )
            assert (
                await conn.fetchval(
                    "SELECT character_id FROM guild_identity.player_characters WHERE player_id=$1",
                    player,
                )
                == original_id
            )
            untouched = await conn.fetch(
                "SELECT blizzard_character_id, character_name FROM guild_identity.wow_characters "
                "WHERE blizzard_character_id BETWEEN 700000002 AND 700000004 ORDER BY blizzard_character_id"
            )
            assert [tuple(row) for row in untouched] == [
                (700000002, "OAuthOtherOld"),
                (700000003, "OAuthOccupiedName"),
            ]
        finally:
            await transaction.rollback()

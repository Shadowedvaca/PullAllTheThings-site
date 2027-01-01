"""Verify ownership from linked Battle.net profiles, independently of guild rank."""

import asyncio
import json
from datetime import UTC, datetime
from secrets import compare_digest

import httpx

from sv_common.crypto import decrypt_bnet_token

from .scoped_rosters import (
    SUPPORTED_REGIONS,
    character_realm_slug,
    forever_ruleset,
    provider_id,
)


def profile_identities(game: str, payload) -> list[dict]:
    accounts = payload.get("wow_accounts") if isinstance(payload, dict) else None
    if not isinstance(accounts, list):
        raise ValueError("invalid_profile")
    keys = set()
    for account in accounts:
        characters = account.get("characters") if isinstance(account, dict) else None
        if not isinstance(characters, list):
            raise ValueError("invalid_profile")
        for char in characters:
            if not isinstance(char, dict) or not provider_id(char.get("id")):
                raise ValueError("invalid_profile")
            realm = character_realm_slug(char) if game == "retail" else None
            ruleset = None
            if game == "retail" and not realm:
                raise ValueError("invalid_profile")
            if game == "forever":
                ruleset_info = char.get("ruleset")
                if (
                    not isinstance(ruleset_info, dict)
                    or not isinstance(ruleset_info.get("name"), str)
                    or not ruleset_info["name"].strip()
                ):
                    raise ValueError("invalid_profile")
                ruleset = forever_ruleset(ruleset_info)
                if ruleset is None:
                    continue
            keys.add((char["id"], realm, ruleset))
    return [
        {"blizzard_id": id_, "realm_slug": realm, "ruleset": ruleset}
        for id_, realm, ruleset in keys
    ]


async def _fetch_profile(http, token, game, region) -> list[dict]:
    namespace = f"profile-{'forever-' if game == 'forever' else ''}{region}"
    response = await http.get(
        f"https://{region}.api.blizzard.com/profile/user/wow",
        headers={"Authorization": f"Bearer {token}"},
        params={"namespace": namespace, "locale": "en_US"},
    )
    if response.status_code != 200:
        raise ValueError(f"blizzard_http_{response.status_code}")
    return profile_identities(game, response.json())


async def _reconcile(conn, account_id, game, region, identities):
    account_snapshot = datetime.now(UTC)
    matches = await conn.fetch(
        """
        WITH claimed AS (
            SELECT * FROM jsonb_to_recordset($1::jsonb)
                AS k(blizzard_id bigint, realm_slug varchar, ruleset varchar)
        )
        SELECT c.id FROM guild_identity.scoped_characters c JOIN claimed k
          ON c.blizzard_character_id=k.blizzard_id
          AND c.realm_slug IS NOT DISTINCT FROM k.realm_slug
          AND c.ruleset IS NOT DISTINCT FROM k.ruleset
        WHERE c.game=$2 AND c.region=$3 AND EXISTS (
            SELECT 1 FROM guild_identity.guild_memberships m WHERE m.character_id=c.id
                AND m.removed_at IS NULL AND m.rank_observed_at IS NOT NULL
        ) ORDER BY c.id
        """,
        json.dumps(identities),
        game,
        region,
    )
    ids = [row["id"] for row in matches]
    await conn.execute(
        """
        DELETE FROM guild_identity.scoped_character_ownership o
        USING guild_identity.scoped_characters c
        WHERE o.character_id=c.id AND o.battlenet_account_id=$1
          AND c.game=$2 AND c.region=$3 AND NOT (c.id=ANY($4::int[]))
        """,
        account_id,
        game,
        region,
        ids,
    )
    rows = await conn.fetch(
        """
        INSERT INTO guild_identity.scoped_character_ownership
            (character_id, battlenet_account_id, verified_at)
        SELECT id, $2, $3 FROM unnest($1::int[]) AS ids(id) ORDER BY id
        ON CONFLICT (character_id) DO UPDATE SET
            verified_at = CASE
                WHEN scoped_character_ownership.battlenet_account_id=$2
                     AND scoped_character_ownership.conflicted_at IS NULL
                THEN EXCLUDED.verified_at ELSE scoped_character_ownership.verified_at END,
            conflicted_at = CASE
                WHEN scoped_character_ownership.battlenet_account_id<>$2
                THEN COALESCE(scoped_character_ownership.conflicted_at, EXCLUDED.verified_at)
                ELSE scoped_character_ownership.conflicted_at END
        RETURNING conflicted_at
        """,
        ids,
        account_id,
        account_snapshot,
    )
    conflicts = sum(row["conflicted_at"] is not None for row in rows)
    return {
        "game": game,
        "region": region,
        "status": "accepted",
        "verified": len(rows) - conflicts,
        "conflicts": conflicts,
    }


async def sync_scoped_ownership(pool, player_id: int, access_token: str) -> list[dict]:
    """Refresh scoped ownership on the same consent used for the legacy Retail import."""
    async with pool.acquire() as conn, conn.transaction():
        scopes = await conn.fetch(
            """
            SELECT DISTINCT g.game, g.region
            FROM guild_identity.guild_scopes g
            WHERE g.game IN ('retail','forever') AND g.region=ANY($1::text[])
                AND EXISTS (
                    SELECT 1 FROM guild_identity.guild_memberships m
                    WHERE m.guild_id=g.id AND m.rank_observed_at IS NOT NULL
                )
            ORDER BY g.game, g.region
            """,
            sorted(SUPPORTED_REGIONS),
        )
        if not scopes:
            return []
        if not await conn.fetchval(
            "SELECT pg_try_advisory_xact_lock(hashtext('scoped_character_ownership'), $1)",
            player_id,
        ):
            return [{"status": "held", "reason": "refresh_running"}]
        account = await conn.fetchrow(
            """
            SELECT id, access_token_encrypted FROM guild_identity.battlenet_accounts
            WHERE player_id=$1 FOR UPDATE
            """,
            player_id,
        )
        if not account or not compare_digest(
            decrypt_bnet_token(account["access_token_encrypted"]), access_token
        ):
            return [{"status": "held", "reason": "account_changed"}]

        async with httpx.AsyncClient(timeout=10.0) as http:
            profiles = await asyncio.gather(
                *(
                    _fetch_profile(http, access_token, s["game"], s["region"])
                    for s in scopes
                ),
                return_exceptions=True,
            )
        # Serialize writes across accounts since two profiles can claim the same character.
        await conn.execute(
            "SELECT pg_advisory_xact_lock(hashtext('scoped_ownership_writer'))"
        )
        results = []
        for scope, profile in zip(scopes, profiles, strict=True):
            game, region = scope["game"], scope["region"]
            if isinstance(profile, ValueError):
                reason = (
                    str(profile)
                    if str(profile).startswith("blizzard_http_")
                    else "invalid_profile"
                )
                results.append(
                    {"game": game, "region": region, "status": "held", "reason": reason}
                )
            elif isinstance(profile, httpx.HTTPError):
                results.append(
                    {
                        "game": game,
                        "region": region,
                        "status": "held",
                        "reason": "profile_unavailable",
                    }
                )
            elif isinstance(profile, BaseException):
                raise profile
            else:
                results.append(
                    await _reconcile(conn, account["id"], game, region, profile)
                )
        return results

"""Pair a Windows installation and authorize it for its approved guilds."""

import re
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from uuid import UUID, uuid4

import asyncpg

_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,64}")


class UploadRateExceeded(Exception):
    """An installation exhausted its one-minute upload allowance."""


class PlayerAlreadyHasUploadKey(ValueError):
    """A player already has an active key or an unexpired pairing code."""


def _digest(value: str) -> str:
    return sha256(value.encode("ascii")).hexdigest()


def credential_parts(value: str | None) -> tuple[UUID, str]:
    identifier, _, token = (value or "").partition(".")
    if len(identifier) != 32 or not _TOKEN.fullmatch(token):
        raise PermissionError
    try:
        return UUID(hex=identifier), _digest(token)
    except ValueError as exc:
        raise PermissionError from exc


async def record_event(
    conn: asyncpg.Connection,
    installation_id: UUID,
    event_type: str,
    *,
    actor_player_id: int | None = None,
    receipt_id: int | None = None,
    detail: str | None = None,
) -> None:
    await conn.execute(
        """
        INSERT INTO guild_identity.forever_upload_events
            (installation_id,event_type,player_id,player_name,actor_player_id,receipt_id,detail)
        SELECT i.id,$2,i.assigned_player_id,p.display_name,$3,$4,$5
        FROM guild_identity.forever_upload_installations i
        LEFT JOIN guild_identity.players p ON p.id=i.assigned_player_id
        WHERE i.id=$1
        """,
        installation_id,
        event_type,
        actor_player_id,
        receipt_id,
        detail,
    )


async def _lock_player_for_new_key(
    conn: asyncpg.Connection, player_id: int, guild_id: int | None
) -> None:
    # Serialize issue and assignment for this player. Clearing expired codes
    # also serializes against a pairing request that may still hold the key row.
    if (
        await conn.fetchval(
            "SELECT id FROM guild_identity.players WHERE id=$1 FOR NO KEY UPDATE",
            player_id,
        )
        is None
    ):
        raise ValueError("Select an existing player.")
    await conn.execute(
        """
        UPDATE guild_identity.forever_upload_installations
        SET pairing_digest=NULL
        WHERE assigned_player_id=$1 AND ($2::int IS NULL OR guild_id IS NULL OR guild_id=$2)
              AND revoked_at IS NULL AND paired_at IS NULL
          AND pairing_digest IS NOT NULL AND pairing_expires_at <= clock_timestamp()
        """,
        player_id,
        guild_id,
    )
    if await conn.fetchval(
        """
        SELECT EXISTS (
            SELECT 1 FROM guild_identity.forever_upload_installations
            WHERE assigned_player_id=$1 AND ($2::int IS NULL OR guild_id IS NULL OR guild_id=$2)
              AND revoked_at IS NULL
              AND (paired_at IS NOT NULL OR pairing_digest IS NOT NULL)
        )
        """,
        player_id,
        guild_id,
    ):
        raise PlayerAlreadyHasUploadKey(
            "Revoke the player's conflicting upload key first."
        )


async def issue_pairing(
    pool: asyncpg.Pool,
    scope_key: str,
    actor_player_id: int,
    *,
    assigned_player_id: int | None = None,
) -> str:
    installation_id = uuid4()
    token = token_urlsafe(24)
    async with pool.acquire() as conn, conn.transaction():
        guild_id = await conn.fetchval(
            """
            SELECT id FROM guild_identity.guild_scopes WHERE scope_key=$1
              AND (game='forever' OR (game='retail' AND realm_slug IS NOT NULL))
            """,
            scope_key,
        )
        if guild_id is None:
            raise ValueError("Select a configured upload guild.")
        if assigned_player_id is not None:
            await _lock_player_for_new_key(conn, assigned_player_id, guild_id)
        await conn.execute(
            """
            INSERT INTO guild_identity.forever_upload_installations
                (id,guild_id,label,created_by,pairing_digest,pairing_expires_at,assigned_player_id)
            VALUES ($1,$2,'GuildSync upload key',$3,$4,clock_timestamp() + interval '24 hours',$5)
            """,
            installation_id,
            guild_id,
            actor_player_id,
            _digest(token),
            assigned_player_id,
        )
        await record_event(
            conn, installation_id, "issued", actor_player_id=actor_player_id
        )
    return f"{installation_id.hex}.{token}"


async def issue_shared_pairing(
    pool: asyncpg.Pool, scope_keys: list[str], actor_player_id: int, player_id: int
) -> str:
    if not 1 <= len(scope_keys) <= 25 or len(set(scope_keys)) != len(scope_keys):
        raise ValueError("Select between 1 and 25 different configured guilds.")
    installation_id = uuid4()
    token = token_urlsafe(24)
    async with pool.acquire() as conn, conn.transaction():
        guilds = await conn.fetch(
            """
            SELECT id, game, guild_name, region, realm_slug
            FROM guild_identity.guild_scopes
            WHERE scope_key=ANY($1::text[])
              AND (game='forever' OR (game='retail' AND realm_slug IS NOT NULL))
            ORDER BY id
            """,
            scope_keys,
        )
        if len(guilds) != len(scope_keys):
            raise ValueError("Select configured Retail or Forever guilds.")
        identities = {
            (g["game"], g["guild_name"].casefold(), g["region"], g["realm_slug"])
            if g["game"] == "retail"
            else (g["game"], g["guild_name"].casefold())
            for g in guilds
        }
        if len(identities) != len(guilds):
            raise ValueError(
                "These guilds cannot be distinguished by the in-game export."
            )
        await _lock_player_for_new_key(conn, player_id, None)
        await conn.execute(
            """
            INSERT INTO guild_identity.forever_upload_installations
                (id,label,created_by,pairing_digest,pairing_expires_at,assigned_player_id)
            VALUES ($1,'GuildSync upload key',$2,$3,clock_timestamp() + interval '24 hours',$4)
            """,
            installation_id,
            actor_player_id,
            _digest(token),
            player_id,
        )
        await conn.executemany(
            """
            INSERT INTO guild_identity.guildsync_installation_guilds
                (installation_id,guild_id) VALUES ($1,$2)
            """,
            [(installation_id, guild["id"]) for guild in guilds],
        )
        await record_event(
            conn, installation_id, "issued", actor_player_id=actor_player_id
        )
    return f"{installation_id.hex}.{token}"


async def installations(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        SELECT i.id,g.scope_key,g.guild_name,g.region,g.ruleset,g.game,g.realm_slug,
               i.assigned_player_id,p.display_name AS player_name,
               i.created_at,i.pairing_expires_at,i.paired_at,i.revoked_at,i.last_upload_at,
               i.pairing_expires_at <= now() AS pairing_expired,
               ARRAY(SELECT s.scope_key
                     FROM guild_identity.guildsync_installation_guilds grant_row
                     JOIN guild_identity.guild_scopes s ON s.id=grant_row.guild_id
                     WHERE grant_row.installation_id=i.id
                     ORDER BY s.game,s.guild_name,s.scope_key) AS scope_keys
        FROM guild_identity.forever_upload_installations i
        LEFT JOIN guild_identity.guild_scopes g ON g.id=i.guild_id
        LEFT JOIN guild_identity.players p ON p.id=i.assigned_player_id
        ORDER BY i.created_at DESC,i.id DESC
        """
    )


async def assign_installation(
    pool: asyncpg.Pool,
    installation_id: UUID,
    assigned_player_id: int,
    actor_player_id: int,
) -> None:
    async with pool.acquire() as conn, conn.transaction():
        guild_id = await conn.fetchval(
            "SELECT guild_id FROM guild_identity.forever_upload_installations WHERE id=$1",
            installation_id,
        )
        if guild_id is None:
            raise ValueError("Select an available unassigned key.")
        await _lock_player_for_new_key(conn, assigned_player_id, None)
        result = await conn.fetchval(
            """
            UPDATE guild_identity.forever_upload_installations
            SET assigned_player_id=$2
            WHERE id=$1 AND assigned_player_id IS NULL AND revoked_at IS NULL AND guild_id=$3
              AND (paired_at IS NOT NULL OR pairing_expires_at > clock_timestamp())
            RETURNING id
            """,
            installation_id,
            assigned_player_id,
            guild_id,
        )
        if result is None:
            raise ValueError("Select an available unassigned key.")
        await record_event(
            conn, installation_id, "assigned", actor_player_id=actor_player_id
        )


async def revoke_installation(
    pool: asyncpg.Pool, installation_id: UUID, *, actor_player_id: int | None = None
) -> bool:
    async with pool.acquire() as conn, conn.transaction():
        result = await conn.fetchval(
            """
            UPDATE guild_identity.forever_upload_installations
            SET revoked_at=now(),pairing_digest=NULL,credential_digest=NULL
            WHERE id=$1 AND revoked_at IS NULL RETURNING id
            """,
            installation_id,
        )
        if result is None:
            return False
        await record_event(
            conn, installation_id, "revoked", actor_player_id=actor_player_id
        )
        return True


async def record_failed_upload(
    pool: asyncpg.Pool, key: str | None, *, status: int
) -> None:
    # Attribute failures only after proving ownership of an active device credential.
    try:
        installation_id, digest = credential_parts(key)
    except PermissionError:
        return
    async with pool.acquire() as conn, conn.transaction():
        expected = await conn.fetchval(
            """
            SELECT credential_digest FROM guild_identity.forever_upload_installations
            WHERE id=$1 AND revoked_at IS NULL FOR UPDATE
            """,
            installation_id,
        )
        if expected and compare_digest(expected, digest):
            await record_event(conn, installation_id, "failed", detail=f"HTTP {status}")


async def activity(
    pool: asyncpg.Pool, *, player_id: int | None = None, scope_key: str | None = None
) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        SELECT e.id,e.event_type,e.occurred_at,e.player_id,e.player_name,e.actor_player_id,
               actor.display_name AS actor_name,g.scope_key,g.guild_name,g.region,g.ruleset,g.game,g.realm_slug,
               e.detail,e.receipt_id,r.received,r.updated,r.unmatched,r.stale,r.conflicting
        FROM guild_identity.forever_upload_events e
        JOIN guild_identity.forever_upload_installations i ON i.id=e.installation_id
        LEFT JOIN guild_identity.players actor ON actor.id=e.actor_player_id
        LEFT JOIN guild_identity.guild_note_imports r ON r.id=e.receipt_id
        LEFT JOIN guild_identity.guild_scopes g ON g.id=COALESCE(r.guild_id,i.guild_id)
        WHERE ($1::int IS NULL OR e.player_id=$1 OR ($1=0 AND e.player_id IS NULL))
          AND ($2::text IS NULL OR g.scope_key=$2 OR (g.id IS NULL AND EXISTS (
            SELECT 1 FROM guild_identity.guildsync_installation_guilds grant_row
            JOIN guild_identity.guild_scopes s ON s.id=grant_row.guild_id
            WHERE grant_row.installation_id=i.id AND s.scope_key=$2
          )))
        ORDER BY e.occurred_at DESC,e.id DESC LIMIT 100
        """,
        player_id,
        scope_key,
    )


async def pair_installation(
    pool: asyncpg.Pool,
    code: str | None,
    key: str | None,
    *,
    game: str | None = "forever",
) -> dict:
    installation_id, pairing_digest = credential_parts(code)
    device_id, device_digest = credential_parts(key)
    if device_id != installation_id:
        raise PermissionError
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT i.pairing_digest, i.credential_digest, i.guild_id,
                   i.pairing_expires_at > now() AS pairing_open,
                   g.scope_key, g.guild_name, g.region, g.ruleset, g.game, g.realm_slug
            FROM guild_identity.forever_upload_installations i
            LEFT JOIN guild_identity.guild_scopes g ON g.id=i.guild_id
            WHERE i.id=$1 AND i.revoked_at IS NULL
              AND (($2::text IS NULL AND i.guild_id IS NULL)
                OR (g.game=$2 AND (g.game='forever' OR g.realm_slug IS NOT NULL)))
            FOR UPDATE OF i
            """,
            installation_id,
            game,
        )
        if (
            row is None
            or not row["pairing_open"]
            or not row["pairing_digest"]
            or not compare_digest(row["pairing_digest"], pairing_digest)
        ):
            raise PermissionError
        if game is None:
            guilds = await _shared_guilds(conn, installation_id)
            if not guilds:
                raise PermissionError
        if row["credential_digest"] is not None:
            # The same installation can retry a lost response within the shortened window.
            if not compare_digest(row["credential_digest"], device_digest):
                raise PermissionError
        else:
            await conn.execute(
                """
                UPDATE guild_identity.forever_upload_installations
                SET credential_digest = $2, paired_at = now(),
                    pairing_expires_at = LEAST(pairing_expires_at, now() + interval '15 minutes')
                WHERE id = $1
                """,
                installation_id,
                device_digest,
            )
            await record_event(conn, installation_id, "paired")
        if game is None:
            return {"guilds": guilds}
        scope = {
            field: row[field]
            for field in ("scope_key", "guild_name", "region", "ruleset")
        }
        if game == "retail":
            scope.update(game=game, realm_slug=row["realm_slug"])
        return scope


async def _shared_guilds(conn: asyncpg.Connection, installation_id: UUID) -> list[dict]:
    rows = await conn.fetch(
        """
        SELECT g.scope_key,g.guild_name,g.region,g.ruleset,g.game,g.realm_slug
        FROM guild_identity.guildsync_installation_guilds grant_row
        JOIN guild_identity.guild_scopes g ON g.id=grant_row.guild_id
        WHERE grant_row.installation_id=$1
          AND (g.game='forever' OR (g.game='retail' AND g.realm_slug IS NOT NULL))
        ORDER BY g.game,g.guild_name,g.scope_key
        """,
        installation_id,
    )
    return [dict(row) for row in rows]


async def shared_configuration(pool: asyncpg.Pool, key: str | None) -> dict:
    installation_id, digest = credential_parts(key)
    async with pool.acquire() as conn, conn.transaction():
        expected = await conn.fetchval(
            """
            SELECT credential_digest FROM guild_identity.forever_upload_installations
            WHERE id=$1 AND guild_id IS NULL AND revoked_at IS NULL FOR SHARE
            """,
            installation_id,
        )
        if not expected or not compare_digest(expected, digest):
            raise PermissionError
        guilds = await _shared_guilds(conn, installation_id)
        if not guilds:
            raise PermissionError
    return {"guilds": guilds}


async def authorize_installation(
    conn: asyncpg.Connection, scope_key: str, key: str | None, *, game: str = "forever"
) -> tuple[UUID, asyncpg.Record]:
    installation_id, digest = credential_parts(key)
    installation = await conn.fetchrow(
        """
        SELECT g.id AS guild_id, i.credential_digest,
               COALESCE(i.window_started_at > now() - interval '1 minute', false) AS current_window,
               i.window_uploads
        FROM guild_identity.forever_upload_installations i
        JOIN guild_identity.guild_scopes g ON g.scope_key=$2 AND g.game=$3
        WHERE i.id=$1 AND i.revoked_at IS NULL
          AND (g.id=i.guild_id OR (i.guild_id IS NULL AND EXISTS (
              SELECT 1 FROM guild_identity.guildsync_installation_guilds grant_row
              WHERE grant_row.installation_id=i.id AND grant_row.guild_id=g.id
          )))
          AND (g.game='forever' OR (g.game='retail' AND g.realm_slug IS NOT NULL))
        FOR UPDATE OF i
        """,
        installation_id,
        scope_key,
        game,
    )
    if (
        installation is None
        or installation["credential_digest"] is None
        or not compare_digest(installation["credential_digest"], digest)
    ):
        raise PermissionError
    current_window = installation["current_window"]
    if current_window and installation["window_uploads"] >= 12:
        raise UploadRateExceeded
    await conn.execute(
        """
        UPDATE guild_identity.forever_upload_installations
        SET last_upload_at = now(),
            window_started_at = CASE WHEN $2 THEN window_started_at ELSE now() END,
            window_uploads = CASE WHEN $2 THEN window_uploads + 1 ELSE 1 END
        WHERE id = $1
        """,
        installation_id,
        current_window,
    )
    # Serialize receipts across devices in the same guild as for the private importer.
    guild = await conn.fetchrow(
        """
        SELECT id, region, ruleset, guild_name, realm_slug
        FROM guild_identity.guild_scopes WHERE id = $1 FOR UPDATE
        """,
        installation["guild_id"],
    )
    return installation_id, guild

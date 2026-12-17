"""Pair a Windows installation and authorize it for one Forever guild."""

import re
from hashlib import sha256
from hmac import compare_digest
from secrets import token_urlsafe
from uuid import UUID, uuid4

import asyncpg

_TOKEN = re.compile(r"[A-Za-z0-9_-]{32,64}")


class UploadRateExceeded(Exception):
    """An installation exhausted its one-minute upload allowance."""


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


async def issue_pairing(
    pool: asyncpg.Pool, scope_key: str, label: str, player_id: int
) -> str:
    installation_id = uuid4()
    token = token_urlsafe(24)
    result = await pool.fetchval(
        """
        INSERT INTO guild_identity.forever_upload_installations
            (id, guild_id, label, created_by, pairing_digest, pairing_expires_at)
        SELECT $1, id, $2, $3, $4, now() + interval '15 minutes'
        FROM guild_identity.guild_scopes WHERE scope_key = $5 AND game = 'forever'
        RETURNING id
        """,
        installation_id,
        label,
        player_id,
        _digest(token),
        scope_key,
    )
    if result is None:
        raise ValueError("Select a configured Forever guild.")
    return f"{installation_id.hex}.{token}"


async def installations(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        SELECT i.id, g.scope_key, i.label, i.paired_at, i.revoked_at, i.last_upload_at,
               i.pairing_expires_at <= now() AS pairing_expired
        FROM guild_identity.forever_upload_installations i
        JOIN guild_identity.guild_scopes g ON g.id = i.guild_id
        ORDER BY i.created_at DESC, i.id DESC
        """
    )


async def revoke_installation(pool: asyncpg.Pool, installation_id: UUID) -> None:
    await pool.execute(
        """
        UPDATE guild_identity.forever_upload_installations
        SET revoked_at = now(), pairing_digest = NULL, credential_digest = NULL
        WHERE id = $1 AND revoked_at IS NULL
        """,
        installation_id,
    )


async def pair_installation(
    pool: asyncpg.Pool, code: str | None, key: str | None
) -> dict:
    installation_id, pairing_digest = credential_parts(code)
    device_id, device_digest = credential_parts(key)
    if device_id != installation_id:
        raise PermissionError
    async with pool.acquire() as conn, conn.transaction():
        row = await conn.fetchrow(
            """
            SELECT i.pairing_digest, i.credential_digest,
                   i.pairing_expires_at > now() AS pairing_open,
                   g.scope_key, g.guild_name, g.region, g.ruleset
            FROM guild_identity.forever_upload_installations i
            JOIN guild_identity.guild_scopes g ON g.id = i.guild_id
            WHERE i.id = $1 AND i.revoked_at IS NULL AND g.game = 'forever'
            FOR UPDATE OF i
            """,
            installation_id,
        )
        if (
            row is None
            or not row["pairing_open"]
            or not row["pairing_digest"]
            or not compare_digest(row["pairing_digest"], pairing_digest)
        ):
            raise PermissionError
        if row["credential_digest"] is not None:
            # The same pairing and installation secrets can recover a lost response.
            if not compare_digest(row["credential_digest"], device_digest):
                raise PermissionError
        else:
            await conn.execute(
                """
                UPDATE guild_identity.forever_upload_installations
                SET credential_digest = $2, paired_at = now()
                WHERE id = $1
                """,
                installation_id,
                device_digest,
            )
        return {
            field: row[field]
            for field in ("scope_key", "guild_name", "region", "ruleset")
        }


async def authorize_installation(
    conn: asyncpg.Connection, scope_key: str, key: str | None
) -> tuple[UUID, asyncpg.Record]:
    installation_id, digest = credential_parts(key)
    installation = await conn.fetchrow(
        """
        SELECT i.guild_id, i.credential_digest,
               COALESCE(i.window_started_at > now() - interval '1 minute', false) AS current_window,
               i.window_uploads
        FROM guild_identity.forever_upload_installations i
        JOIN guild_identity.guild_scopes g ON g.id = i.guild_id
        WHERE i.id = $1 AND g.scope_key = $2 AND g.game = 'forever' AND i.revoked_at IS NULL
        FOR UPDATE OF i
        """,
        installation_id,
        scope_key,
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
        SELECT id, region, ruleset, guild_name
        FROM guild_identity.guild_scopes WHERE id = $1 FOR UPDATE
        """,
        installation["guild_id"],
    )
    return installation_id, guild

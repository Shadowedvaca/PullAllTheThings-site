"""Import complete Blizzard guild rosters without changing legacy rank decisions."""

import asyncio
import json
import logging
from dataclasses import dataclass
from datetime import UTC, datetime
from hashlib import sha256
from urllib.parse import quote

import asyncpg
import httpx

from .blizzard_client import OAUTH_TOKEN_URL

logger = logging.getLogger(__name__)
SUPPORTED_REGIONS = frozenset({"us", "eu", "kr", "tw"})
FOREVER_RULESETS = {"normal": "pve", "pvp": "pvp"}
ROSTER_SOURCE = "scoped_roster"


class RosterHeld(ValueError):
    """A bounded reason that a roster cannot be trusted."""


def forever_ruleset(value) -> str | None:
    name = value.get("name") if isinstance(value, dict) else None
    return FOREVER_RULESETS.get(name.casefold()) if isinstance(name, str) else None


def provider_id(value) -> bool:
    return type(value) is int and 0 < value < 2**63


@dataclass(frozen=True)
class GuildScope:
    id: int
    scope_key: str
    game: str
    region: str
    ruleset: str
    guild_name: str
    realm_slug: str | None

    @property
    def namespace(self) -> str:
        suffix = "forever-" if self.game == "forever" else ""
        return f"profile-{suffix}{self.region}"

    @property
    def slug(self) -> str:
        return self.guild_name.lower().strip().replace("'", "").replace(" ", "-")

    def url(self) -> str:
        if self.region not in SUPPORTED_REGIONS or not self.slug:
            raise RosterHeld("unsupported_scope")
        guild = quote(self.slug, safe="")
        if self.game == "retail" and self.ruleset == "live" and self.realm_slug:
            guild = f"{quote(self.realm_slug, safe='')}/{guild}"
        elif not (
            self.game == "forever"
            and self.ruleset in FOREVER_RULESETS.values()
            and self.realm_slug is None
        ):
            raise RosterHeld("unsupported_scope")
        return f"https://{self.region}.api.blizzard.com/data/wow/guild/{guild}"


_SCOPE_COLUMNS = "id, scope_key, game, region, ruleset, guild_name, realm_slug"


def character_realm_slug(character: dict) -> str | None:
    realm = character.get("realm")
    slug = realm.get("slug") if isinstance(realm, dict) else None
    return slug if isinstance(slug, str) and 0 < len(slug) <= 64 else None


def _name(value) -> bool:
    return (
        isinstance(value, str)
        and 0 < len(value) <= 75
        and value == value.strip()
        and "\0" not in value
    )


def parse_roster(scope: GuildScope, summary: dict, payload: dict) -> list[dict]:
    """Validate the guild and complete roster before considering any writes."""
    guild = payload.get("guild")
    if (
        not isinstance(guild, dict)
        or not provider_id(summary.get("id"))
        or guild.get("id") != summary["id"]
        or summary.get("slug") != scope.slug
        or guild.get("slug") != scope.slug
    ):
        raise RosterHeld("guild_mismatch")
    if scope.game == "retail":
        if (
            character_realm_slug(summary) != scope.realm_slug
            or character_realm_slug(guild) != scope.realm_slug
        ):
            raise RosterHeld("realm_mismatch")
    elif forever_ruleset(summary.get("ruleset")) != scope.ruleset:
        raise RosterHeld("ruleset_mismatch")

    members = payload.get("members")
    if (
        not isinstance(members, list)
        or not members
        or type(summary.get("member_count")) is not int
        or summary["member_count"] != len(members)
    ):
        raise RosterHeld("incomplete_roster")

    rows = []
    seen = set()
    for member in members:
        char = member.get("character") if isinstance(member, dict) else None
        if not isinstance(char, dict):
            raise RosterHeld("invalid_character")
        realm = character_realm_slug(char) if scope.game == "retail" else None
        surname = (char.get("surname") or None) if scope.game == "forever" else None
        name = char.get("name")
        rank = member.get("rank")
        char_id = char.get("id")
        if (
            not provider_id(char_id)
            or not _name(name)
            or (surname is not None and not _name(surname))
            or (scope.game == "retail" and realm is None)
            or type(rank) is not int
            or not 0 <= rank <= 9
        ):
            raise RosterHeld("invalid_character")
        identity = (realm, char_id)
        if identity in seen:
            raise RosterHeld("duplicate_character")
        seen.add(identity)
        rows.append(
            {
                "blizzard_id": char_id,
                "realm_slug": realm,
                "source_key": f"blizzard:{sha256(realm.encode()).hexdigest()[:32]}:{char_id}"
                if realm
                else f"blizzard:{char_id}",
                "name": name,
                "surname": surname,
                "display": f"{name} {surname}" if surname else name,
                "rank": rank,
            }
        )
    return rows


async def _write_roster(
    pool, scope: GuildScope, observed_at: datetime, rows: list[dict]
) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        current = await conn.fetchrow(
            f"SELECT {_SCOPE_COLUMNS} FROM guild_identity.guild_scopes WHERE id=$1 FOR UPDATE",
            scope.id,
        )
        if current is None or GuildScope(**dict(current)) != scope:
            raise RosterHeld("scope_changed")
        latest = await conn.fetchval(
            "SELECT max(rank_observed_at) FROM guild_identity.guild_memberships WHERE guild_id=$1",
            scope.id,
        )
        if latest is not None and latest >= observed_at:
            raise RosterHeld("stale_snapshot")
        imported = await conn.fetch(
            """
            WITH incoming AS (
                SELECT * FROM jsonb_to_recordset($1::jsonb) AS r(
                    blizzard_id bigint, realm_slug varchar, source_key varchar, name varchar,
                    surname varchar, display varchar, rank integer
                )
            ), identities AS (
                INSERT INTO guild_identity.scoped_characters (
                    game, region, ruleset, realm_slug, source_key, name, surname,
                    character_name, blizzard_character_id
                )
                SELECT $2, $3, $4, realm_slug, source_key, name, surname, display, blizzard_id
                FROM incoming ORDER BY realm_slug, blizzard_id
                ON CONFLICT (game, region, ruleset, realm_slug, blizzard_character_id)
                    WHERE blizzard_character_id IS NOT NULL
                DO UPDATE SET name=EXCLUDED.name, surname=EXCLUDED.surname,
                              character_name=EXCLUDED.character_name
                RETURNING id, realm_slug, blizzard_character_id
            )
            INSERT INTO guild_identity.guild_memberships (
                guild_id, character_id, roster_rank, rank_observed_at
            )
            SELECT $5, c.id, m.rank, $6 FROM identities c JOIN incoming m
              ON m.blizzard_id=c.blizzard_character_id
              AND m.realm_slug IS NOT DISTINCT FROM c.realm_slug
            ON CONFLICT (guild_id, character_id) DO UPDATE SET
                roster_rank=EXCLUDED.roster_rank, rank_observed_at=EXCLUDED.rank_observed_at,
                removed_at=NULL
            RETURNING character_id
            """,
            json.dumps(rows),
            scope.game,
            scope.region,
            scope.ruleset if scope.game == "forever" else None,
            scope.id,
            observed_at,
        )
        removed = await conn.fetchval(
            """
            WITH removed AS (
                UPDATE guild_identity.guild_memberships SET removed_at=$2
                WHERE guild_id=$1 AND rank_observed_at IS NOT NULL AND removed_at IS NULL
                    AND NOT (character_id=ANY($3::int[]))
                RETURNING 1
            ) SELECT count(*) FROM removed
            """,
            scope.id,
            observed_at,
            [row["character_id"] for row in imported],
        )
        await _log_attempt(conn, scope, observed_at, len(imported), removed)
    return {
        "scope_key": scope.scope_key,
        "status": "accepted",
        "observed_at": observed_at,
        "members": len(imported),
        "removed": removed,
    }


async def _log_attempt(conn, scope, timestamp, members=0, removed=0, *, reason=None):
    await conn.execute(
        """
        INSERT INTO guild_identity.sync_log (
            source, status, started_at, completed_at, characters_found, characters_removed,
            rank_guild, rank_observed_at, rank_status, rank_reason
        )
        VALUES ($1,$2,$3,now(),$4,$5,$6,$3,$7,$8)
        """,
        ROSTER_SOURCE,
        "error" if reason else "success",
        timestamp,
        members,
        removed,
        scope.scope_key,
        "held" if reason else "accepted",
        reason,
    )


async def _get_payload(http, url, scope, token) -> dict:
    response = await http.get(
        url,
        headers={"Authorization": f"Bearer {token}"},
        params={"namespace": scope.namespace, "locale": "en_US"},
    )
    if response.status_code != 200:
        raise RosterHeld(f"blizzard_http_{response.status_code}")
    payload = response.json()
    if not isinstance(payload, dict):
        raise RosterHeld("invalid_response")
    return payload


async def refresh_scoped_rosters(
    pool, client_id, secret, *, scope_key=None
) -> list[dict]:
    """Fetch one or all configured scopes, keeping failures isolated by guild."""
    scopes = await pool.fetch(
        f"""
        SELECT {_SCOPE_COLUMNS} FROM guild_identity.guild_scopes
        WHERE game IN ('retail','forever') AND ($1::text IS NULL OR scope_key=$1)
        ORDER BY id
        """,
        scope_key,
    )
    if not scopes:
        return []

    results = []
    async with httpx.AsyncClient(timeout=12.0) as http:
        token = None
        if client_id and secret:
            try:
                response = await http.post(
                    OAUTH_TOKEN_URL,
                    data={"grant_type": "client_credentials"},
                    auth=(client_id, secret),
                )
                if response.status_code == 200:
                    token = response.json().get("access_token")
            except (httpx.HTTPError, ValueError, AttributeError):
                logger.warning("Scoped Blizzard roster token request failed")
        for item in scopes:
            scope = GuildScope(**dict(item))
            observed_at = datetime.now(UTC)
            try:
                if not token:
                    raise RosterHeld("blizzard_auth_unavailable")
                url = scope.url()
                # Forever supplies its ruleset on the guild summary, separately from the roster.
                summary, roster = await asyncio.gather(
                    _get_payload(http, url, scope, token),
                    _get_payload(http, f"{url}/roster", scope, token),
                    return_exceptions=True,
                )
                for payload in (summary, roster):
                    if isinstance(payload, BaseException):
                        raise payload
                rows = parse_roster(scope, summary, roster)
                results.append(await _write_roster(pool, scope, observed_at, rows))
                continue
            except RosterHeld as exc:
                reason = str(exc)
            except (httpx.HTTPError, ValueError):
                reason = "blizzard_response_unavailable"
            except asyncpg.PostgresError as exc:
                logger.error(
                    "Scoped roster database write failed (%s)", type(exc).__name__
                )
                reason = "roster_write_failed"
            # An older overlapping attempt must not mask a newer successful roster.
            if reason not in {"stale_snapshot", "scope_changed"}:
                await _log_attempt(pool, scope, observed_at, reason=reason)
            results.append(
                {"scope_key": scope.scope_key, "status": "held", "reason": reason}
            )
    return results


def configured_roster_credentials(settings) -> tuple[str, str]:
    from sv_common.config_cache import get_site_config
    from sv_common.crypto import decrypt_secret

    config = get_site_config()
    client_id = config.get("blizzard_client_id")
    encrypted_secret = config.get("blizzard_client_secret_encrypted")
    if client_id and encrypted_secret:
        try:
            return client_id, decrypt_secret(encrypted_secret, settings.jwt_secret_key)
        except Exception:
            logger.warning("Configured Blizzard roster credentials could not be read")
    return settings.blizzard_client_id, settings.blizzard_client_secret


async def roster_diagnostics(pool, scope_key=None) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT g.scope_key, g.guild_name, g.game, g.region, g.ruleset, g.realm_slug,
               attempt.rank_status AS status, attempt.rank_reason AS reason,
               attempt.rank_observed_at AS last_attempt_at, tally.observed_at,
               tally.members, tally.verified
        FROM guild_identity.guild_scopes g
        LEFT JOIN LATERAL (
            SELECT rank_status, rank_reason, rank_observed_at FROM guild_identity.sync_log
            WHERE source=$2 AND rank_guild=g.scope_key
            ORDER BY rank_observed_at DESC, id DESC LIMIT 1
        ) attempt ON true
        CROSS JOIN LATERAL (
            SELECT max(m.rank_observed_at) AS observed_at, count(*) AS members,
                   count(o.character_id) FILTER (WHERE o.conflicted_at IS NULL) AS verified
            FROM guild_identity.guild_memberships m
            LEFT JOIN guild_identity.scoped_character_ownership o ON o.character_id=m.character_id
            WHERE m.guild_id=g.id AND m.rank_observed_at IS NOT NULL AND m.removed_at IS NULL
        ) tally
        WHERE g.game IN ('retail','forever') AND ($1::text IS NULL OR g.scope_key=$1)
        ORDER BY g.game, g.guild_name, g.region, g.ruleset, g.realm_slug
        """,
        scope_key,
        ROSTER_SOURCE,
    )
    return [dict(row) for row in rows]


async def roster_members(pool, scope_key) -> list[dict]:
    rows = await pool.fetch(
        """
        SELECT c.character_name, c.realm_slug, m.roster_rank, m.rank_observed_at,
               CASE WHEN o.conflicted_at IS NOT NULL THEN 'disputed'
                    WHEN o.character_id IS NOT NULL THEN 'verified'
                    ELSE 'unresolved' END AS ownership,
               CASE WHEN o.conflicted_at IS NULL THEN p.display_name END AS player_name,
               CASE WHEN o.conflicted_at IS NULL THEN o.verified_at END AS ownership_verified_at
        FROM guild_identity.guild_scopes g
        JOIN guild_identity.guild_memberships m ON m.guild_id=g.id
        JOIN guild_identity.scoped_characters c ON c.id=m.character_id
        LEFT JOIN guild_identity.scoped_character_ownership o ON o.character_id=c.id
        LEFT JOIN guild_identity.battlenet_accounts a ON a.id=o.battlenet_account_id
        LEFT JOIN guild_identity.players p ON p.id=a.player_id
        WHERE g.scope_key=$1 AND g.game IN ('retail','forever')
            AND m.removed_at IS NULL AND m.rank_observed_at IS NOT NULL
        ORDER BY lower(c.character_name), c.realm_slug, c.id
        """,
        scope_key,
    )
    return [dict(row) for row in rows]

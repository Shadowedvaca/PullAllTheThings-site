"""Capture all readable guild notes by guild and game character key."""

import json
from datetime import UTC, datetime
from hashlib import sha256
from hmac import compare_digest
from typing import Annotated, Literal

import asyncpg
from pydantic import (
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    field_validator,
    model_validator,
)

from sv_common.guild_sync.forever_installations import (
    authorize_installation,
    record_event,
)

ScopeKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,99}$")]
SourceKey = Annotated[str, StringConstraints(pattern=r"^Player-[A-Za-z0-9-]{1,73}$")]
ScopePart = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]

_IMPORT_FIELDS = """
    id, exported_at, roster_source, received, updated, unchanged, unmatched,
    stale, conflicting, completed_at, unlinked
"""


class ForeverGuildNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character_key: SourceKey
    public_note: str = Field(max_length=1024)
    display_name: str | None = Field(default=None, min_length=1, max_length=151)

    @field_validator("public_note", "display_name")
    @classmethod
    def valid_note_text(cls, note: str | None) -> str | None:
        if note is not None and "\0" in note:
            raise ValueError("A guild note cannot contain a null character")
        return note


class GuildNoteExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: ScopeKey
    region: ScopePart = Field(max_length=16)
    ruleset: ScopePart
    guild_name: str = Field(min_length=1, max_length=100)
    exported_at: AwareDatetime
    roster_source: Literal["roster_update", "client_cache"]
    notes: list[ForeverGuildNote] = Field(min_length=1, max_length=1000)

    @model_validator(mode="after")
    def validate_export(self):
        if self.exported_at > datetime.now(UTC):
            raise ValueError("Export timestamp is in the future")
        if len({note.character_key for note in self.notes}) != len(self.notes):
            raise ValueError("An export must include at most one note per character")
        return self


class ForeverNoteExport(GuildNoteExport):
    game: Literal["forever"]


class RetailNoteExport(GuildNoteExport):
    game: Literal["retail"]
    guild_realm_slug: ScopePart


async def _authorize(
    conn: asyncpg.Connection, scope_key: str, key: str | None, *, lock: bool = False
) -> asyncpg.Record:
    if not key:
        raise PermissionError
    guild = await conn.fetchrow(
        """
        SELECT id, game, region, ruleset, guild_name, notes_key_digest, realm_slug
        FROM guild_identity.guild_scopes
        WHERE scope_key = $1 AND game = 'forever'
        """
        + (" FOR UPDATE" if lock else ""),
        scope_key,
    )
    if (
        not guild
        or not guild["notes_key_digest"]
        or not compare_digest(
            guild["notes_key_digest"], sha256(key.encode()).hexdigest()
        )
    ):
        raise PermissionError
    return guild


def _digest(export: ForeverNoteExport | RetailNoteExport) -> str:
    body = {
        "capture_contract": "guild-notes-observation-v1",
        "exported_at": export.exported_at.astimezone(UTC).isoformat(),
        "roster_source": export.roster_source,
        "notes": sorted(
            (note.character_key, note.public_note, note.display_name)
            for note in export.notes
        ),
    }
    if isinstance(export, RetailNoteExport):
        body["game"] = export.game
        body["guild_realm_slug"] = export.guild_realm_slug
    return sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest()


async def apply_guild_notes(
    pool: asyncpg.Pool,
    export: ForeverNoteExport | RetailNoteExport,
    key: str | None,
    *,
    installed: bool = False,
) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        if installed:
            installation_id, guild = await authorize_installation(
                conn, export.scope_key, key, game=export.game
            )
        else:
            if not isinstance(export, ForeverNoteExport):
                raise PermissionError
            installation_id = None
            guild = await _authorize(conn, export.scope_key, key, lock=True)
        if (guild["region"], guild["ruleset"], guild["guild_name"].casefold()) != (
            export.region,
            export.ruleset,
            export.guild_name.casefold(),
        ):
            raise ValueError("Export guild scope does not match the configured guild")

        if (
            isinstance(export, RetailNoteExport)
            and guild["realm_slug"] != export.guild_realm_slug
        ):
            raise ValueError("Export guild realm does not match the configured guild")

        digest = _digest(export)
        existing = await conn.fetchrow(
            f"""SELECT {_IMPORT_FIELDS} FROM guild_identity.guild_note_imports
                WHERE guild_id = $1 AND payload_digest = $2""",
            guild["id"],
            digest,
        )
        if existing:
            if installation_id is not None:
                await record_event(
                    conn,
                    installation_id,
                    "upload",
                    receipt_id=existing["id"],
                    detail="replay",
                )
            return dict(existing, replay=True)

        notes_by_key = {note.character_key: note for note in export.notes}
        keys = list(notes_by_key)
        observations = {
            row["character_key"]: row
            for row in await conn.fetch(
                """
                SELECT character_key, public_note, display_name, exported_at
                FROM guild_identity.guild_note_observations
                WHERE guild_id = $1 AND character_key = ANY($2::varchar[])
                """,
                guild["id"],
                keys,
            )
        }

        updates = []
        names = []
        unchanged = stale = conflicting = 0
        for key, entry in notes_by_key.items():
            note = entry.public_note
            previous = observations.get(key)
            if previous and previous["exported_at"] > export.exported_at:
                stale += 1
            elif previous and previous["exported_at"] == export.exported_at:
                if previous["public_note"] == note:
                    unchanged += 1
                    if entry.display_name and previous["display_name"] is None:
                        names.append((guild["id"], key, entry.display_name))
                else:
                    conflicting += 1
            else:
                updates.append(
                    (guild["id"], key, note, export.exported_at, entry.display_name)
                )

        if updates:
            await conn.executemany(
                """
                INSERT INTO guild_identity.guild_note_observations
                    (guild_id, character_key, public_note, exported_at, imported_at, display_name)
                VALUES ($1, $2, $3, $4, now(), $5)
                ON CONFLICT (guild_id, character_key) DO UPDATE
                SET public_note = EXCLUDED.public_note, exported_at = EXCLUDED.exported_at,
                    imported_at = EXCLUDED.imported_at,
                    display_name = COALESCE(EXCLUDED.display_name, guild_note_observations.display_name)
                """,
                updates,
            )

        if names:
            await conn.executemany(
                """
                UPDATE guild_identity.guild_note_observations SET display_name = $3
                WHERE guild_id = $1 AND character_key = $2 AND display_name IS NULL
                """,
                names,
            )

        # The capture is guild-wide. Projection into the existing membership
        # model still uses an exact, independently verified identity.
        memberships = await conn.fetch(
            """
            SELECT m.character_id
            FROM guild_identity.guild_memberships m
            JOIN guild_identity.scoped_characters c ON c.id = m.character_id
            WHERE m.guild_id = $1 AND c.game = $2 AND c.region = $3 AND c.ruleset = $4
              AND m.verified_at <= now() AND m.removed_at IS NULL
              AND c.source_key = ANY($5::varchar[])
            FOR UPDATE OF m
            """,
            guild["id"],
            export.game,
            export.region,
            export.ruleset,
            keys,
        )
        if memberships:
            await conn.execute(
                """
                UPDATE guild_identity.guild_memberships m
                SET public_note = o.public_note, note_exported_at = o.exported_at,
                    note_imported_at = o.imported_at
                FROM guild_identity.scoped_characters c,
                     guild_identity.guild_note_observations o
                WHERE m.guild_id = $1 AND m.character_id = c.id
                  AND m.character_id = ANY($2::int[])
                  AND o.guild_id = m.guild_id AND o.character_key = c.source_key
                  AND (m.note_exported_at IS NULL OR m.note_exported_at < o.exported_at)
                """,
                guild["id"],
                [member["character_id"] for member in memberships],
            )
        result = await conn.fetchrow(
            f"""
            INSERT INTO guild_identity.guild_note_imports
                (guild_id, payload_digest, exported_at, roster_source, received, updated,
                 unchanged, unmatched, stale, conflicting, completed_at, installation_id, unlinked)
            VALUES ($1, $2, $3, $4, $5, $6, $7, 0, $8, $9, now(), $10, $11)
            RETURNING {_IMPORT_FIELDS}
            """,
            guild["id"],
            digest,
            export.exported_at,
            export.roster_source,
            len(export.notes),
            len(updates),
            unchanged,
            stale,
            conflicting,
            installation_id,
            len(export.notes) - len(memberships),
        )
        if installation_id is not None:
            await record_event(
                conn,
                installation_id,
                "upload",
                receipt_id=result["id"],
                detail="completed",
            )
        return dict(result, replay=False)


async def latest_forever_note_import(
    pool: asyncpg.Pool, scope_key: str, key: str | None
) -> dict | None:
    async with pool.acquire() as conn:
        guild = await _authorize(conn, scope_key, key)
        result = await conn.fetchrow(
            f"""SELECT {_IMPORT_FIELDS} FROM guild_identity.guild_note_imports
                WHERE guild_id = $1 ORDER BY completed_at DESC, id DESC LIMIT 1""",
            guild["id"],
        )
        return dict(result) if result else None


async def guild_observations(pool: asyncpg.Pool) -> list[asyncpg.Record]:
    return await pool.fetch(
        """
        SELECT g.scope_key, o.character_key,
               COALESCE(o.display_name, c.character_name || '-' || c.realm_name) AS display_name,
               o.public_note, o.exported_at
        FROM guild_identity.guild_note_observations o
        JOIN guild_identity.guild_scopes g ON g.id = o.guild_id
        LEFT JOIN guild_identity.scoped_characters c
          ON c.game=g.game AND c.region=g.region AND c.ruleset=g.ruleset
          AND c.source_key=o.character_key
        ORDER BY g.scope_key, COALESCE(o.display_name, c.character_name), o.character_key
        """
    )

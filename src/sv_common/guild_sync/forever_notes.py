"""Store public guild notes using verified game-scoped memberships."""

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

from sv_common.guild_sync.forever_installations import authorize_installation

ScopeKey = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,99}$")]
SourceKey = Annotated[str, StringConstraints(pattern=r"^Player-[A-Za-z0-9-]{1,73}$")]
ScopePart = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,63}$")]

_IMPORT_FIELDS = """
    id, exported_at, roster_source, received, updated, unchanged, unmatched,
    stale, conflicting, completed_at
"""


class ForeverGuildNote(BaseModel):
    model_config = ConfigDict(extra="forbid")

    character_key: SourceKey
    public_note: str = Field(max_length=1024)

    @field_validator("public_note")
    @classmethod
    def valid_note_text(cls, note: str) -> str:
        if "\0" in note:
            raise ValueError("A guild note cannot contain a null character")
        return note


class ForeverNoteExport(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_key: ScopeKey
    game: Literal["forever"]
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


async def _authorize(
    conn: asyncpg.Connection, scope_key: str, key: str | None, *, lock: bool = False
) -> asyncpg.Record:
    if not key:
        raise PermissionError
    guild = await conn.fetchrow(
        """
        SELECT id, game, region, ruleset, guild_name, notes_key_digest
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


def _digest(export: ForeverNoteExport) -> str:
    body = {
        "exported_at": export.exported_at.astimezone(UTC).isoformat(),
        "roster_source": export.roster_source,
        "notes": sorted(
            (note.character_key, note.public_note) for note in export.notes
        ),
    }
    return sha256(json.dumps(body, ensure_ascii=False).encode()).hexdigest()


async def apply_forever_notes(
    pool: asyncpg.Pool,
    export: ForeverNoteExport,
    key: str | None,
    *,
    installed: bool = False,
) -> dict:
    async with pool.acquire() as conn, conn.transaction():
        if installed:
            installation_id, guild = await authorize_installation(
                conn, export.scope_key, key
            )
        else:
            installation_id = None
            guild = await _authorize(conn, export.scope_key, key, lock=True)
        if (guild["region"], guild["ruleset"], guild["guild_name"].casefold()) != (
            export.region,
            export.ruleset,
            export.guild_name.casefold(),
        ):
            raise ValueError("Export guild scope does not match the configured guild")

        digest = _digest(export)
        existing = await conn.fetchrow(
            f"""SELECT {_IMPORT_FIELDS} FROM guild_identity.guild_note_imports
                WHERE guild_id = $1 AND payload_digest = $2""",
            guild["id"],
            digest,
        )
        if existing:
            return dict(existing, replay=True)

        notes_by_key = {note.character_key: note.public_note for note in export.notes}
        memberships = await conn.fetch(
            """
            SELECT c.id, c.source_key, m.public_note, m.note_exported_at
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
            list(notes_by_key),
        )

        updates = []
        unchanged = stale = conflicting = 0
        for member in memberships:
            note = notes_by_key[member["source_key"]]
            previous = member["note_exported_at"]
            if previous and previous > export.exported_at:
                stale += 1
            elif previous == export.exported_at:
                if member["public_note"] == note:
                    unchanged += 1
                else:
                    conflicting += 1
            else:
                updates.append((guild["id"], member["id"], note, export.exported_at))

        if updates:
            await conn.executemany(
                """
                UPDATE guild_identity.guild_memberships
                SET public_note = $3, note_exported_at = $4, note_imported_at = now()
                WHERE guild_id = $1 AND character_id = $2
                """,
                updates,
            )
        result = await conn.fetchrow(
            f"""
            INSERT INTO guild_identity.guild_note_imports
                (guild_id, payload_digest, exported_at, roster_source, received, updated,
                 unchanged, unmatched, stale, conflicting, completed_at, installation_id)
            VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, now(), $11)
            RETURNING {_IMPORT_FIELDS}
            """,
            guild["id"],
            digest,
            export.exported_at,
            export.roster_source,
            len(export.notes),
            len(updates),
            unchanged,
            len(export.notes) - len(memberships),
            stale,
            conflicting,
            installation_id,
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

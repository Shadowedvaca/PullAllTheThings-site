"""Add scoped guild membership and public note import records.

Revision ID: forever_notes_scope
Revises: 0188
"""

import sqlalchemy as sa
from alembic import op

revision = "forever_notes_scope"
down_revision = "0188"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"


def upgrade():
    op.create_table(
        "guild_scopes",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("scope_key", sa.String(100), nullable=False, unique=True),
        sa.Column("game", sa.String(30), nullable=False),
        sa.Column("region", sa.String(16), nullable=False),
        sa.Column("ruleset", sa.String(64), nullable=False),
        sa.Column("guild_name", sa.String(100), nullable=False),
        sa.Column("notes_key_digest", sa.String(64)),
        sa.UniqueConstraint("game", "region", "ruleset", "guild_name"),
        schema=SCHEMA,
    )
    op.create_table(
        "scoped_characters",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column("game", sa.String(30), nullable=False),
        sa.Column("region", sa.String(16), nullable=False),
        sa.Column("ruleset", sa.String(64), nullable=False),
        sa.Column("source_key", sa.String(80), nullable=False),
        sa.Column("character_name", sa.String(50), nullable=False),
        sa.Column("realm_name", sa.String(100), nullable=False),
        sa.UniqueConstraint("game", "region", "ruleset", "source_key"),
        schema=SCHEMA,
    )
    op.create_table(
        "guild_memberships",
        sa.Column(
            "guild_id",
            sa.Integer,
            sa.ForeignKey("guild_identity.guild_scopes.id"),
            primary_key=True,
        ),
        sa.Column(
            "character_id",
            sa.Integer,
            sa.ForeignKey("guild_identity.scoped_characters.id"),
            primary_key=True,
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True)),
        sa.Column("removed_at", sa.DateTime(timezone=True)),
        sa.Column("public_note", sa.Text),
        sa.Column("note_exported_at", sa.DateTime(timezone=True)),
        sa.Column("note_imported_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.create_table(
        "guild_note_imports",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "guild_id",
            sa.Integer,
            sa.ForeignKey("guild_identity.guild_scopes.id"),
            nullable=False,
        ),
        sa.Column("payload_digest", sa.String(64), nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("roster_source", sa.String(20), nullable=False),
        sa.Column("received", sa.Integer, nullable=False),
        sa.Column("updated", sa.Integer, nullable=False),
        sa.Column("unchanged", sa.Integer, nullable=False),
        sa.Column("unmatched", sa.Integer, nullable=False),
        sa.Column("stale", sa.Integer, nullable=False),
        sa.Column("conflicting", sa.Integer, nullable=False),
        sa.Column("completed_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("guild_id", "payload_digest"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_guild_note_imports_completed",
        "guild_note_imports",
        ["guild_id", "completed_at"],
        schema=SCHEMA,
    )


def downgrade():
    op.drop_table("guild_note_imports", schema=SCHEMA)
    op.drop_table("guild_memberships", schema=SCHEMA)
    op.drop_table("scoped_characters", schema=SCHEMA)
    op.drop_table("guild_scopes", schema=SCHEMA)

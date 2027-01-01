"""Persist guild-wide Forever notes independently of verified player links."""

import sqlalchemy as sa
from alembic import op

revision = "forever_guild_note_observations"
down_revision = "forever_upload_devices"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"
TABLE = "guild_note_observations"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column(
            "guild_id",
            sa.Integer,
            sa.ForeignKey(f"{SCHEMA}.guild_scopes.id"),
            primary_key=True,
        ),
        sa.Column("character_key", sa.String(80), primary_key=True),
        sa.Column("display_name", sa.String(151)),
        sa.Column("public_note", sa.Text, nullable=False),
        sa.Column("exported_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("imported_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.add_column(
        "guild_note_imports",
        sa.Column("unlinked", sa.Integer),
        schema=SCHEMA,
    )
    # Preserve existing observations and their original timestamps before
    # accepting any replay of the previous membership-only payloads.
    op.execute(
        """
        INSERT INTO guild_identity.guild_note_observations
            (guild_id, character_key, public_note, exported_at, imported_at)
        SELECT g.id, c.source_key, m.public_note, m.note_exported_at, m.note_imported_at
        FROM guild_identity.guild_memberships m
        JOIN guild_identity.guild_scopes g ON g.id=m.guild_id
        JOIN guild_identity.scoped_characters c ON c.id=m.character_id
        WHERE g.game='forever' AND c.game=g.game AND c.region=g.region
          AND c.ruleset=g.ruleset AND m.public_note IS NOT NULL
          AND m.note_exported_at IS NOT NULL
        ON CONFLICT (guild_id, character_key) DO NOTHING
        """
    )


def downgrade():
    op.drop_column("guild_note_imports", "unlinked", schema=SCHEMA)
    op.drop_table(TABLE, schema=SCHEMA)

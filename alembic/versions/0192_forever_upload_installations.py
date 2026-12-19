"""Add independently revocable Forever upload installations."""

import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import UUID

from alembic import op

revision = "forever_upload_devices"
down_revision = "forever_rank_scope_merge"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"
TABLE = "forever_upload_installations"


def upgrade():
    op.create_table(
        TABLE,
        sa.Column("id", UUID(as_uuid=True), primary_key=True),
        sa.Column(
            "guild_id",
            sa.Integer,
            sa.ForeignKey(f"{SCHEMA}.guild_scopes.id"),
            nullable=False,
        ),
        sa.Column("label", sa.String(80), nullable=False),
        sa.Column("created_by", sa.Integer, nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("pairing_digest", sa.String(64)),
        sa.Column("pairing_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("credential_digest", sa.String(64)),
        sa.Column("paired_at", sa.DateTime(timezone=True)),
        sa.Column("revoked_at", sa.DateTime(timezone=True)),
        sa.Column("last_upload_at", sa.DateTime(timezone=True)),
        sa.Column("window_started_at", sa.DateTime(timezone=True)),
        sa.Column("window_uploads", sa.Integer, nullable=False, server_default="0"),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_forever_upload_installations_guild_id", TABLE, ["guild_id"], schema=SCHEMA
    )

    op.add_column(
        "guild_note_imports",
        sa.Column(
            "installation_id", UUID(as_uuid=True), sa.ForeignKey(f"{SCHEMA}.{TABLE}.id")
        ),
        schema=SCHEMA,
    )


def downgrade():
    op.drop_column("guild_note_imports", "installation_id", schema=SCHEMA)
    op.drop_table(TABLE, schema=SCHEMA)

"""Grant one GuildSync installation access to multiple configured guilds."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "shared_guildsync_pairing"
down_revision = "retail_guild_note_scopes"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"
INSTALLATIONS = "forever_upload_installations"
GRANTS = "guildsync_installation_guilds"


def upgrade():
    op.alter_column(INSTALLATIONS, "guild_id", nullable=True, schema=SCHEMA)
    op.create_table(
        GRANTS,
        sa.Column(
            "installation_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.{INSTALLATIONS}.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "guild_id",
            sa.Integer,
            sa.ForeignKey(f"{SCHEMA}.guild_scopes.id"),
            primary_key=True,
        ),
        schema=SCHEMA,
    )


def downgrade():
    # Never collapse an issued multi-guild permission to an arbitrary guild.
    # SET NOT NULL fails transactionally if shared pairings have been issued.
    op.alter_column(INSTALLATIONS, "guild_id", nullable=False, schema=SCHEMA)
    op.drop_table(GRANTS, schema=SCHEMA)

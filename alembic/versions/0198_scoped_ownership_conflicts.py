"""Retain disputed ownership evidence so it cannot establish guild rank."""

import sqlalchemy as sa
from alembic import op

revision = "scoped_ownership_conflicts"
down_revision = "scoped_blizzard_identity"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"
TABLE = "scoped_character_ownership"


def upgrade():
    op.add_column(
        TABLE, sa.Column("conflicted_at", sa.DateTime(timezone=True)), schema=SCHEMA
    )


def downgrade():
    op.execute(f"LOCK TABLE {SCHEMA}.{TABLE} IN ACCESS EXCLUSIVE MODE")
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM guild_identity.scoped_character_ownership
                WHERE conflicted_at IS NOT NULL
            ) THEN
                RAISE EXCEPTION 'Downgrade would lose a Battle.net ownership dispute';
            END IF;
        END $$;
        """
    )
    op.drop_column(TABLE, "conflicted_at", schema=SCHEMA)

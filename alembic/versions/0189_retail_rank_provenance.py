"""Persist Retail rank observations and website rank decisions."""

from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects.postgresql import JSONB


revision = "0189"
down_revision = "0188"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"


def upgrade():
    op.add_column(
        "wow_characters", sa.Column("wow_rank_observation", JSONB), schema=SCHEMA
    )
    op.add_column("players", sa.Column("wow_rank_decision", JSONB), schema=SCHEMA)
    op.add_column("sync_log", sa.Column("rank_guild", sa.String(160)), schema=SCHEMA)
    op.add_column(
        "sync_log",
        sa.Column("rank_observed_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.add_column("sync_log", sa.Column("rank_status", sa.String(20)), schema=SCHEMA)
    op.add_column("sync_log", sa.Column("rank_reason", sa.String(40)), schema=SCHEMA)
    op.create_index(
        "ix_sync_log_rank_guild_observed_at",
        "sync_log",
        ["rank_guild", "rank_observed_at"],
        schema=SCHEMA,
    )


def downgrade():
    op.drop_index(
        "ix_sync_log_rank_guild_observed_at", table_name="sync_log", schema=SCHEMA
    )
    for column in ("rank_reason", "rank_status", "rank_observed_at", "rank_guild"):
        op.drop_column("sync_log", column, schema=SCHEMA)
    op.drop_column("players", "wow_rank_decision", schema=SCHEMA)
    op.drop_column("wow_characters", "wow_rank_observation", schema=SCHEMA)

"""Add the guild's home realm to Retail upload scopes."""

import sqlalchemy as sa
from alembic import op

revision = "retail_guild_note_scopes"
down_revision = "forever_player_upload_keys"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"
OLD_UNIQUE = "guild_scopes_game_region_ruleset_guild_name_key"
SCOPED_UNIQUE = "uq_guild_scopes_name_realm"


def upgrade():
    op.add_column("guild_scopes", sa.Column("realm_slug", sa.String(64)), schema=SCHEMA)
    op.drop_constraint(OLD_UNIQUE, "guild_scopes", schema=SCHEMA, type_="unique")
    op.create_unique_constraint(
        SCOPED_UNIQUE,
        "guild_scopes",
        ["game", "region", "ruleset", "guild_name", "realm_slug"],
        schema=SCHEMA,
        postgresql_nulls_not_distinct=True,
    )
    op.create_check_constraint(
        "ck_guild_scopes_retail_realm",
        "guild_scopes",
        "realm_slug IS NULL OR (game = 'retail' AND ruleset = 'live' AND realm_slug ~ '^[a-z0-9][a-z0-9-]{0,63}$')",
        schema=SCHEMA,
    )


def downgrade():
    # Restore the old constraint before removing realm identities. If an active
    # dataset has same-named guilds on distinct realms, this fails without data loss.
    op.create_unique_constraint(
        OLD_UNIQUE,
        "guild_scopes",
        ["game", "region", "ruleset", "guild_name"],
        schema=SCHEMA,
    )
    op.drop_constraint(SCOPED_UNIQUE, "guild_scopes", schema=SCHEMA, type_="unique")
    op.drop_constraint(
        "ck_guild_scopes_retail_realm", "guild_scopes", schema=SCHEMA, type_="check"
    )
    op.drop_column("guild_scopes", "realm_slug", schema=SCHEMA)

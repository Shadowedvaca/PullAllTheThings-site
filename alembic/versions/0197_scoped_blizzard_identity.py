"""Store scoped Blizzard identities, observed ranks, and verified ownership."""

import sqlalchemy as sa
from alembic import op

revision = "scoped_blizzard_identity"
down_revision = "shared_guildsync_pairing"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"
CHARACTERS = "scoped_characters"
MEMBERSHIPS = "guild_memberships"
OWNERSHIP = "scoped_character_ownership"
SOURCE_UNIQUE = "scoped_characters_game_region_ruleset_source_key_key"
SOURCE_FIELDS = ["game", "region", "ruleset", "source_key"]


def upgrade():
    op.add_column(CHARACTERS, sa.Column("name", sa.String(75)), schema=SCHEMA)
    op.add_column(CHARACTERS, sa.Column("surname", sa.String(75)), schema=SCHEMA)
    op.add_column(CHARACTERS, sa.Column("realm_slug", sa.String(64)), schema=SCHEMA)
    op.add_column(
        CHARACTERS, sa.Column("blizzard_character_id", sa.BigInteger()), schema=SCHEMA
    )
    op.alter_column(
        CHARACTERS,
        "character_name",
        existing_type=sa.String(50),
        type_=sa.String(151),
        schema=SCHEMA,
    )
    op.alter_column(CHARACTERS, "realm_name", nullable=True, schema=SCHEMA)
    op.alter_column(CHARACTERS, "ruleset", nullable=True, schema=SCHEMA)
    op.drop_constraint(SOURCE_UNIQUE, CHARACTERS, type_="unique", schema=SCHEMA)
    op.create_unique_constraint(
        SOURCE_UNIQUE,
        CHARACTERS,
        SOURCE_FIELDS,
        schema=SCHEMA,
        postgresql_nulls_not_distinct=True,
    )
    op.create_check_constraint(
        "ck_scoped_character_game",
        CHARACTERS,
        "game IN ('retail', 'classic', 'forever')",
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_scoped_character_blizzard_fields",
        CHARACTERS,
        """blizzard_character_id IS NULL OR (
            blizzard_character_id > 0
            AND name IS NOT NULL AND length(btrim(name)) > 0
            AND (surname IS NULL OR length(btrim(surname)) > 0)
            AND (game <> 'retail' OR (
                realm_slug IS NOT NULL AND ruleset IS NULL AND surname IS NULL
            ))
            AND (game <> 'forever' OR (ruleset IS NOT NULL AND realm_slug IS NULL))
            AND character_name = concat_ws(' ', name, surname)
        )""",
        schema=SCHEMA,
    )
    op.create_index(
        "uq_scoped_character_blizzard_id",
        CHARACTERS,
        ["game", "region", "ruleset", "realm_slug", "blizzard_character_id"],
        unique=True,
        schema=SCHEMA,
        postgresql_nulls_not_distinct=True,
        postgresql_where=sa.text("blizzard_character_id IS NOT NULL"),
    )
    op.add_column(MEMBERSHIPS, sa.Column("roster_rank", sa.Integer()), schema=SCHEMA)
    op.add_column(
        MEMBERSHIPS,
        sa.Column("rank_observed_at", sa.DateTime(timezone=True)),
        schema=SCHEMA,
    )
    op.create_check_constraint(
        "ck_guild_membership_roster_rank",
        MEMBERSHIPS,
        """(roster_rank IS NULL AND rank_observed_at IS NULL)
        OR (roster_rank IS NOT NULL AND roster_rank >= 0 AND rank_observed_at IS NOT NULL)""",
        schema=SCHEMA,
    )
    op.create_table(
        OWNERSHIP,
        sa.Column(
            "character_id",
            sa.Integer(),
            sa.ForeignKey(f"{SCHEMA}.{CHARACTERS}.id", ondelete="CASCADE"),
            primary_key=True,
        ),
        sa.Column(
            "battlenet_account_id",
            sa.Integer(),
            sa.ForeignKey(f"{SCHEMA}.battlenet_accounts.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("verified_at", sa.DateTime(timezone=True), nullable=False),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_scoped_character_ownership_account",
        OWNERSHIP,
        ["battlenet_account_id"],
        schema=SCHEMA,
    )


def downgrade():
    # Lock before checking so an import cannot write evidence between the check and DDL.
    op.execute(
        f"LOCK TABLE {SCHEMA}.{CHARACTERS}, {SCHEMA}.{MEMBERSHIPS}, {SCHEMA}.{OWNERSHIP}"
        " IN ACCESS EXCLUSIVE MODE"
    )
    op.execute(
        """
        DO $$
        BEGIN
            IF EXISTS (
                SELECT 1 FROM guild_identity.scoped_characters
                WHERE name IS NOT NULL OR surname IS NOT NULL OR realm_slug IS NOT NULL
                    OR blizzard_character_id IS NOT NULL OR realm_name IS NULL
                    OR ruleset IS NULL OR length(character_name) > 50
            ) OR EXISTS (
                SELECT 1 FROM guild_identity.guild_memberships WHERE roster_rank IS NOT NULL
            ) OR EXISTS (
                SELECT 1 FROM guild_identity.scoped_character_ownership
            ) THEN
                RAISE EXCEPTION 'Downgrade would discard scoped Blizzard character or guild data';
            END IF;
        END $$;
        """
    )
    op.drop_table(OWNERSHIP, schema=SCHEMA)
    op.drop_constraint(
        "ck_guild_membership_roster_rank", MEMBERSHIPS, type_="check", schema=SCHEMA
    )
    op.drop_column(MEMBERSHIPS, "rank_observed_at", schema=SCHEMA)
    op.drop_column(MEMBERSHIPS, "roster_rank", schema=SCHEMA)
    op.drop_index(
        "uq_scoped_character_blizzard_id", table_name=CHARACTERS, schema=SCHEMA
    )
    for constraint in (
        "ck_scoped_character_blizzard_fields",
        "ck_scoped_character_game",
    ):
        op.drop_constraint(constraint, CHARACTERS, type_="check", schema=SCHEMA)
    op.drop_constraint(SOURCE_UNIQUE, CHARACTERS, type_="unique", schema=SCHEMA)
    op.alter_column(
        CHARACTERS,
        "character_name",
        existing_type=sa.String(151),
        type_=sa.String(50),
        schema=SCHEMA,
    )
    op.alter_column(CHARACTERS, "realm_name", nullable=False, schema=SCHEMA)
    op.alter_column(CHARACTERS, "ruleset", nullable=False, schema=SCHEMA)
    op.create_unique_constraint(SOURCE_UNIQUE, CHARACTERS, SOURCE_FIELDS, schema=SCHEMA)
    for column in ("blizzard_character_id", "realm_slug", "surname", "name"):
        op.drop_column(CHARACTERS, column, schema=SCHEMA)

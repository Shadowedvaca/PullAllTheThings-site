"""Associate upload installations with players and retain their activity history."""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects.postgresql import UUID

revision = "forever_player_upload_keys"
down_revision = "forever_guild_note_observations"
branch_labels = None
depends_on = None

SCHEMA = "guild_identity"


def upgrade():
    op.add_column(
        "forever_upload_installations",
        sa.Column(
            "assigned_player_id",
            sa.Integer,
            sa.ForeignKey(f"{SCHEMA}.players.id", ondelete="SET NULL"),
        ),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_forever_upload_installations_player",
        "forever_upload_installations",
        ["assigned_player_id"],
        schema=SCHEMA,
    )
    op.create_table(
        "forever_upload_events",
        sa.Column("id", sa.Integer, primary_key=True),
        sa.Column(
            "installation_id",
            UUID(as_uuid=True),
            sa.ForeignKey(f"{SCHEMA}.forever_upload_installations.id"),
            nullable=False,
        ),
        sa.Column("event_type", sa.String(20), nullable=False),
        sa.Column(
            "occurred_at",
            sa.DateTime(timezone=True),
            nullable=False,
            server_default=sa.func.now(),
        ),
        sa.Column("player_id", sa.Integer),
        sa.Column("player_name", sa.String(255)),
        sa.Column("actor_player_id", sa.Integer),
        sa.Column(
            "receipt_id", sa.Integer, sa.ForeignKey(f"{SCHEMA}.guild_note_imports.id")
        ),
        sa.Column("detail", sa.String(80)),
        schema=SCHEMA,
    )
    op.create_index(
        "ix_forever_upload_events_recent",
        "forever_upload_events",
        ["occurred_at", "id"],
        schema=SCHEMA,
    )
    op.execute("""
        INSERT INTO guild_identity.forever_upload_events
            (installation_id, event_type, occurred_at, actor_player_id)
        SELECT i.id, event.kind, event.at, event.actor
        FROM guild_identity.forever_upload_installations i
        CROSS JOIN LATERAL (VALUES
            ('issued', i.created_at, i.created_by),
            ('paired', i.paired_at, NULL::integer),
            ('revoked', i.revoked_at, NULL::integer)
        ) AS event(kind, at, actor)
        WHERE event.at IS NOT NULL
    """)
    op.execute("""
        INSERT INTO guild_identity.forever_upload_events
            (installation_id, event_type, occurred_at, receipt_id, detail)
        SELECT installation_id, 'upload', completed_at, id, 'completed'
        FROM guild_identity.guild_note_imports WHERE installation_id IS NOT NULL
    """)
    # A deleted player cannot leave a credential active without its owner.
    # Preserve the historical attribution and revoke in the deletion transaction.
    op.execute("""
        CREATE FUNCTION guild_identity.revoke_deleted_player_upload_keys()
        RETURNS trigger LANGUAGE plpgsql AS $$
        BEGIN
            WITH removed AS (
                UPDATE guild_identity.forever_upload_installations
                SET revoked_at=now(), pairing_digest=NULL, credential_digest=NULL
                WHERE assigned_player_id=OLD.id AND revoked_at IS NULL
                RETURNING id
            )
            INSERT INTO guild_identity.forever_upload_events
                (installation_id, event_type, player_id, player_name, detail)
            SELECT id, 'revoked', OLD.id, OLD.display_name, 'player removed'
            FROM removed;
            RETURN OLD;
        END;
        $$
    """)
    op.execute("""
        CREATE TRIGGER revoke_deleted_player_upload_keys
        BEFORE DELETE ON guild_identity.players
        FOR EACH ROW EXECUTE FUNCTION guild_identity.revoke_deleted_player_upload_keys()
    """)


def downgrade():
    op.execute(
        "DROP TRIGGER revoke_deleted_player_upload_keys ON guild_identity.players"
    )
    op.execute("DROP FUNCTION guild_identity.revoke_deleted_player_upload_keys()")
    op.drop_table("forever_upload_events", schema=SCHEMA)
    op.drop_index(
        "ix_forever_upload_installations_player",
        table_name="forever_upload_installations",
        schema=SCHEMA,
    )
    op.drop_column("forever_upload_installations", "assigned_player_id", schema=SCHEMA)

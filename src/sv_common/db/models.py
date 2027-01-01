"""SQLAlchemy ORM models for the guild platform.

common schema: guild_ranks, users, auth_sessions, discord_config, invite_codes,
               site_config, rank_wow_mapping, error_log, guide_sites
patt schema: campaigns, campaign_entries, votes, campaign_results,
             contest_agent_log, guild_quotes, guild_quote_titles, quote_subjects,
             player_availability, raid_seasons, raid_events, raid_attendance,
             recurring_events, voice_attendance_log, spec_wheel_rolls
guild_identity schema: roles, classes, specializations, players,
                       wow_characters, discord_users, player_characters,
                       player_note_aliases, audit_issues, sync_log,
                       onboarding_sessions, character_raid_progress,
                       character_mythic_plus, tracked_achievements,
                       character_achievements, progression_snapshots,
                       raiderio_profiles, wcl_config, character_parses,
                       raid_reports, character_report_parses,
                       tracked_items, item_price_history
"""

from datetime import date, datetime, time
from decimal import Decimal
from typing import Optional
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Boolean,
    CheckConstraint,
    Date,
    Float,
    ForeignKey,
    Integer,
    Index,
    Numeric,
    String,
    Text,
    text,
    Time,
    UniqueConstraint,
    func,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TIMESTAMP, UUID as PgUUID


class Base(DeclarativeBase):
    pass


# ---------------------------------------------------------------------------
# common schema
# ---------------------------------------------------------------------------


class GuildRank(Base):
    __tablename__ = "guild_ranks"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    level: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    scheduling_weight: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    discord_role_id: Mapped[Optional[str]] = mapped_column(String(20))
    description: Mapped[Optional[str]] = mapped_column(Text)
    wow_rank_index: Mapped[Optional[int]] = mapped_column(Integer, unique=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class User(Base):
    __tablename__ = "users"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    email: Mapped[Optional[str]] = mapped_column(String(255), unique=True)
    phone: Mapped[Optional[str]] = mapped_column(String(20))
    password_hash: Mapped[str] = mapped_column(String(255), nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, default=True)
    last_active_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_login_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    login_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    player: Mapped[Optional["Player"]] = relationship(back_populates="website_user")
    auth_sessions: Mapped[list["AuthSession"]] = relationship(
        back_populates="user", cascade="all, delete-orphan"
    )


class AuthSession(Base):
    """One independently revocable PATT website/API login session."""

    __tablename__ = "auth_sessions"
    __table_args__ = (
        CheckConstraint("expires_at > issued_at", name="ck_auth_sessions_expiry"),
        CheckConstraint(
            "(revoked_at IS NULL) = (revoked_reason IS NULL)",
            name="ck_auth_sessions_revocation_pair",
        ),
        {"schema": "common"},
    )

    id: Mapped[str] = mapped_column(String(36), primary_key=True)
    user_id: Mapped[int] = mapped_column(
        ForeignKey("common.users.id", ondelete="CASCADE"), nullable=False
    )
    rank_level_at_issue: Mapped[int] = mapped_column(Integer, nullable=False)
    issued_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    revoked_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    revoked_reason: Mapped[Optional[str]] = mapped_column(String(50))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    user: Mapped["User"] = relationship(back_populates="auth_sessions")


class ScreenPermission(Base):
    """DB-driven Settings nav — maps screen keys to minimum rank levels."""

    __tablename__ = "screen_permissions"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    screen_key: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    url_path: Mapped[str] = mapped_column(String(100), nullable=False)
    category: Mapped[str] = mapped_column(String(50), nullable=False)
    category_label: Mapped[str] = mapped_column(String(100), nullable=False)
    category_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    nav_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    min_rank_level: Mapped[int] = mapped_column(Integer, nullable=False, server_default="4")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class DiscordConfig(Base):
    __tablename__ = "discord_config"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_discord_id: Mapped[str] = mapped_column(String(20), nullable=False)
    role_sync_interval_hours: Mapped[int] = mapped_column(Integer, default=24)
    default_announcement_channel_id: Mapped[Optional[str]] = mapped_column(String(20))
    last_role_sync_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    bot_dm_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    feature_invite_dm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    feature_onboarding_dm: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # Raid-Helper config (Phase 3.1)
    raid_helper_api_key: Mapped[Optional[str]] = mapped_column(String(200))
    raid_helper_server_id: Mapped[Optional[str]] = mapped_column(String(25))
    raid_creator_discord_id: Mapped[Optional[str]] = mapped_column(String(25))
    raid_channel_id: Mapped[Optional[str]] = mapped_column(String(25))
    raid_voice_channel_id: Mapped[Optional[str]] = mapped_column(String(25))
    raid_default_template_id: Mapped[Optional[str]] = mapped_column(
        String(50), server_default="wowretail2"
    )
    audit_channel_id: Mapped[Optional[str]] = mapped_column(String(25))
    raid_event_timezone: Mapped[Optional[str]] = mapped_column(
        String(50), server_default="America/New_York"
    )
    raid_default_start_time: Mapped[Optional[str]] = mapped_column(
        String(5), server_default="21:00"
    )
    raid_default_duration_minutes: Mapped[Optional[int]] = mapped_column(
        Integer, server_default="120"
    )
    bot_token_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    # Phase 4.7 — Voice Attendance config
    attendance_min_pct: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="75"
    )
    attendance_late_grace_min: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="10"
    )
    attendance_early_leave_min: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="10"
    )
    attendance_trailing_events: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="8"
    )
    attendance_habitual_window: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="5"
    )
    attendance_habitual_threshold: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="3"
    )
    attendance_feature_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    # Hotfix: landing zone channel for DMs-closed members
    landing_zone_channel_id: Mapped[Optional[str]] = mapped_column(String(25))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class SiteConfig(Base):
    """Single-row guild configuration table."""

    __tablename__ = "site_config"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_name: Mapped[str] = mapped_column(String(100), default="My Guild")
    guild_tagline: Mapped[Optional[str]] = mapped_column(String(255))
    guild_mission: Mapped[Optional[str]] = mapped_column(Text)
    discord_invite_url: Mapped[Optional[str]] = mapped_column(String(255))
    accent_color_hex: Mapped[str] = mapped_column(String(7), default="#d4a84b")
    realm_display_name: Mapped[Optional[str]] = mapped_column(String(50))
    home_realm_slug: Mapped[Optional[str]] = mapped_column(String(50))
    guild_name_slug: Mapped[Optional[str]] = mapped_column(String(100))
    logo_url: Mapped[Optional[str]] = mapped_column(String(500))
    enable_guild_quotes: Mapped[bool] = mapped_column(Boolean, default=False)
    enable_contests: Mapped[bool] = mapped_column(Boolean, default=True)
    enable_onboarding: Mapped[bool] = mapped_column(Boolean, default=True)
    setup_complete: Mapped[bool] = mapped_column(Boolean, default=False)
    blizzard_client_id: Mapped[Optional[str]] = mapped_column(String(100))
    blizzard_client_secret_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    current_mplus_season_id: Mapped[Optional[int]] = mapped_column(Integer)
    connected_realm_id: Mapped[Optional[int]] = mapped_column(Integer)
    active_connected_realm_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, server_default="{}"
    )
    # Phase 1.7-A — daily BIS email + patch probe
    bis_encounter_count: Mapped[Optional[int]] = mapped_column(Integer)
    bis_report_email: Mapped[Optional[str]] = mapped_column(String(255))
    smtp_host: Mapped[Optional[str]] = mapped_column(String(255))
    smtp_port: Mapped[Optional[int]] = mapped_column(Integer, server_default="587")
    smtp_user: Mapped[Optional[str]] = mapped_column(String(255))
    smtp_password_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    smtp_from_address: Mapped[Optional[str]] = mapped_column(String(255))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )


class RankWowMapping(Base):
    """Maps WoW in-game rank indices (0–9) to platform rank IDs."""

    __tablename__ = "rank_wow_mapping"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wow_rank_index: Mapped[int] = mapped_column(Integer, unique=True)
    guild_rank_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("common.guild_ranks.id")
    )

    guild_rank: Mapped["GuildRank"] = relationship()


class InviteCode(Base):
    __tablename__ = "invite_codes"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    code: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)
    player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id")
    )
    created_by_player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id")
    )
    used_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    generated_by: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default="manual"
    )
    onboarding_session_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.onboarding_sessions.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped[Optional["Player"]] = relationship(
        back_populates="invite_codes", foreign_keys=[player_id]
    )
    created_by_player: Mapped[Optional["Player"]] = relationship(
        back_populates="created_invite_codes", foreign_keys=[created_by_player_id]
    )


class ErrorLog(Base):
    """Centralised error catalogue — portable across projects."""

    __tablename__ = "error_log"
    __table_args__ = {"schema": "common"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    issue_type: Mapped[str] = mapped_column(String(80), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, server_default="warning")
    source_module: Mapped[Optional[str]] = mapped_column(String(80))
    identifier: Mapped[Optional[str]] = mapped_column(String(255))
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[Optional[dict]] = mapped_column(JSONB)
    issue_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="1")
    first_occurred_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    last_occurred_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    resolved_by: Mapped[Optional[str]] = mapped_column(String(80))


class FeedbackSubmission(Base):
    """Client-side feedback record. PII lives here; Hub receives only de-identified payload."""

    __tablename__ = "feedback_submissions"
    __table_args__ = {"schema": "common"}

    id:                    Mapped[int]            = mapped_column(Integer, primary_key=True)
    program_name:          Mapped[str]            = mapped_column(String(80), nullable=False)
    submitted_at:          Mapped[datetime]       = mapped_column(
                               TIMESTAMP(timezone=True), server_default=func.now()
                           )
    is_authenticated_user: Mapped[bool]           = mapped_column(Boolean, nullable=False, server_default="false")
    is_anonymous:          Mapped[bool]           = mapped_column(Boolean, nullable=False, server_default="false")
    contact_info:          Mapped[Optional[str]]  = mapped_column(String(255))
    privacy_token:         Mapped[Optional[str]]  = mapped_column(String(64))
    score:                 Mapped[Optional[int]]  = mapped_column(Integer)
    raw_feedback:          Mapped[str]            = mapped_column(Text, nullable=False)
    hub_feedback_id:       Mapped[Optional[int]]  = mapped_column(Integer)
    hub_synced_at:         Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))


class GuideSite(Base):
    """External guide site config row — drives badge rendering on My Characters."""

    __tablename__ = "guide_sites"
    __table_args__ = {"schema": "common"}

    id:                 Mapped[int]           = mapped_column(Integer, primary_key=True)
    name:               Mapped[str]           = mapped_column(String(50), nullable=False)
    badge_label:        Mapped[str]           = mapped_column(String(50), nullable=False)
    url_template:       Mapped[str]           = mapped_column(Text, nullable=False)
    role_dps_slug:      Mapped[str]           = mapped_column(String(20), nullable=False)
    role_tank_slug:     Mapped[str]           = mapped_column(String(20), nullable=False)
    role_healer_slug:   Mapped[str]           = mapped_column(String(20), nullable=False)
    slug_separator:     Mapped[str]           = mapped_column(String(1), nullable=False, default="-")
    badge_bg_color:     Mapped[str]           = mapped_column(String(7), nullable=False)
    badge_text_color:   Mapped[str]           = mapped_column(String(7), nullable=False)
    badge_border_color: Mapped[Optional[str]] = mapped_column(String(7))
    enabled:            Mapped[bool]          = mapped_column(Boolean, nullable=False)
    sort_order:         Mapped[int]           = mapped_column(Integer, nullable=False)


# ---------------------------------------------------------------------------
# patt schema
# ---------------------------------------------------------------------------


class Campaign(Base):
    __tablename__ = "campaigns"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    type: Mapped[str] = mapped_column(String(20), default="ranked_choice")
    picks_per_voter: Mapped[int] = mapped_column(Integer, default=3)
    min_rank_to_vote: Mapped[int] = mapped_column(Integer, nullable=False)
    min_rank_to_view: Mapped[Optional[int]] = mapped_column(Integer)
    start_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    duration_hours: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(20), default="draft")
    early_close_if_all_voted: Mapped[bool] = mapped_column(Boolean, default=True)
    discord_channel_id: Mapped[Optional[str]] = mapped_column(String(20))
    agent_enabled: Mapped[bool] = mapped_column(Boolean, default=True)
    agent_chattiness: Mapped[str] = mapped_column(String(10), default="normal")
    created_by_player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )

    created_by_player: Mapped[Optional["Player"]] = relationship(
        back_populates="campaigns_created"
    )
    entries: Mapped[list["CampaignEntry"]] = relationship(back_populates="campaign")
    votes: Mapped[list["Vote"]] = relationship(back_populates="campaign")
    results: Mapped[list["CampaignResult"]] = relationship(back_populates="campaign")
    agent_log: Mapped[list["ContestAgentLog"]] = relationship(back_populates="campaign")


class CampaignEntry(Base):
    __tablename__ = "campaign_entries"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.campaigns.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[Optional[str]] = mapped_column(Text)
    image_url: Mapped[Optional[str]] = mapped_column(Text)
    sort_order: Mapped[int] = mapped_column(Integer, default=0)
    player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    campaign: Mapped[Campaign] = relationship(back_populates="entries")
    votes: Mapped[list["Vote"]] = relationship(back_populates="entry")
    result: Mapped[Optional["CampaignResult"]] = relationship(back_populates="entry")


class Vote(Base):
    __tablename__ = "votes"
    __table_args__ = (
        UniqueConstraint("campaign_id", "player_id", "rank"),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.campaigns.id", ondelete="CASCADE"), nullable=False
    )
    player_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id"), nullable=False
    )
    entry_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.campaign_entries.id"), nullable=False
    )
    rank: Mapped[int] = mapped_column(Integer, nullable=False)
    voted_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    campaign: Mapped[Campaign] = relationship(back_populates="votes")
    player: Mapped["Player"] = relationship(back_populates="votes")
    entry: Mapped[CampaignEntry] = relationship(back_populates="votes")


class CampaignResult(Base):
    __tablename__ = "campaign_results"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.campaigns.id", ondelete="CASCADE"), nullable=False
    )
    entry_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.campaign_entries.id"), nullable=False
    )
    first_place_count: Mapped[int] = mapped_column(Integer, default=0)
    second_place_count: Mapped[int] = mapped_column(Integer, default=0)
    third_place_count: Mapped[int] = mapped_column(Integer, default=0)
    weighted_score: Mapped[int] = mapped_column(Integer, default=0)
    final_rank: Mapped[Optional[int]] = mapped_column(Integer)
    calculated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    campaign: Mapped[Campaign] = relationship(back_populates="results")
    entry: Mapped[CampaignEntry] = relationship(back_populates="result")


class ContestAgentLog(Base):
    __tablename__ = "contest_agent_log"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    campaign_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.campaigns.id", ondelete="CASCADE"), nullable=False
    )
    event_type: Mapped[str] = mapped_column(String(50), nullable=False)
    message: Mapped[str] = mapped_column(Text, nullable=False)
    discord_message_id: Mapped[Optional[str]] = mapped_column(String(20))
    posted_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    campaign: Mapped[Campaign] = relationship(back_populates="agent_log")


class QuoteSubject(Base):
    """A guild member who has a personal quote collection and Discord slash command."""

    __tablename__ = "quote_subjects"
    __table_args__ = (
        CheckConstraint(
            "command_slug ~ '^[a-z][a-z0-9_-]{0,30}$'",
            name="quote_subjects_slug_format",
        ),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.players.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    command_slug: Mapped[str] = mapped_column(String(32), nullable=False, unique=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    active: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped["Player"] = relationship("Player", foreign_keys=[player_id])
    quotes: Mapped[list["GuildQuote"]] = relationship(
        "GuildQuote", back_populates="subject", cascade="all, delete-orphan"
    )
    titles: Mapped[list["GuildQuoteTitle"]] = relationship(
        "GuildQuoteTitle", back_populates="subject", cascade="all, delete-orphan"
    )


class GuildQuote(Base):
    __tablename__ = "guild_quotes"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("patt.quote_subjects.id", ondelete="CASCADE"), nullable=True
    )
    quote: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    subject: Mapped[Optional["QuoteSubject"]] = relationship(
        "QuoteSubject", back_populates="quotes", foreign_keys=[subject_id]
    )


class GuildQuoteTitle(Base):
    __tablename__ = "guild_quote_titles"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    subject_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("patt.quote_subjects.id", ondelete="CASCADE"), nullable=True
    )
    title: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    subject: Mapped[Optional["QuoteSubject"]] = relationship(
        "QuoteSubject", back_populates="titles", foreign_keys=[subject_id]
    )


class PlayerAvailability(Base):
    """Player raid availability: time windows per day of week (0=Mon … 6=Sun)."""

    __tablename__ = "player_availability"
    __table_args__ = (
        CheckConstraint("day_of_week BETWEEN 0 AND 6", name="ck_player_availability_day_range"),
        CheckConstraint(
            "available_hours > 0 AND available_hours <= 16",
            name="ck_player_availability_hours",
        ),
        UniqueConstraint("player_id", "day_of_week", name="uq_player_availability_player_day"),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id"), nullable=False
    )
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)
    earliest_start: Mapped[time] = mapped_column(Time, nullable=False)
    available_hours: Mapped[Decimal] = mapped_column(Numeric(3, 1), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped["Player"] = relationship(back_populates="availability")


class RaidSeason(Base):
    """A WoW content season (e.g. Midnight Season 1)."""

    __tablename__ = "raid_seasons"
    __table_args__ = (
        Index(
            "uq_raid_seasons_one_active",
            "is_active",
            unique=True,
            postgresql_where=text("is_active"),
        ),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    expansion_name: Mapped[Optional[str]] = mapped_column(String(50), nullable=True)
    season_number: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    start_date: Mapped[date] = mapped_column(Date, nullable=False)
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    is_new_expansion: Mapped[bool] = mapped_column(Boolean, server_default="false")
    blizzard_mplus_season_id: Mapped[Optional[int]] = mapped_column(Integer)
    current_raid_ids: Mapped[Optional[list[int]]] = mapped_column(ARRAY(Integer), nullable=True)
    current_instance_ids: Mapped[Optional[list[int]]] = mapped_column(ARRAY(Integer), nullable=True)
    tier_set_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, server_default="{}"
    )
    quality_ilvl_map: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    crafted_ilvl_map: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    events: Mapped[list["RaidEvent"]] = relationship(back_populates="season")

    @property
    def display_name(self) -> str:
        if self.expansion_name and self.season_number is not None:
            return f"{self.expansion_name} Season {self.season_number}"
        return self.expansion_name or "Unknown Season"


class SpecWheelRoll(Base):
    """A player's first/latest spec-wheel results for one seasonal slot."""

    __tablename__ = "spec_wheel_rolls"
    __table_args__ = (
        UniqueConstraint(
            "player_id",
            "season_id",
            "slot",
            name="uq_spec_wheel_rolls_player_season_slot",
        ),
        CheckConstraint("slot IN ('main', 'offspec')", name="ck_spec_wheel_rolls_slot"),
        CheckConstraint("roll_count >= 1", name="ck_spec_wheel_rolls_count"),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.players.id", ondelete="CASCADE"),
        nullable=False,
    )
    season_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.raid_seasons.id", ondelete="CASCADE"), nullable=False
    )
    slot: Mapped[str] = mapped_column(String(10), nullable=False)
    first_spec_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ref.specializations.id"), nullable=False
    )
    first_rolled_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), nullable=False
    )
    latest_spec_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ref.specializations.id"), nullable=False
    )
    latest_rolled_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), nullable=False
    )
    roll_count: Mapped[int] = mapped_column(
        Integer, nullable=False, server_default="1"
    )


class RaidEvent(Base):
    """A single scheduled raid night."""

    __tablename__ = "raid_events"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    season_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("patt.raid_seasons.id")
    )
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    event_date: Mapped[date] = mapped_column(Date, nullable=False)
    start_time_utc: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    end_time_utc: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), nullable=False)
    raid_helper_event_id: Mapped[Optional[str]] = mapped_column(String(30))
    discord_channel_id: Mapped[Optional[str]] = mapped_column(String(25))
    log_url: Mapped[Optional[str]] = mapped_column(String(500))
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_by_player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id")
    )
    # Phase 3.4 additions
    recurring_event_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("patt.recurring_events.id"), nullable=True
    )
    auto_booked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    raid_helper_payload: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    # Phase 4.7 — Voice Attendance
    voice_channel_id: Mapped[Optional[str]] = mapped_column(String(25), nullable=True)
    voice_tracking_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    attendance_processed_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    is_deleted: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    season: Mapped[Optional[RaidSeason]] = relationship(back_populates="events")
    recurring_event: Mapped[Optional["RecurringEvent"]] = relationship(
        foreign_keys=[recurring_event_id]
    )
    attendance: Mapped[list["RaidAttendance"]] = relationship(back_populates="event")


class RaidAttendance(Base):
    """Who signed up and who actually attended a raid event."""

    __tablename__ = "raid_attendance"
    __table_args__ = (
        UniqueConstraint("event_id", "player_id", name="uq_attendance_event_player"),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.raid_events.id"), nullable=False
    )
    player_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id"), nullable=False
    )
    signed_up: Mapped[bool] = mapped_column(Boolean, server_default="false")
    attended: Mapped[bool] = mapped_column(Boolean, server_default="false")
    character_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id")
    )
    noted_absence: Mapped[bool] = mapped_column(Boolean, server_default="false")
    source: Mapped[str] = mapped_column(String(20), server_default="manual")
    # Phase 4.7 — Voice timing fields
    minutes_present: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    first_join_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    last_leave_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    joined_late: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    left_early: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    event: Mapped[RaidEvent] = relationship(back_populates="attendance")
    player: Mapped["Player"] = relationship()
    character: Mapped[Optional["WowCharacter"]] = relationship()


class RecurringEvent(Base):
    """Event-day configuration: drives front page schedule, raid tools, and auto-booking."""

    __tablename__ = "recurring_events"
    __table_args__ = (
        CheckConstraint("day_of_week BETWEEN 0 AND 6", name="ck_recurring_events_day_range"),
        {"schema": "patt"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    label: Mapped[str] = mapped_column(String(100), nullable=False)
    event_type: Mapped[str] = mapped_column(String(30), nullable=False, server_default="raid")
    day_of_week: Mapped[int] = mapped_column(Integer, nullable=False)
    default_start_time: Mapped[time] = mapped_column(Time, nullable=False)
    default_duration_minutes: Mapped[int] = mapped_column(Integer, nullable=False, server_default="120")
    discord_channel_id: Mapped[Optional[str]] = mapped_column(String(25))
    raid_helper_template_id: Mapped[Optional[str]] = mapped_column(
        String(50), server_default="wowretail2"
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    display_on_public: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now(), onupdate=func.now()
    )


# ---------------------------------------------------------------------------
# guild_identity schema — reference tables
# ---------------------------------------------------------------------------


class Role(Base):
    """Combat role reference: Tank, Healer, Melee DPS, Ranged DPS."""

    __tablename__ = "roles"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(20), nullable=False, unique=True)

    specializations: Mapped[list["Specialization"]] = relationship(
        back_populates="default_role"
    )


class WowClass(Base):
    """WoW class reference: Death Knight, Druid, etc."""

    __tablename__ = "classes"
    __table_args__ = {"schema": "ref"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(30), nullable=False, unique=True)
    color_hex: Mapped[Optional[str]] = mapped_column(String(7))
    blizzard_class_id: Mapped[Optional[int]] = mapped_column(Integer)

    specializations: Mapped[list["Specialization"]] = relationship(
        back_populates="wow_class"
    )
    wow_characters: Mapped[list["WowCharacter"]] = relationship(
        back_populates="wow_class"
    )


class Specialization(Base):
    """Class+spec combination: (Druid, Balance), (Death Knight, Frost), etc."""

    __tablename__ = "specializations"
    __table_args__ = (
        UniqueConstraint("class_id", "name"),
        {"schema": "ref"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    class_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ref.classes.id"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(50), nullable=False)
    default_role_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.roles.id"), nullable=False
    )
    wowhead_slug: Mapped[Optional[str]] = mapped_column(String(50))

    wow_class: Mapped[WowClass] = relationship(back_populates="specializations")
    default_role: Mapped[Role] = relationship(back_populates="specializations")


# ---------------------------------------------------------------------------
# guild_identity schema — core entities
# ---------------------------------------------------------------------------


class DiscordUser(Base):
    """Discord server member tracked by the bot."""

    __tablename__ = "discord_users"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    discord_id: Mapped[str] = mapped_column(String(25), nullable=False, unique=True)
    username: Mapped[str] = mapped_column(String(50), nullable=False)
    display_name: Mapped[Optional[str]] = mapped_column(String(50))
    highest_guild_role: Mapped[Optional[str]] = mapped_column(String(30))
    all_guild_roles: Mapped[Optional[list]] = mapped_column(ARRAY(Text))
    joined_server_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    is_present: Mapped[bool] = mapped_column(Boolean, server_default="true")
    removed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    no_guild_role_since: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    first_seen: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped[Optional["Player"]] = relationship(back_populates="discord_user")


class GuildScope(Base):
    """Configured guild identity within a game and ruleset."""

    __tablename__ = "guild_scopes"
    __table_args__ = (
        UniqueConstraint(
            "game", "region", "ruleset", "guild_name", "realm_slug",
            name="uq_guild_scopes_name_realm", postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "realm_slug IS NULL OR (game = 'retail' AND ruleset = 'live' AND realm_slug ~ '^[a-z0-9][a-z0-9-]{0,63}$')",
            name="ck_guild_scopes_retail_realm",
        ),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    scope_key: Mapped[str] = mapped_column(String(100), unique=True)
    game: Mapped[str] = mapped_column(String(30))
    region: Mapped[str] = mapped_column(String(16))
    ruleset: Mapped[str] = mapped_column(String(64))
    guild_name: Mapped[str] = mapped_column(String(100))
    realm_slug: Mapped[Optional[str]] = mapped_column(String(64))
    notes_key_digest: Mapped[Optional[str]] = mapped_column(String(64))


class ScopedCharacter(Base):
    """Character identity scoped to the game, region, realm, and ruleset."""

    __tablename__ = "scoped_characters"
    __table_args__ = (
        UniqueConstraint(
            "game", "region", "ruleset", "source_key",
            name="scoped_characters_game_region_ruleset_source_key_key",
            postgresql_nulls_not_distinct=True,
        ),
        CheckConstraint(
            "game IN ('retail', 'classic', 'forever')", name="ck_scoped_character_game"
        ),
        CheckConstraint(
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
            name="ck_scoped_character_blizzard_fields",
        ),
        Index(
            "uq_scoped_character_blizzard_id",
            "game", "region", "ruleset", "realm_slug", "blizzard_character_id",
            unique=True,
            postgresql_nulls_not_distinct=True,
            postgresql_where=text("blizzard_character_id IS NOT NULL"),
        ),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    game: Mapped[str] = mapped_column(String(30))
    region: Mapped[str] = mapped_column(String(16))
    ruleset: Mapped[Optional[str]] = mapped_column(String(64))
    source_key: Mapped[str] = mapped_column(String(80))
    name: Mapped[Optional[str]] = mapped_column(String(75))
    surname: Mapped[Optional[str]] = mapped_column(String(75))
    character_name: Mapped[str] = mapped_column(String(151))
    realm_name: Mapped[Optional[str]] = mapped_column(String(100))
    realm_slug: Mapped[Optional[str]] = mapped_column(String(64))
    blizzard_character_id: Mapped[Optional[int]] = mapped_column(BigInteger)


class GuildMembership(Base):
    """Guild membership, observed rank, and historical public note."""

    __tablename__ = "guild_memberships"
    __table_args__ = (
        CheckConstraint(
            """(roster_rank IS NULL AND rank_observed_at IS NULL)
            OR (roster_rank IS NOT NULL AND roster_rank >= 0 AND rank_observed_at IS NOT NULL)""",
            name="ck_guild_membership_roster_rank",
        ),
        {"schema": "guild_identity"},
    )

    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guild_identity.guild_scopes.id"), primary_key=True
    )
    character_id: Mapped[int] = mapped_column(
        ForeignKey("guild_identity.scoped_characters.id"), primary_key=True
    )
    verified_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    removed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    roster_rank: Mapped[Optional[int]] = mapped_column(Integer)
    rank_observed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    public_note: Mapped[Optional[str]] = mapped_column(Text, info={"deprecated": True})
    note_exported_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    note_imported_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))


class ScopedCharacterOwnership(Base):
    """Battle.net verification for a scoped character."""

    __tablename__ = "scoped_character_ownership"
    __table_args__ = (
        Index("ix_scoped_character_ownership_account", "battlenet_account_id"),
        {"schema": "guild_identity"},
    )

    character_id: Mapped[int] = mapped_column(
        ForeignKey("guild_identity.scoped_characters.id", ondelete="CASCADE"),
        primary_key=True,
    )
    battlenet_account_id: Mapped[int] = mapped_column(
        ForeignKey("guild_identity.battlenet_accounts.id", ondelete="CASCADE"),
    )
    verified_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    conflicted_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))


class ForeverUploadInstallation(Base):
    """Independently revocable upload credential and pairing state."""

    __tablename__ = "forever_upload_installations"
    __table_args__ = (
        Index("ix_forever_upload_installations_guild_id", "guild_id"),
        Index("ix_forever_upload_installations_player", "assigned_player_id"),
        {"schema": "guild_identity"},
    )

    id: Mapped[UUID] = mapped_column(PgUUID(as_uuid=True), primary_key=True)
    guild_id: Mapped[Optional[int]] = mapped_column(ForeignKey("guild_identity.guild_scopes.id"))
    label: Mapped[str] = mapped_column(String(80))
    assigned_player_id: Mapped[Optional[int]] = mapped_column(
        ForeignKey("guild_identity.players.id", ondelete="SET NULL")
    )
    created_by: Mapped[int] = mapped_column(Integer)
    created_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=func.now())
    pairing_digest: Mapped[Optional[str]] = mapped_column(String(64))
    pairing_expires_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    credential_digest: Mapped[Optional[str]] = mapped_column(String(64))
    paired_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    revoked_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_upload_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    window_started_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    window_uploads: Mapped[int] = mapped_column(Integer, server_default="0")


class GuildSyncInstallationGuild(Base):
    """One administrator-approved guild for a shared pairing."""

    __tablename__ = "guildsync_installation_guilds"
    __table_args__ = {"schema": "guild_identity"}

    installation_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True),
        ForeignKey("guild_identity.forever_upload_installations.id", ondelete="CASCADE"),
        primary_key=True,
    )
    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guild_identity.guild_scopes.id"), primary_key=True
    )


class ForeverUploadEvent(Base):
    """Audit history for a paired GuildSync installation."""

    __tablename__ = "forever_upload_events"
    __table_args__ = (
        Index("ix_forever_upload_events_recent", "occurred_at", "id"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    installation_id: Mapped[UUID] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("guild_identity.forever_upload_installations.id")
    )
    event_type: Mapped[str] = mapped_column(String(20))
    occurred_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True), server_default=func.now())
    player_id: Mapped[Optional[int]] = mapped_column(Integer)
    player_name: Mapped[Optional[str]] = mapped_column(String(255))
    actor_player_id: Mapped[Optional[int]] = mapped_column(Integer)
    receipt_id: Mapped[Optional[int]] = mapped_column(ForeignKey("guild_identity.guild_note_imports.id"))
    detail: Mapped[Optional[str]] = mapped_column(String(80))


class GuildNoteObservation(Base):
    """Latest public note observed for one exact guild and game character key."""

    __tablename__ = "guild_note_observations"
    __table_args__ = {"schema": "guild_identity"}

    guild_id: Mapped[int] = mapped_column(
        ForeignKey("guild_identity.guild_scopes.id"), primary_key=True
    )
    character_key: Mapped[str] = mapped_column(String(80), primary_key=True)
    display_name: Mapped[Optional[str]] = mapped_column(String(151))
    public_note: Mapped[str] = mapped_column(Text, info={"deprecated": True})
    exported_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    imported_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))


class GuildNoteImport(Base):
    """Completed, replay-safe evidence for an isolated guild notes upload."""

    __tablename__ = "guild_note_imports"
    __table_args__ = (
        UniqueConstraint("guild_id", "payload_digest"),
        Index("ix_guild_note_imports_completed", "guild_id", "completed_at"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    guild_id: Mapped[int] = mapped_column(ForeignKey("guild_identity.guild_scopes.id"))
    installation_id: Mapped[Optional[UUID]] = mapped_column(
        PgUUID(as_uuid=True), ForeignKey("guild_identity.forever_upload_installations.id")
    )
    payload_digest: Mapped[str] = mapped_column(String(64))
    exported_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))
    roster_source: Mapped[str] = mapped_column(String(20))
    received: Mapped[int] = mapped_column(Integer)
    updated: Mapped[int] = mapped_column(Integer)
    unchanged: Mapped[int] = mapped_column(Integer)
    unmatched: Mapped[int] = mapped_column(Integer)
    unlinked: Mapped[Optional[int]] = mapped_column(Integer)
    stale: Mapped[int] = mapped_column(Integer)
    conflicting: Mapped[int] = mapped_column(Integer)
    completed_at: Mapped[datetime] = mapped_column(TIMESTAMP(timezone=True))


class WowCharacter(Base):
    """WoW character from guild roster (Blizzard API + GuildSync addon)."""

    __tablename__ = "wow_characters"
    __table_args__ = (
        UniqueConstraint("character_name", "realm_slug"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    blizzard_character_id: Mapped[Optional[int]] = mapped_column(BigInteger, unique=True)
    character_name: Mapped[str] = mapped_column(String(50), nullable=False)
    realm_slug: Mapped[str] = mapped_column(String(50), nullable=False)
    realm_name: Mapped[Optional[str]] = mapped_column(String(100))
    class_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.classes.id")
    )
    active_spec_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.specializations.id")
    )
    level: Mapped[Optional[int]] = mapped_column(Integer)
    item_level: Mapped[Optional[int]] = mapped_column(Integer)
    guild_rank_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("common.guild_ranks.id")
    )
    last_login_timestamp: Mapped[Optional[int]] = mapped_column(BigInteger)
    guild_note: Mapped[Optional[str]] = mapped_column(Text, info={"deprecated": True})
    officer_note: Mapped[Optional[str]] = mapped_column(Text)
    addon_last_seen: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    blizzard_last_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    wow_rank_observation: Mapped[Optional[dict]] = mapped_column(JSONB)
    addon_last_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_progression_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_profession_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_equipment_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    first_seen: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    removed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    in_guild: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    race: Mapped[Optional[str]] = mapped_column(String(40))

    wow_class: Mapped[Optional[WowClass]] = relationship(back_populates="wow_characters")
    active_spec: Mapped[Optional[Specialization]] = relationship()
    guild_rank: Mapped[Optional[GuildRank]] = relationship()
    player_character: Mapped[Optional["PlayerCharacter"]] = relationship(
        back_populates="character"
    )
    name_history: Mapped[list["CharacterNameHistory"]] = relationship(
        back_populates="character", cascade="all, delete-orphan"
    )


class CharacterNameHistory(Base):
    """Records previous names for a WoW character (rename tracking).

    When sync detects that a character's blizzard_character_id matches an
    existing row but the name has changed, the old name is written here before
    the row is updated. WCL parse sync uses this table to attribute historical
    parses to the correct character even after renames.
    """

    __tablename__ = "character_name_history"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    wow_character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"), nullable=False
    )
    character_name: Mapped[str] = mapped_column(String(50), nullable=False)
    realm_slug: Mapped[str] = mapped_column(String(50), nullable=False)
    recorded_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    character: Mapped["WowCharacter"] = relationship(back_populates="name_history")


class Player(Base):
    """The central identity entity — links Discord, website account, and WoW characters."""

    __tablename__ = "players"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    display_name: Mapped[str] = mapped_column(String(100), nullable=False)
    discord_user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("guild_identity.discord_users.id"),
        unique=True,
    )
    website_user_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("common.users.id"),
        unique=True,
    )
    guild_rank_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("common.guild_ranks.id")
    )
    guild_rank_source: Mapped[Optional[str]] = mapped_column(String(20))
    wow_rank_decision: Mapped[Optional[dict]] = mapped_column(JSONB)
    main_character_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id")
    )
    main_spec_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.specializations.id")
    )
    offspec_character_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id")
    )
    offspec_spec_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.specializations.id")
    )
    timezone: Mapped[str] = mapped_column(
        String(50), nullable=False, server_default="America/Chicago"
    )
    auto_invite_events: Mapped[bool] = mapped_column(Boolean, server_default="false")
    crafting_notifications_enabled: Mapped[bool] = mapped_column(Boolean, server_default="false")
    on_raid_hiatus: Mapped[bool] = mapped_column(Boolean, server_default="false")
    is_active: Mapped[bool] = mapped_column(Boolean, server_default="true")
    notes: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    discord_user: Mapped[Optional[DiscordUser]] = relationship(back_populates="player")
    website_user: Mapped[Optional[User]] = relationship(back_populates="player")
    guild_rank: Mapped[Optional[GuildRank]] = relationship()
    main_character: Mapped[Optional[WowCharacter]] = relationship(
        foreign_keys=[main_character_id]
    )
    main_spec: Mapped[Optional[Specialization]] = relationship(
        foreign_keys=[main_spec_id]
    )
    offspec_character: Mapped[Optional[WowCharacter]] = relationship(
        foreign_keys=[offspec_character_id]
    )
    offspec_spec: Mapped[Optional[Specialization]] = relationship(
        foreign_keys=[offspec_spec_id]
    )
    characters: Mapped[list["PlayerCharacter"]] = relationship(back_populates="player")
    note_aliases: Mapped[list["PlayerNoteAlias"]] = relationship(back_populates="player")
    availability: Mapped[list["PlayerAvailability"]] = relationship(back_populates="player")
    invite_codes: Mapped[list[InviteCode]] = relationship(
        back_populates="player", foreign_keys="InviteCode.player_id"
    )
    created_invite_codes: Mapped[list[InviteCode]] = relationship(
        back_populates="created_by_player", foreign_keys="InviteCode.created_by_player_id"
    )
    campaigns_created: Mapped[list[Campaign]] = relationship(
        back_populates="created_by_player"
    )
    votes: Mapped[list[Vote]] = relationship(back_populates="player")
    battlenet_account: Mapped[Optional["BattlenetAccount"]] = relationship(
        back_populates="player", uselist=False
    )


class PlayerCharacter(Base):
    """Bridge: which WoW characters belong to which player."""

    __tablename__ = "player_characters"
    __table_args__ = (
        UniqueConstraint("player_id", "character_id"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.players.id", ondelete="CASCADE"),
        nullable=False,
    )
    character_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    link_source: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default="unknown"
    )
    confidence: Mapped[str] = mapped_column(
        String(15), nullable=False, server_default="unknown"
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped[Player] = relationship(back_populates="characters")
    character: Mapped[WowCharacter] = relationship(back_populates="player_character")


# ---------------------------------------------------------------------------
# guild_identity schema — system tables
# ---------------------------------------------------------------------------


class PlayerNoteAlias(Base):
    """Confirmed note_key → player mappings, built up as characters are linked."""

    __tablename__ = "player_note_aliases"
    __table_args__ = (
        UniqueConstraint("player_id", "alias"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.players.id", ondelete="CASCADE"),
        nullable=False,
    )
    alias: Mapped[str] = mapped_column(String(50), nullable=False)
    source: Mapped[str] = mapped_column(
        String(30), nullable=False, server_default="note_match"
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped["Player"] = relationship(back_populates="note_aliases")


class PlayerActionLog(Base):
    """Character ownership and officer rank review events."""

    __tablename__ = "player_action_log"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.players.id", ondelete="CASCADE"),
        nullable=False,
    )
    action: Mapped[str] = mapped_column(String(30), nullable=False)
    character_id: Mapped[Optional[int]] = mapped_column(
        Integer,
        ForeignKey("guild_identity.wow_characters.id", ondelete="SET NULL"),
        nullable=True,
    )
    # Denormalized — survives character deletion
    character_name: Mapped[Optional[str]] = mapped_column(String(50))
    realm_slug: Mapped[Optional[str]] = mapped_column(String(50))
    details: Mapped[Optional[dict]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped["Player"] = relationship()
    character: Mapped[Optional["WowCharacter"]] = relationship()


class AuditIssue(Base):
    __tablename__ = "audit_issues"
    __table_args__ = (
        UniqueConstraint("issue_hash", "resolved_at", name="uq_audit_issue_hash_resolved"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    issue_type: Mapped[str] = mapped_column(String(50), nullable=False)
    severity: Mapped[str] = mapped_column(String(10), nullable=False, server_default="info")
    wow_character_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE")
    )
    discord_member_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.discord_users.id", ondelete="CASCADE")
    )
    summary: Mapped[str] = mapped_column(Text, nullable=False)
    details: Mapped[Optional[dict]] = mapped_column(JSONB)
    issue_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    resolved_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    resolved_by: Mapped[Optional[str]] = mapped_column(String(50))
    notified_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))

    wow_character: Mapped[Optional[WowCharacter]] = relationship()
    discord_member: Mapped[Optional[DiscordUser]] = relationship()


class GuildSyncLog(Base):
    __tablename__ = "sync_log"
    __table_args__ = (
        Index("ix_sync_log_rank_guild_observed_at", "rank_guild", "rank_observed_at"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source: Mapped[str] = mapped_column(String(30), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    characters_found: Mapped[Optional[int]] = mapped_column(Integer)
    characters_updated: Mapped[Optional[int]] = mapped_column(Integer)
    characters_new: Mapped[Optional[int]] = mapped_column(Integer)
    characters_removed: Mapped[Optional[int]] = mapped_column(Integer)
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    duration_seconds: Mapped[Optional[float]] = mapped_column(Float)
    started_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    completed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    rank_guild: Mapped[Optional[str]] = mapped_column(String(160))
    rank_observed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    rank_status: Mapped[Optional[str]] = mapped_column(String(20))
    rank_reason: Mapped[Optional[str]] = mapped_column(String(40))


class OnboardingSession(Base):
    __tablename__ = "onboarding_sessions"
    __table_args__ = (
        UniqueConstraint("discord_id", name="uq_onboarding_discord_id"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    discord_member_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.discord_users.id", ondelete="CASCADE"),
        nullable=False,
    )
    discord_id: Mapped[str] = mapped_column(String(25), nullable=False)
    state: Mapped[str] = mapped_column(String(30), nullable=False, server_default="awaiting_dm")
    reported_main_name: Mapped[Optional[str]] = mapped_column(String(50))
    reported_main_realm: Mapped[Optional[str]] = mapped_column(String(100))
    reported_alt_names: Mapped[Optional[list]] = mapped_column(ARRAY(Text))
    is_in_guild: Mapped[Optional[bool]] = mapped_column(Boolean)
    verification_attempts: Mapped[int] = mapped_column(Integer, server_default="0")
    last_verification_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    verified_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    verified_player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id")
    )
    website_invite_sent: Mapped[bool] = mapped_column(Boolean, server_default="false")
    website_invite_code: Mapped[Optional[str]] = mapped_column(String(50))
    roster_entries_created: Mapped[bool] = mapped_column(Boolean, server_default="false")
    discord_role_assigned: Mapped[bool] = mapped_column(Boolean, server_default="false")
    dm_sent_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    dm_completed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    deadline_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    escalated_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    completed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


# ---------------------------------------------------------------------------
# guild_identity schema — Phase 4.3 progression tables
# ---------------------------------------------------------------------------


class CharacterRaidProgress(Base):
    """Boss kill counts per difficulty for each character."""

    __tablename__ = "character_raid_progress"
    __table_args__ = (
        UniqueConstraint("character_id", "boss_id", "difficulty",
                         name="uq_raid_progress_char_boss_diff"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    raid_name: Mapped[str] = mapped_column(String(100), nullable=False)
    raid_id: Mapped[int] = mapped_column(Integer, nullable=False)
    difficulty: Mapped[str] = mapped_column(String(20), nullable=False)
    boss_name: Mapped[str] = mapped_column(String(100), nullable=False)
    boss_id: Mapped[int] = mapped_column(Integer, nullable=False)
    kill_count: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped[WowCharacter] = relationship()


class CharacterMythicPlus(Base):
    """M+ rating and best-run-per-dungeon for each character per season."""

    __tablename__ = "character_mythic_plus"
    __table_args__ = (
        UniqueConstraint("character_id", "season_id", "dungeon_id",
                         name="uq_mplus_char_season_dungeon"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    season_id: Mapped[int] = mapped_column(Integer, nullable=False)
    overall_rating: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1), server_default="0")
    dungeon_name: Mapped[str] = mapped_column(String(100), nullable=False)
    dungeon_id: Mapped[int] = mapped_column(Integer, nullable=False)
    best_level: Mapped[Optional[int]] = mapped_column(Integer, server_default="0")
    best_timed: Mapped[bool] = mapped_column(Boolean, server_default="false")
    best_score: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1), server_default="0")
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped[WowCharacter] = relationship()


class TrackedAchievement(Base):
    """Admin-configured list of achievement IDs to track per character."""

    __tablename__ = "tracked_achievements"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    achievement_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    achievement_name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(50), server_default="general")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")


class CharacterAchievement(Base):
    """Tracked achievements earned by each character."""

    __tablename__ = "character_achievements"
    __table_args__ = (
        UniqueConstraint("character_id", "achievement_id", name="uq_char_achievement"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    achievement_id: Mapped[int] = mapped_column(Integer, nullable=False)
    achievement_name: Mapped[str] = mapped_column(String(200), nullable=False)
    completed_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped[WowCharacter] = relationship()


class ProgressionSnapshot(Base):
    """Weekly snapshot of raid kills + M+ rating per character for diff tracking."""

    __tablename__ = "progression_snapshots"
    __table_args__ = (
        UniqueConstraint("character_id", "snapshot_date", name="uq_snapshot_char_date"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    snapshot_date: Mapped[date] = mapped_column(Date, nullable=False)
    raid_kills_json: Mapped[Optional[dict]] = mapped_column(JSONB)
    mythic_rating: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1))
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped[WowCharacter] = relationship()


# ---------------------------------------------------------------------------
# guild_identity schema — Phase 4.4 Raider.IO profiles
# ---------------------------------------------------------------------------


class RaiderIOProfile(Base):
    """Raider.IO M+ scores and raid progression per character per season."""

    __tablename__ = "raiderio_profiles"
    __table_args__ = (
        UniqueConstraint("character_id", "season", name="uq_rio_char_season"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    season: Mapped[str] = mapped_column(String(30), nullable=False)
    overall_score: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1), server_default="0")
    dps_score: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1), server_default="0")
    healer_score: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1), server_default="0")
    tank_score: Mapped[Optional[Decimal]] = mapped_column(Numeric(7, 1), server_default="0")
    score_color: Mapped[Optional[str]] = mapped_column(String(7))
    raid_progression: Mapped[Optional[str]] = mapped_column(String(100))
    best_runs: Mapped[Optional[list]] = mapped_column(JSONB)
    recent_runs: Mapped[Optional[list]] = mapped_column(JSONB)
    profile_url: Mapped[Optional[str]] = mapped_column(String(255))
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped["WowCharacter"] = relationship()


# ---------------------------------------------------------------------------
# guild_identity schema — Phase 4.4.1 Battle.net OAuth account linking
# ---------------------------------------------------------------------------


class BattlenetAccount(Base):
    """Stores Battle.net OAuth tokens linked to a platform player account."""

    __tablename__ = "battlenet_accounts"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.players.id", ondelete="CASCADE"),
        nullable=False,
        unique=True,
    )
    bnet_id: Mapped[str] = mapped_column(String(50), nullable=False, unique=True)
    battletag: Mapped[str] = mapped_column(String(100), nullable=False)
    access_token_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    refresh_token_encrypted: Mapped[Optional[str]] = mapped_column(Text)
    token_expires_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    linked_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    last_refreshed: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_character_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))

    player: Mapped["Player"] = relationship(back_populates="battlenet_account")


# ---------------------------------------------------------------------------
# guild_identity schema — Phase 4.5 Warcraft Logs
# ---------------------------------------------------------------------------


class WclConfig(Base):
    """Single-row Warcraft Logs configuration (same pattern as crafting_sync_config)."""

    __tablename__ = "wcl_config"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    client_id: Mapped[Optional[str]] = mapped_column(String(100))
    client_secret_encrypted: Mapped[Optional[str]] = mapped_column(String(500))
    wcl_guild_name: Mapped[Optional[str]] = mapped_column(String(100))
    wcl_server_slug: Mapped[Optional[str]] = mapped_column(String(50))
    wcl_server_region: Mapped[str] = mapped_column(
        String(5), nullable=False, server_default="us"
    )
    is_configured: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    last_sync: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_sync_status: Mapped[Optional[str]] = mapped_column(String(20))
    last_sync_error: Mapped[Optional[str]] = mapped_column(Text)
    sync_enabled: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class CharacterParse(Base):
    """Best WCL parse percentile per character per encounter+difficulty+spec."""

    __tablename__ = "character_parses"
    __table_args__ = (
        UniqueConstraint(
            "character_id",
            "encounter_id",
            "difficulty",
            "spec",
            name="uq_parse_char_enc_diff_spec",
        ),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    encounter_id: Mapped[int] = mapped_column(Integer, nullable=False)
    encounter_name: Mapped[str] = mapped_column(String(100), nullable=False)
    zone_id: Mapped[int] = mapped_column(Integer, nullable=False)
    zone_name: Mapped[str] = mapped_column(String(100), nullable=False)
    difficulty: Mapped[int] = mapped_column(Integer, nullable=False)
    spec: Mapped[str] = mapped_column(String(50), nullable=False)
    percentile: Mapped[float] = mapped_column(Numeric(5, 1), nullable=False)
    kill: Mapped[Optional[bool]] = mapped_column(Boolean, nullable=True)
    amount: Mapped[Optional[float]] = mapped_column(Numeric(12, 1))
    report_code: Mapped[Optional[str]] = mapped_column(String(20))
    fight_id: Mapped[Optional[int]] = mapped_column(Integer)
    fight_date: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped["WowCharacter"] = relationship()


class RaidReport(Base):
    """Guild raid report from Warcraft Logs — attendance + kill data."""

    __tablename__ = "raid_reports"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    report_code: Mapped[str] = mapped_column(
        String(20), nullable=False, unique=True
    )
    title: Mapped[Optional[str]] = mapped_column(String(200))
    raid_date: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False
    )
    zone_id: Mapped[Optional[int]] = mapped_column(Integer)
    zone_name: Mapped[Optional[str]] = mapped_column(String(100))
    owner_name: Mapped[Optional[str]] = mapped_column(String(50))
    boss_kills: Mapped[Optional[int]] = mapped_column(Integer, server_default="0")
    wipes: Mapped[Optional[int]] = mapped_column(Integer, server_default="0")
    duration_ms: Mapped[Optional[int]] = mapped_column(BigInteger)
    attendees: Mapped[Optional[list]] = mapped_column(JSONB)
    encounter_ids: Mapped[list] = mapped_column(
        ARRAY(Integer), nullable=False, server_default="{}"
    )
    encounter_map: Mapped[Optional[dict]] = mapped_column(JSONB, nullable=True)
    report_url: Mapped[Optional[str]] = mapped_column(String(255))
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class CharacterReportParse(Base):
    """WCL parse percentile per character per encounter per report (granular).

    One row per player per boss per raid night. Enables time-window aggregation
    (season avg, last N weeks, specific report) at query time without pre-computation.
    """

    __tablename__ = "character_report_parses"
    __table_args__ = (
        UniqueConstraint(
            "character_id",
            "report_code",
            "encounter_id",
            name="uq_crp_char_report_enc",
        ),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"),
        nullable=False,
    )
    report_code: Mapped[str] = mapped_column(String(20), nullable=False)
    encounter_id: Mapped[int] = mapped_column(Integer, nullable=False)
    encounter_name: Mapped[str] = mapped_column(String(100), nullable=False)
    zone_id: Mapped[int] = mapped_column(Integer, nullable=False)
    zone_name: Mapped[str] = mapped_column(String(100), nullable=False)
    difficulty: Mapped[int] = mapped_column(Integer, nullable=False)
    spec: Mapped[Optional[str]] = mapped_column(String(50))
    percentile: Mapped[float] = mapped_column(Numeric(5, 1), nullable=False)
    amount: Mapped[Optional[float]] = mapped_column(Numeric(12, 1))
    fight_id: Mapped[Optional[int]] = mapped_column(Integer)
    raid_date: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    last_synced: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    character: Mapped["WowCharacter"] = relationship()


# ---------------------------------------------------------------------------
# guild_identity schema — AH Pricing (Phase 4.6)
# ---------------------------------------------------------------------------


class TrackedItem(Base):
    """Guild-selected items to track on the Auction House."""

    __tablename__ = "tracked_items"
    __table_args__ = {"schema": "guild_identity"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    item_id: Mapped[int] = mapped_column(Integer, nullable=False, unique=True)
    item_name: Mapped[str] = mapped_column(String(200), nullable=False)
    category: Mapped[str] = mapped_column(String(50), server_default="consumable")
    display_order: Mapped[int] = mapped_column(Integer, server_default="0")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    added_by_player_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id", ondelete="SET NULL")
    )
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )


class ItemPriceHistory(Base):
    """Hourly AH price snapshots for tracked items."""

    __tablename__ = "item_price_history"
    __table_args__ = (
        UniqueConstraint("tracked_item_id", "snapshot_at", name="uq_item_price_snapshot"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    tracked_item_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("guild_identity.tracked_items.id", ondelete="CASCADE"),
        nullable=False,
    )
    snapshot_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )
    min_buyout: Mapped[int] = mapped_column(BigInteger, nullable=False)
    median_price: Mapped[Optional[int]] = mapped_column(BigInteger)
    mean_price: Mapped[Optional[int]] = mapped_column(BigInteger)
    quantity_available: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    num_auctions: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    connected_realm_id: Mapped[int] = mapped_column(Integer, nullable=False)


# ---------------------------------------------------------------------------
# patt schema — Voice Attendance (Phase 4.7)
# ---------------------------------------------------------------------------


class VoiceAttendanceLog(Base):
    """Raw join/leave events logged during active raid windows.

    Kept permanently for re-processing if rules change. One row per
    join-or-leave event per user per raid event.
    """

    __tablename__ = "voice_attendance_log"
    __table_args__ = {"schema": "patt"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("patt.raid_events.id", ondelete="CASCADE"), nullable=False
    )
    discord_user_id: Mapped[str] = mapped_column(String(25), nullable=False)
    channel_id: Mapped[str] = mapped_column(String(25), nullable=False)
    action: Mapped[str] = mapped_column(String(10), nullable=False)  # 'join' | 'leave'
    occurred_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), nullable=False, server_default=func.now()
    )

    event: Mapped["RaidEvent"] = relationship()


# ---------------------------------------------------------------------------
# guild_identity schema — Gear Plan (Phase 1A — migration 0066)
# ---------------------------------------------------------------------------


class ItemSource(Base):
    """Boss / dungeon / world boss source for a WoW item."""

    __tablename__ = "item_sources"
    __table_args__ = (
        UniqueConstraint("blizzard_item_id", "instance_type", "encounter_name", name="uq_item_source_bid"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    blizzard_item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    instance_type: Mapped[str] = mapped_column(String(20), nullable=False)
    encounter_name: Mapped[str] = mapped_column(String(100), nullable=False)
    instance_name: Mapped[Optional[str]] = mapped_column(String(100))
    blizzard_encounter_id: Mapped[Optional[int]] = mapped_column(Integer)
    blizzard_instance_id: Mapped[Optional[int]] = mapped_column(Integer)


class HeroTalent(Base):
    """Hero-talent tree reference row (spec → name + URL slug)."""

    __tablename__ = "hero_talents"
    __table_args__ = (
        UniqueConstraint("spec_id", "name", name="uq_hero_talent_spec_name"),
        {"schema": "ref"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    spec_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ref.specializations.id", ondelete="CASCADE"), nullable=False
    )
    name: Mapped[str] = mapped_column(String(100), nullable=False)
    slug: Mapped[str] = mapped_column(String(50), nullable=False)

    specialization: Mapped["Specialization"] = relationship()


class BisListSource(Base):
    """Named BIS list provider (Archon Raid, Wowhead Overall, etc.)."""

    __tablename__ = "bis_list_sources"
    __table_args__ = {"schema": "ref"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    name: Mapped[str] = mapped_column(String(100), nullable=False, unique=True)
    short_label: Mapped[Optional[str]] = mapped_column(String(30))
    origin: Mapped[Optional[str]] = mapped_column(String(50))
    content_type: Mapped[Optional[str]] = mapped_column(String(20))
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    sort_order: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_synced: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))



class CharacterEquipment(Base):
    """Current equipped gear per slot for a WoW character."""

    __tablename__ = "character_equipment"
    __table_args__ = (
        UniqueConstraint("character_id", "slot", name="uq_char_equipment_slot"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"), nullable=False
    )
    slot: Mapped[str] = mapped_column(String(20), nullable=False)
    blizzard_item_id: Mapped[int] = mapped_column(Integer, nullable=False)
    item_name: Mapped[Optional[str]] = mapped_column(String(200))
    item_level: Mapped[int] = mapped_column(Integer, nullable=False)
    quality_track: Mapped[Optional[str]] = mapped_column(String(1))
    bonus_ids: Mapped[list] = mapped_column(ARRAY(Integer), nullable=False, server_default="{}")
    enchant_id: Mapped[Optional[int]] = mapped_column(Integer)
    gem_ids: Mapped[list] = mapped_column(ARRAY(Integer), nullable=False, server_default="{}")
    synced_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    character: Mapped["WowCharacter"] = relationship()


class GearPlan(Base):
    """Player's gear plan — one per character."""

    __tablename__ = "gear_plans"
    __table_args__ = (
        UniqueConstraint("player_id", "character_id", name="uq_gear_plan_player_char"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    player_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.players.id", ondelete="CASCADE"), nullable=False
    )
    character_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.wow_characters.id", ondelete="CASCADE"), nullable=False
    )
    spec_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.specializations.id", ondelete="SET NULL")
    )
    hero_talent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.hero_talents.id", ondelete="SET NULL")
    )
    bis_source_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.bis_list_sources.id", ondelete="SET NULL")
    )
    simc_profile: Mapped[Optional[str]] = mapped_column(Text)
    simc_imported_at: Mapped[Optional[datetime]] = mapped_column(
        TIMESTAMP(timezone=True), nullable=True
    )
    equipped_source: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="blizzard"
    )
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    player: Mapped["Player"] = relationship()
    character: Mapped["WowCharacter"] = relationship()
    slots: Mapped[list["GearPlanSlot"]] = relationship(
        back_populates="plan", cascade="all, delete-orphan"
    )


class GearPlanSlot(Base):
    """Desired item selection for one slot in a gear plan."""

    __tablename__ = "gear_plan_slots"
    __table_args__ = (
        UniqueConstraint("plan_id", "slot", name="uq_gear_plan_slot"),
        {"schema": "guild_identity"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    plan_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("guild_identity.gear_plans.id", ondelete="CASCADE"), nullable=False
    )
    slot: Mapped[str] = mapped_column(String(20), nullable=False)
    blizzard_item_id: Mapped[Optional[int]] = mapped_column(Integer)
    item_name: Mapped[Optional[str]] = mapped_column(String(200))
    recommendation_type: Mapped[str] = mapped_column(
        String(10), nullable=False, server_default="direct"
    )
    catalyst_base_item_id: Mapped[Optional[int]] = mapped_column(Integer)
    catalyst_base_item_name: Mapped[Optional[str]] = mapped_column(String(200))
    is_locked: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    notes: Mapped[Optional[str]] = mapped_column(Text)

    plan: Mapped["GearPlan"] = relationship(back_populates="slots")


class BisScrapeTarget(Base):
    """URL entry for an automated BIS extraction run (spec × source × hero talent)."""

    __tablename__ = "bis_scrape_targets"
    __table_args__ = (
        UniqueConstraint(
            "source_id", "spec_id", "url",
            name="uq_scrape_target",
        ),
        {"schema": "config"},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    source_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ref.bis_list_sources.id", ondelete="CASCADE"), nullable=False
    )
    spec_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("ref.specializations.id", ondelete="CASCADE"), nullable=False
    )
    hero_talent_id: Mapped[Optional[int]] = mapped_column(
        Integer, ForeignKey("ref.hero_talents.id", ondelete="SET NULL")
    )
    content_type: Mapped[Optional[str]] = mapped_column(String(20))
    url: Mapped[Optional[str]] = mapped_column(Text)
    preferred_technique: Mapped[Optional[str]] = mapped_column(String(20))
    status: Mapped[str] = mapped_column(String(20), nullable=False, server_default="pending")
    items_found: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    last_fetched: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    # Phase 1.7-A — adaptive backoff + active flag
    is_active: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="true")
    check_interval_days: Mapped[int] = mapped_column(Integer, nullable=False, server_default="3")
    next_check_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))

    source: Mapped["BisListSource"] = relationship()
    log_entries: Mapped[list["BisScrapeLog"]] = relationship(
        back_populates="target", cascade="all, delete-orphan"
    )


class BisScrapeLog(Base):
    """Extraction attempt history for a BIS scrape target."""

    __tablename__ = "bis_scrape_log"
    __table_args__ = {"schema": "log"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_id: Mapped[int] = mapped_column(
        Integer, ForeignKey("config.bis_scrape_targets.id", ondelete="CASCADE"), nullable=False
    )
    technique: Mapped[str] = mapped_column(String(20), nullable=False)
    status: Mapped[str] = mapped_column(String(20), nullable=False)
    items_found: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    error_message: Mapped[Optional[str]] = mapped_column(Text)
    created_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )

    target: Mapped["BisScrapeTarget"] = relationship(back_populates="log_entries")


class TierTokenAttrs(Base):
    """Parsed attributes for tier token items.

    Each row records the slot and armor type a token grants, derived from
    Blizzard landing and enrichment data during enrichment/classification;
    rows with is_manual_override=TRUE are skipped by the processor so admin
    corrections are never clobbered.
    """

    __tablename__ = "tier_token_attrs"
    __table_args__ = {"schema": "guild_identity"}

    blizzard_item_id: Mapped[int] = mapped_column(Integer, primary_key=True)
    target_slot: Mapped[str] = mapped_column(String(20), nullable=False)
    armor_type: Mapped[str] = mapped_column(String(20), nullable=False)
    eligible_class_ids: Mapped[list[int]] = mapped_column(
        ARRAY(Integer), nullable=False, server_default="{}"
    )
    is_auto_detected: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="true"
    )
    is_manual_override: Mapped[bool] = mapped_column(
        Boolean, nullable=False, server_default="false"
    )
    override_notes: Mapped[Optional[str]] = mapped_column(Text)
    last_processed: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))


class BisDailyRun(Base):
    """Record of a single daily BIS scrape + enrichment rebuild run (Phase 1.7)."""

    __tablename__ = "bis_daily_runs"
    __table_args__ = {"schema": "landing"}

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    run_at: Mapped[datetime] = mapped_column(
        TIMESTAMP(timezone=True), server_default=func.now()
    )
    triggered_by: Mapped[str] = mapped_column(
        String(20), nullable=False, server_default="scheduled"
    )
    patch_signal: Mapped[bool] = mapped_column(Boolean, nullable=False, server_default="false")
    targets_checked: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    targets_changed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    targets_unchanged: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    targets_failed: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    targets_skipped: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    bis_entries_before: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    bis_entries_after: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    trinket_ratings_before: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    trinket_ratings_after: Mapped[int] = mapped_column(Integer, nullable=False, server_default="0")
    delta_added: Mapped[Optional[list]] = mapped_column(JSONB)
    delta_removed: Mapped[Optional[list]] = mapped_column(JSONB)
    duration_seconds: Mapped[Optional[Decimal]] = mapped_column(Numeric(8, 2))
    email_sent_at: Mapped[Optional[datetime]] = mapped_column(TIMESTAMP(timezone=True))
    notes: Mapped[Optional[str]] = mapped_column(Text)

"""
Scheduler for periodic guild sync operations.

Uses APScheduler to run:
- Blizzard API sync: every 6 hours (4x/day)
- Discord member sync: every 15 minutes
- Integrity check + auto-mitigations: after each sync
- Report: after integrity check (only if new issues)

run_matching() is available as an admin-triggered action only
(via POST /api/identity/run-matching). It is NOT called automatically.

The Discord bot also handles real-time events (joins, leaves, role changes)
which don't need scheduling.
"""

import asyncio
import json
import logging
import os
import time

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.interval import IntervalTrigger
from apscheduler.triggers.cron import CronTrigger

import asyncpg
import discord

from sv_common.bis_provider_policy import HIDDEN_BIS_SOURCE_ORIGINS
from sv_common.config_cache import (
    get_site_config,
    get_bis_encounter_baseline,
    set_bis_encounter_baseline,
    get_smtp_config,
    get_bis_report_email,
    get_guild_name,
    get_app_url,
    SmtpConfig,
)
from .blizzard_client import BlizzardClient, get_rank_name_map
from .discord_rank_reconciliation import report_discord_ranks
from .db_sync import sync_blizzard_roster, sync_addon_data
from .discord_sync import sync_discord_members, prune_roleless_members, purge_fully_departed_players
from .drift_scanner import run_drift_scan
from .integrity_checker import run_integrity_check
from .progression_sync import (
    load_characters_for_progression_sync,
    sync_raid_progress,
    sync_mythic_plus,
    sync_achievements,
    sync_raiderio_profiles,
    sync_boss_counts_from_journal,
    create_weekly_snapshot,
    update_last_progression_sync,
)
from .equipment_sync import load_characters_for_equipment_sync, sync_equipment
from .raiderio_client import RaiderIOClient
from .reporter import send_new_issues_report, send_sync_summary, send_error
from .sync_logger import SyncLogEntry
from .bis_sync import (
    sync_target as _bis_sync_target,
    record_provider_circuit_skip as _record_provider_circuit_skip,
    rebuild_bis_from_landing as _rebuild_bis_from_landing,
    rebuild_trinket_ratings_from_landing as _rebuild_trinket_ratings_from_landing,
    rebuild_item_popularity_from_landing as _rebuild_item_popularity_from_landing,
    _snapshot_bis_entries,
    _compute_delta,
)

logger = logging.getLogger(__name__)


def _build_digest_embeds(errors: list[dict]) -> list[discord.Embed]:
    """Build a list of Discord embeds for the weekly error digest.

    One header embed + one embed per issue_type group.
    """
    from datetime import datetime, timezone
    from sv_common.guild_sync.reporter import ISSUE_EMOJI, ISSUE_TYPE_NAMES, SEVERITY_COLORS
    from sv_common.config_cache import get_accent_color_int

    # Group by issue_type
    grouped: dict[str, list[dict]] = {}
    for err in errors:
        grouped.setdefault(err["issue_type"], []).append(err)

    # Determine overall worst severity
    sev_order = {"info": 0, "warning": 1, "critical": 2}
    worst = max(errors, key=lambda e: sev_order.get(e["severity"], 0))["severity"]

    header = discord.Embed(
        title="📋 Weekly Error Digest",
        description=(
            f"**{len(errors)} open issue{'s' if len(errors) != 1 else ''}** "
            f"across {len(grouped)} type{'s' if len(grouped) != 1 else ''}.\n"
            f"Manage at **Admin → Error Routing**."
        ),
        color=SEVERITY_COLORS.get(worst, get_accent_color_int()),
        timestamp=datetime.now(timezone.utc),
    )
    embeds = [header]

    for issue_type, group in grouped.items():
        emoji = ISSUE_EMOJI.get(issue_type, "🔴")
        label = ISSUE_TYPE_NAMES.get(issue_type, issue_type.replace("_", " ").title())
        worst_sev = max(group, key=lambda e: sev_order.get(e["severity"], 0))["severity"]
        color = SEVERITY_COLORS.get(worst_sev, 0x3498DB)

        lines = []
        for err in group[:15]:  # cap at 15 per type
            identifier = f" `{err['identifier']}`" if err["identifier"] else ""
            count = f" · {err['occurrence_count']}×" if err["occurrence_count"] > 1 else ""
            first = err["first_occurred_at"]
            age = f"first seen <t:{int(first.timestamp())}:R>"
            lines.append(f"•{identifier} — {err['summary'][:80]}{count} ({age})")

        if len(group) > 15:
            lines.append(f"*...and {len(group) - 15} more*")

        desc = "\n".join(lines)
        if len(desc) > 4000:
            desc = desc[:3990] + "\n*...truncated*"

        embeds.append(discord.Embed(
            title=f"{emoji} {label} ({len(group)})",
            description=desc,
            color=color,
        ))

    return embeds


class GuildSyncScheduler:
    """Manages all scheduled guild sync tasks."""

    def __init__(
        self,
        db_pool: asyncpg.Pool,
        discord_bot: discord.Client,
        audit_channel_id: int,
    ):
        self.db_pool = db_pool
        self.discord_bot = discord_bot
        self.audit_channel_id = audit_channel_id

        _cfg = get_site_config()
        realm_slug = (
            _cfg.get("home_realm_slug")
            or os.environ.get("GUILD_REALM_SLUG", "senjin")
        )
        guild_slug = (
            _cfg.get("guild_name_slug")
            or os.environ.get("GUILD_NAME_SLUG", "pull-all-the-things")
        )
        self.blizzard_client = BlizzardClient(
            client_id=os.environ["BLIZZARD_CLIENT_ID"],
            client_secret=os.environ["BLIZZARD_CLIENT_SECRET"],
            realm_slug=realm_slug,
            guild_slug=guild_slug,
        )

        self.scheduler = AsyncIOScheduler()

    async def start(self):
        """Initialize clients and start the scheduler."""
        await self.blizzard_client.initialize()

        is_prod = os.environ.get("APP_ENV", "development") == "production"
        if not is_prod:
            logger.info("Guild sync scheduler started (dev/test — all periodic jobs disabled, manual triggers only)")
            self.scheduler.start()
            return

        # Blizzard sync: 4x/day (every 6 hours, offset to avoid midnight)
        self.scheduler.add_job(
            self.run_blizzard_sync,
            CronTrigger(hour="1,7,13,19", minute=0),
            id="blizzard_sync",
            name="Blizzard API Guild Roster Sync",
            misfire_grace_time=3600,
        )

        self.scheduler.add_job(
            self.run_scoped_roster_sync,
            CronTrigger(hour="1,7,13,19", minute=15),
            id="scoped_blizzard_roster",
            name="Configured Retail and Forever Guild Rosters",
            misfire_grace_time=3600,
        )

        # Discord member sync: every 15 minutes
        self.scheduler.add_job(
            self.run_discord_sync,
            IntervalTrigger(minutes=15),
            id="discord_sync",
            name="Discord Member Sync",
            misfire_grace_time=300,
        )

        # Onboarding deadline check: every 30 minutes
        self.scheduler.add_job(
            self.run_onboarding_check,
            IntervalTrigger(minutes=30),
            id="onboarding_check",
            name="Onboarding Deadline & Verification Check",
            misfire_grace_time=300,
        )

        # Crafting sync: runs every 6 hours; weekly cadence guard inside run_crafting_sync
        # skips characters that haven't logged in since the last sync, so extra runs are cheap.
        self.scheduler.add_job(
            self.run_crafting_sync,
            CronTrigger(hour="0,6,12,18", minute=0),
            id="crafting_sync",
            name="Crafting Professions Sync",
            misfire_grace_time=3600,
        )

        # Battle.net character refresh: daily at 3:15 AM (after nightly Blizzard sync)
        self.scheduler.add_job(
            self.run_bnet_character_refresh,
            CronTrigger(hour=3, minute=15),
            id="bnet_character_refresh",
            name="Battle.net Character List Refresh",
            misfire_grace_time=3600,
        )

        # Roleless member prune: weekly on Sunday at 4 AM
        self.scheduler.add_job(
            self.run_roleless_prune,
            CronTrigger(day_of_week="sun", hour=4, minute=0),
            id="roleless_prune",
            name="Roleless Discord Member Prune",
            misfire_grace_time=3600,
        )

        # Weekly progression sweep: Sunday at 4:30 AM (after roleless prune)
        # Creates snapshots then syncs achievements for all characters (force_full)
        self.scheduler.add_job(
            self.run_weekly_progression_sweep,
            CronTrigger(day_of_week="sun", hour=4, minute=30),
            id="weekly_progression_sweep",
            name="Weekly Progression Snapshot & Achievement Sync",
            misfire_grace_time=3600,
        )

        # Warcraft Logs sync: daily at 5 AM UTC (independent of Blizzard pipeline)
        self.scheduler.add_job(
            self.run_wcl_sync,
            CronTrigger(hour=5, minute=0),
            id="wcl_sync",
            name="Warcraft Logs Parse & Report Sync",
            misfire_grace_time=3600,
        )

        # AH price sync: every hour at :15 past the hour
        self.scheduler.add_job(
            self.run_ah_sync,
            CronTrigger(minute=15),
            id="ah_sync",
            name="Auction House Price Sync",
            misfire_grace_time=3600,
        )

        # Voice attendance post-processing: every 30 minutes
        # Picks up events that ended ≥30 min ago and haven't been processed yet
        self.scheduler.add_job(
            self.run_attendance_processing,
            IntervalTrigger(minutes=30),
            id="attendance_processing",
            name="Voice Attendance Post-Processing",
            misfire_grace_time=3600,
        )

        # Weekly error digest: Sunday 8:00 AM UTC
        self.scheduler.add_job(
            self.run_weekly_error_digest,
            CronTrigger(day_of_week="sun", hour=8, minute=0),
            id="weekly_error_digest",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # User activity data retention prune: weekly Sunday at 3:30 AM UTC
        self.scheduler.add_job(
            self.run_activity_prune,
            CronTrigger(day_of_week="sun", hour=3, minute=30),
            id="activity_prune",
            name="User Activity Data Retention Prune",
            misfire_grace_time=3600,
        )

        # Archon BIS sync: weekly on Monday at 6 AM UTC
        self.scheduler.add_job(
            self.run_archon_sync,
            CronTrigger(day_of_week="mon", hour=6, minute=0),
            id="archon_bis_sync",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # Encounter patch probe: hourly at :05 — detects new raid content, resets backoff
        self.scheduler.add_job(
            self.run_encounter_probe,
            CronTrigger(minute=5),
            id="encounter_probe",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        # BIS daily sync: 04:00 UTC — scrape due targets, rebuild enrichment, send email
        self.scheduler.add_job(
            self.run_bis_daily_sync,
            CronTrigger(hour=4, minute=0),
            id="bis_daily_sync",
            replace_existing=True,
            misfire_grace_time=3600,
        )

        self.scheduler.start()
        logger.info("Guild sync scheduler started (%d jobs registered)", len(self.scheduler.get_jobs()))

    async def stop(self):
        """Shut down scheduler and clients."""
        if self.scheduler.running:
            self.scheduler.shutdown()
        await self.blizzard_client.close()

    def _get_audit_channel(self) -> discord.TextChannel:
        """Get the #audit-channel from the bot."""
        return self.discord_bot.get_channel(self.audit_channel_id)

    async def run_scoped_roster_sync(self):
        """Read the configured rosters without changing website or Discord rank."""
        from guild_portal.config import get_settings
        from .scoped_rosters import configured_roster_credentials, refresh_scoped_rosters

        credentials = configured_roster_credentials(get_settings())
        results = await refresh_scoped_rosters(self.db_pool, *credentials)
        logger.info(
            "Scoped Blizzard roster sync: accepted=%d held=%d",
            sum(row["status"] == "accepted" for row in results),
            sum(row["status"] == "held" for row in results),
        )

    async def run_blizzard_sync(self):
        """Full Blizzard API sync pipeline.

        Pipeline:
          1. sync_blizzard_roster()     — update characters from Blizzard API
          2. run_integrity_check()      — detect orphans, role mismatches, stale chars
          3. run_drift_scan()           — detect note mismatches + link contradictions + auto-fix
          4. purge_fully_departed_players() — remove ghosts with no chars + no Discord
          5. sync_raid_progress()       — boss kill counts (last-login filtered)
          6. sync_mythic_plus()         — M+ ratings (last-login filtered)
          7. sync_equipment()           — per-slot gear + quality tracks (last-login filtered)
          8. send_sync_summary()        — Discord report if notable

        Scheduled Discord role reconciliation stays paused under #51.
        Website rank decisions use verified Retail roster observations.
        """
        channel = self._get_audit_channel()

        try:
            async with SyncLogEntry(self.db_pool, "blizzard_api") as log:
                start = time.time()

                # Step 1: Fetch and store roster
                rank_map = await get_rank_name_map(self.db_pool)
                roster = await self.blizzard_client.sync_full_roster(rank_map=rank_map)
                sync_stats = await sync_blizzard_roster(
                    self.db_pool, roster.characters, roster=roster, rank_log_id=log.log_id
                )
                log.stats = sync_stats
                if sync_stats.get("rank_held"):
                    raise RuntimeError(f"Retail roster held: {sync_stats['rank_held']}")

                # Step 2: Run integrity check (orphans, role mismatches, stale chars)
                integrity_stats = await run_integrity_check(self.db_pool)

                # Step 3: Drift scan + auto-mitigations
                drift_stats = await run_drift_scan(self.db_pool)

                if channel:
                    await self._report_discord_ranks(channel.guild)

                # Step 4: Purge fully-departed players (no chars + no Discord presence)
                purge_stats = await purge_fully_departed_players(self.db_pool)
                if channel and purge_stats.get("purged", 0) > 0:
                    names = ", ".join(purge_stats["names"])
                    await channel.send(embed=discord.Embed(
                        title="🗑️ Departed Players Removed",
                        description=(
                            f"**{purge_stats['purged']}** player record(s) purged "
                            f"(no characters, no Discord):\n{names}"
                        ),
                        color=0x888888,
                    ))

                # Step 6: Report new issues
                total_new = integrity_stats.get("total_new", 0) + drift_stats.get("total_new", 0)
                if channel and total_new > 0:
                    await send_new_issues_report(self.db_pool, channel)

                # Step 7: Progression sync (raid + M+) — skip unchanged characters
                try:
                    # M+ season ID comes from raid_seasons (single source of truth).
                    mplus_season_id = None
                    current_raid_ids: list[int] = []
                    async with self.db_pool.acquire() as _conn:
                        _season_row = await _conn.fetchrow(
                            """SELECT blizzard_mplus_season_id, current_raid_ids
                               FROM patt.raid_seasons
                               WHERE is_active = TRUE ORDER BY start_date DESC LIMIT 1"""
                        )
                        if _season_row:
                            if _season_row["blizzard_mplus_season_id"]:
                                mplus_season_id = _season_row["blizzard_mplus_season_id"]
                            if _season_row["current_raid_ids"]:
                                current_raid_ids = list(_season_row["current_raid_ids"])

                    # Update boss counts from Journal API (authoritative, not player-dependent).
                    # Runs every sync to catch progressive releases without requiring a migration.
                    if current_raid_ids:
                        try:
                            journal_stats = await sync_boss_counts_from_journal(
                                self.db_pool, self.blizzard_client, current_raid_ids
                            )
                            logger.info("Journal boss count sync: %s", journal_stats)
                        except Exception as journal_exc:
                            logger.warning(
                                "Journal boss count sync failed (non-fatal): %s", journal_exc,
                                exc_info=True,
                            )

                    progression_chars, total_chars = await load_characters_for_progression_sync(
                        self.db_pool
                    )
                    skipped_count = total_chars - len(progression_chars)
                    logger.info(
                        "Progression sync: %d of %d characters (skipped %d — no login change)",
                        len(progression_chars), total_chars, skipped_count,
                    )

                    if progression_chars:
                        raid_stats = await sync_raid_progress(
                            self.db_pool, self.blizzard_client, progression_chars
                        )
                        mplus_stats = await sync_mythic_plus(
                            self.db_pool, self.blizzard_client, progression_chars,
                            season_id=mplus_season_id,
                        )

                        # Raider.IO sync — runs after Blizzard M+, non-fatal
                        realm_slug = self.blizzard_client.realm_slug
                        rio_client = RaiderIOClient(region="us")
                        await rio_client.initialize()
                        try:
                            rio_stats = await sync_raiderio_profiles(
                                self.db_pool, rio_client,
                                progression_chars, realm_slug,
                            )
                            logger.info("Raider.IO sync complete: %s", rio_stats)
                        except Exception as rio_exc:
                            logger.warning(
                                "Raider.IO sync failed (non-fatal): %s", rio_exc,
                                exc_info=True,
                            )
                        finally:
                            await rio_client.close()

                        synced_ids = [c["id"] for c in progression_chars]
                        await update_last_progression_sync(self.db_pool, synced_ids)
                        logger.info(
                            "Progression sync complete — raid: %s, M+: %s",
                            raid_stats, mplus_stats,
                        )
                except Exception as prog_exc:
                    logger.error("Progression sync failed: %s", prog_exc, exc_info=True)

                # Step 8: Equipment sync (full per-slot gear) — non-fatal
                equipment_stats: dict = {}
                try:
                    equipment_chars, equipment_total = await load_characters_for_equipment_sync(
                        self.db_pool
                    )
                    logger.info(
                        "Equipment sync: %d of %d characters to sync",
                        len(equipment_chars), equipment_total,
                    )
                    if equipment_chars:
                        equipment_stats = await sync_equipment(
                            self.db_pool, self.blizzard_client, equipment_chars
                        )
                except Exception as equip_exc:
                    logger.error("Equipment sync failed: %s", equip_exc, exc_info=True)

                # Surface gear plan auto-setup failures to Discord if any occurred
                plan_errs = equipment_stats.get("gear_plan_setup_errors", 0)
                if plan_errs > 0:
                    from sv_common.errors import report_error
                    from guild_portal.services.error_routing import maybe_notify_discord
                    _plan_err_result = await report_error(
                        self.db_pool,
                        "gear_plan_auto_setup_failed",
                        "warning",
                        f"Gear plan auto-setup failed for {plan_errs} character(s) during equipment sync.",
                        "equipment_sync",
                        details={"failed_count": plan_errs},
                    )
                    await maybe_notify_discord(
                        self.db_pool, self.discord_bot, self.audit_channel_id,
                        "gear_plan_auto_setup_failed", "warning",
                        f"Gear plan auto-setup failed for {plan_errs} character(s) during equipment sync. Check Admin → Error Log for details.",
                        _plan_err_result["is_first_occurrence"],
                    )

                # Step 9: Retry onboarding verifications (was step 8)
                await self.run_onboarding_check()

                duration = time.time() - start

                # Send sync summary if notable
                if channel:
                    combined_stats = {
                        **sync_stats, **integrity_stats,
                        "drift": drift_stats,
                    }
                    await send_sync_summary(channel, "Blizzard API", combined_stats, duration)

        except Exception as exc:
            logger.error("Blizzard sync pipeline failed: %s", exc, exc_info=True)
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "blizzard_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "blizzard_sync_failed", "critical",
                f"The Blizzard API sync pipeline encountered an unexpected error: {exc}",
                result["is_first_occurrence"],
            )

    async def _report_discord_ranks(self, guild: discord.Guild):
        from guild_portal.config import get_settings

        report = await report_discord_ranks(
            self.db_pool,
            guild,
            self.blizzard_client.roster_guild_key,
            configured_guild_id=get_settings().discord_guild_id,
        )
        logger.info("Discord rank report-only results: %s", report)

    async def run_discord_sync(self):
        """Discord member sync pipeline.

        Pipeline:
          1. sync_discord_members()     — update discord_users table
          2. run_integrity_check()      — detect new issues (especially role_mismatch)
          3. run_drift_scan()           — detect note mismatches + stale links + auto-fix
        Automatic rank reconciliation is paused while guild rank source accuracy
        is investigated (issue #51). Integrity checks still report mismatches.
        """
        audit_channel = self.discord_bot.get_channel(self.audit_channel_id)
        guild = audit_channel.guild if audit_channel else None

        if not guild:
            logger.error("Could not find Discord guild with audit channel")
            return

        try:
            async with SyncLogEntry(self.db_pool, "discord_bot") as log:
                sync_stats = await sync_discord_members(self.db_pool, guild)
                log.stats = sync_stats

                await run_integrity_check(self.db_pool)
                await run_drift_scan(self.db_pool)

                await self._report_discord_ranks(guild)

                purge_stats = await purge_fully_departed_players(self.db_pool)
                if audit_channel and purge_stats.get("purged", 0) > 0:
                    names = ", ".join(purge_stats["names"])
                    await audit_channel.send(embed=discord.Embed(
                        title="🗑️ Departed Players Removed",
                        description=(
                            f"**{purge_stats['purged']}** player record(s) purged "
                            f"(no characters, no Discord):\n{names}"
                        ),
                        color=0x888888,
                    ))

        except Exception as exc:
            logger.error("Discord sync pipeline failed: %s", exc, exc_info=True)
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "discord_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "discord_sync_failed", "critical",
                f"The Discord member sync pipeline encountered an unexpected error: {exc}",
                result["is_first_occurrence"],
            )

    async def run_addon_sync(self, addon_data: list[dict]):
        """Process addon upload and run downstream pipeline.

        Pipeline:
          1. sync_addon_data()          — write guild/officer notes to DB
          2. run_integrity_check()      — detect orphans and other issues
          3. run_drift_scan()           — detect duplicate links + auto-fix
          4. send_sync_summary()        — Discord report if notable

        Note: run_matching() is NOT called here. Use POST /api/identity/run-matching
        to trigger the matching engine as an admin action.
        """
        channel = self._get_audit_channel()

        try:
            async with SyncLogEntry(self.db_pool, "addon_upload") as log:
                start = time.time()

                # Step 1: Write guild/officer notes to DB
                addon_stats = await sync_addon_data(self.db_pool, addon_data)
                log.stats = {"found": addon_stats["processed"], "updated": addon_stats["updated"]}

                # Step 2: Detect all other issue types
                integrity_stats = await run_integrity_check(self.db_pool)

                # Step 3: Drift scan + auto-mitigations
                drift_stats = await run_drift_scan(self.db_pool)

                duration = time.time() - start

                total_new = integrity_stats.get("total_new", 0) + drift_stats.get("total_new", 0)
                if channel and total_new > 0:
                    await send_new_issues_report(self.db_pool, channel)

                if channel:
                    combined_stats = {**addon_stats, **integrity_stats, "drift": drift_stats}
                    await send_sync_summary(channel, "WoW Addon Upload", combined_stats, duration)

        except Exception as exc:
            logger.error("Addon sync pipeline failed: %s", exc, exc_info=True)
            if channel:
                await send_error(
                    channel,
                    "Addon Upload Sync Failed",
                    f"The WoW addon upload pipeline encountered an unexpected error:\n```{exc}```",
                )

    async def run_onboarding_check(self):
        """Run onboarding deadline checks and resume stalled sessions."""
        from .onboarding.deadline_checker import OnboardingDeadlineChecker
        checker = OnboardingDeadlineChecker(
            self.db_pool,
            self.discord_bot,
            self.audit_channel_id,
        )
        await checker.check_pending()

    async def run_crafting_sync(self, force: bool = False):
        """Run the crafting professions sync, then discover and enrich crafted items."""
        from .crafting_sync import run_crafting_sync
        try:
            stats = await run_crafting_sync(self.db_pool, self.blizzard_client, force=force)
            logger.info("Crafting sync complete: %s", stats)
        except Exception as exc:
            logger.error("Crafting sync failed: %s", exc, exc_info=True)
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "crafting_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "crafting_sync_failed", "critical",
                str(exc),
                result["is_first_occurrence"],
            )
            return  # don't run follow-on steps if recipe sync itself failed

        # Phase 2: discover crafted items not yet in wow_items and link them.
        # Runs after every crafting sync so newly-learned patterns surface promptly.
        try:
            from .item_recipe_link_sync import discover_and_link_crafted_items
            link_stats = await discover_and_link_crafted_items(
                self.db_pool, self.blizzard_client
            )
            logger.info("Crafted item discovery complete: %s", link_stats)
        except Exception as exc:
            logger.error("Crafted item discovery failed: %s", exc, exc_info=True)

        # Enrich any newly-stubbed items (Wowhead tooltips + icons).
        try:
            from guild_portal.services.item_service import enrich_unenriched_items
            enriched, enrich_errors = await enrich_unenriched_items(self.db_pool)
            logger.info(
                "Post-crafting enrichment: %d items enriched, %d errors",
                enriched, len(enrich_errors),
            )
        except Exception as exc:
            logger.error("Post-crafting enrichment failed: %s", exc, exc_info=True)

    async def run_roleless_prune(self):
        """Prune Discord members with no guild role for 30+ days and no linked characters."""
        channel = self._get_audit_channel()
        guild = channel.guild if channel else None
        try:
            stats = await prune_roleless_members(self.db_pool, guild)
            logger.info("Roleless prune complete: %s", stats)
            if channel and stats.get("errors", 0) > 0:
                await send_error(
                    channel,
                    "Roleless Member Prune Errors",
                    f"{stats['errors']} member(s) could not be kicked.\n"
                    "Check that the bot has **Kick Members** permission.",
                )
            if channel and stats.get("pruned", 0) > 0:
                embed = discord.Embed(
                    title="🧹 Roleless Member Prune Complete",
                    description=(
                        f"**{stats['pruned']}** member(s) removed after 30+ days without a guild role.\n"
                        f"**{stats.get('skipped_has_chars', 0)}** skipped (had characters linked)."
                    ),
                    color=0xFFA500,
                )
                await channel.send(embed=embed)
        except Exception as exc:
            logger.error("Roleless prune failed: %s", exc, exc_info=True)
            if channel:
                await send_error(
                    channel,
                    "Roleless Member Prune Failed",
                    f"The roleless member prune encountered an unexpected error:\n```{exc}```",
                )

    async def run_activity_prune(self):
        """Prune user_activity rows older than 90 days. Runs weekly on Sunday at 3:30 AM UTC."""
        try:
            async with self.db_pool.acquire() as conn:
                result = await conn.execute(
                    "DELETE FROM common.user_activity WHERE activity_date < CURRENT_DATE - 90"
                )
            logger.info("Activity prune complete: %s", result)
        except Exception as exc:
            logger.error("Activity prune failed: %s", exc, exc_info=True)
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "activity_prune_failed",
                "warning",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "activity_prune_failed", "warning",
                f"The user activity retention prune job failed: {exc}",
                result["is_first_occurrence"],
            )

    async def run_weekly_progression_sweep(self):
        """Weekly full progression sweep: snapshots + achievement sync (all characters).

        Runs Sunday at 4:30 AM UTC. Uses force_full=True so every character gets
        achievement data refreshed regardless of last_login_timestamp.
        """
        try:
            snapshot_count = await create_weekly_snapshot(self.db_pool)
            logger.info("Weekly snapshot: %d characters snapshotted", snapshot_count)

            all_chars, _ = await load_characters_for_progression_sync(
                self.db_pool, force_full=True
            )
            ach_stats = await sync_achievements(
                self.db_pool, self.blizzard_client, all_chars, force_full=True
            )
            logger.info("Weekly achievement sync complete: %s", ach_stats)
        except Exception as exc:
            logger.error("Weekly progression sweep failed: %s", exc, exc_info=True)

    async def run_bnet_character_refresh(self):
        """Daily refresh of Battle.net character lists for all linked players.

        Runs at 3:15 AM UTC, after nightly Blizzard sync and crafting sync.
        Fetches character lists from the Battle.net profile API for every player
        with a linked Battle.net account, refreshing tokens as needed.
        """
        from .bnet_character_sync import get_valid_access_token, sync_bnet_characters
        from sv_common.errors import report_error, resolve_issue
        from guild_portal.services.error_routing import maybe_notify_discord

        try:
            async with self.db_pool.acquire() as conn:
                rows = await conn.fetch(
                    "SELECT player_id, battletag FROM guild_identity.battlenet_accounts"
                )

            if not rows:
                logger.info("Battle.net character refresh: no linked accounts")
                return

            refreshed = 0
            new_chars = 0
            errors = 0
            skipped = 0

            for row in rows:
                player_id = row["player_id"]
                battletag = row["battletag"] or f"player#{player_id}"

                try:
                    access_token = await get_valid_access_token(self.db_pool, player_id)
                    if access_token is None:
                        # Token expiry is expected (Blizzard tokens last 24h, no refresh tokens).
                        # The player will re-sync via the Refresh Characters button when they visit.
                        logger.info(
                            "Battle.net refresh: token expired for %s — skipping until player re-links",
                            battletag,
                        )
                        skipped += 1
                        continue

                    stats = await sync_bnet_characters(self.db_pool, player_id, access_token)
                    refreshed += 1
                    new_chars += stats.get("new_characters", 0)

                    # Clear any open errors for this player on success
                    await resolve_issue(self.db_pool, "bnet_token_expired", identifier=battletag)
                    await resolve_issue(self.db_pool, "bnet_sync_error", identifier=battletag)

                except Exception as exc:
                    logger.error(
                        "Battle.net character refresh failed for %s: %s",
                        battletag, exc, exc_info=True,
                    )
                    errors += 1
                    result = await report_error(
                        self.db_pool,
                        "bnet_sync_error",
                        "warning",
                        f"Battle.net character sync failed for {battletag}: {exc}",
                        "scheduler",
                        details={"player_id": player_id, "battletag": battletag, "error": str(exc)},
                        identifier=battletag,
                    )
                    await maybe_notify_discord(
                        self.db_pool, self.discord_bot, self.audit_channel_id,
                        "bnet_sync_error", "warning",
                        f"Battle.net sync failed for **{battletag}**: {exc}",
                        result["is_first_occurrence"],
                    )

            logger.info(
                "Battle.net character refresh complete: refreshed=%d new_chars=%d skipped=%d errors=%d",
                refreshed, new_chars, skipped, errors,
            )

        except Exception as exc:
            logger.error("Battle.net character refresh job failed: %s", exc, exc_info=True)
            result = await report_error(
                self.db_pool,
                "bnet_sync_error",
                "critical",
                f"Battle.net character refresh job crashed: {exc}",
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "bnet_sync_error", "critical",
                f"Battle.net character refresh job crashed: {exc}",
                result["is_first_occurrence"],
            )

    async def run_wcl_sync(self):
        """Warcraft Logs sync pipeline. Runs daily at 5 AM UTC.

        Pipeline:
          1. Load wcl_config from guild_identity.wcl_config
          2. If not configured or sync disabled, skip
          3. Decrypt credentials, initialize WarcraftLogsClient
          4. Sync guild reports (last 25)
          5. Sync character parses for active characters
          6. Update wcl_config timestamps
        """
        from .wcl_sync import load_wcl_config, sync_guild_reports, sync_character_parses, sync_report_parses
        from .warcraftlogs_client import WarcraftLogsClient, WarcraftLogsError

        config = await load_wcl_config(self.db_pool)
        if not config:
            logger.info("WCL sync: no config row found — skipping")
            return
        if not config.get("is_configured") or not config.get("sync_enabled"):
            logger.info("WCL sync: not configured or disabled — skipping")
            return

        client_id = config.get("client_id") or ""
        encrypted_secret = config.get("client_secret_encrypted") or ""
        guild_name = config.get("wcl_guild_name") or ""
        server_slug = config.get("wcl_server_slug") or ""
        region = config.get("wcl_server_region") or "us"
        config_id = config["id"]

        if not client_id or not encrypted_secret or not guild_name:
            logger.warning("WCL sync: incomplete config — skipping")
            return

        # Decrypt client secret
        try:
            jwt_secret = os.environ.get("JWT_SECRET_KEY", "")
            from sv_common.crypto import decrypt_secret
            client_secret = decrypt_secret(encrypted_secret, jwt_secret)
        except Exception as exc:
            logger.error("WCL sync: failed to decrypt client secret: %s", exc)
            return

        wcl_client = WarcraftLogsClient(client_id, client_secret)
        try:
            await wcl_client.initialize()

            report_stats = await sync_guild_reports(
                self.db_pool, wcl_client, guild_name, server_slug, region
            )
            logger.info("WCL report sync complete: %s", report_stats)

            # Sync character parses — use currently active characters
            async with self.db_pool.acquire() as conn:
                char_rows = await conn.fetch(
                    """SELECT id, character_name AS name
                       FROM guild_identity.wow_characters
                       WHERE removed_at IS NULL AND in_guild = TRUE
                       ORDER BY character_name"""
                )
            characters = [dict(r) for r in char_rows]

            parse_stats = await sync_character_parses(
                self.db_pool, wcl_client, characters, server_slug, region
            )
            logger.info("WCL parse sync complete: %s", parse_stats)

            # Step 3: Report-based parse sync — covers all raid attendees,
            # not just characters with public WCL profiles.
            # Fetch zone name map once, then pull current-tier reports.
            try:
                zone_name_map = await wcl_client.get_world_zones()
            except Exception:
                zone_name_map = {}

            # Derive current WCL zone IDs from current raid season's boss names
            site_cfg = get_site_config()
            current_raid_ids: list[int] = []
            if site_cfg:
                async with self.db_pool.acquire() as conn:
                    season_row = await conn.fetchrow(
                        """SELECT current_raid_ids
                           FROM patt.raid_seasons
                           WHERE is_active = TRUE
                           LIMIT 1"""
                    )
                if season_row and season_row["current_raid_ids"]:
                    current_raid_ids = season_row["current_raid_ids"]

            # Find WCL zone IDs that correspond to the current raid tier
            current_wcl_zone_ids: list[int] = []
            if current_raid_ids:
                async with self.db_pool.acquire() as conn:
                    zone_rows = await conn.fetch(
                        """SELECT DISTINCT rr.zone_id
                           FROM guild_identity.raid_reports rr
                           WHERE rr.zone_id IS NOT NULL
                             AND array_length(rr.encounter_ids, 1) > 0
                             AND LOWER(rr.zone_name) IN (
                                 SELECT DISTINCT LOWER(crp.boss_name)
                                 FROM guild_identity.character_raid_progress crp
                                 WHERE crp.raid_id = ANY($1)
                             )""",
                        current_raid_ids,
                    )
                current_wcl_zone_ids = [r["zone_id"] for r in zone_rows]

            # If zone derivation failed, just pull all recent reports
            # that have encounter data (better than nothing)
            zone_filter_sql = (
                "AND zone_id = ANY($2)" if current_wcl_zone_ids else ""
            )
            zone_params: list = [20]
            if current_wcl_zone_ids:
                zone_params = [current_wcl_zone_ids, 20]

            async with self.db_pool.acquire() as conn:
                if current_wcl_zone_ids:
                    report_rows = await conn.fetch(
                        """SELECT report_code
                           FROM guild_identity.raid_reports
                           WHERE array_length(encounter_ids, 1) > 0
                             AND zone_id = ANY($1)
                           ORDER BY raid_date DESC
                           LIMIT $2""",
                        current_wcl_zone_ids,
                        20,
                    )
                else:
                    report_rows = await conn.fetch(
                        """SELECT report_code
                           FROM guild_identity.raid_reports
                           WHERE array_length(encounter_ids, 1) > 0
                           ORDER BY raid_date DESC
                           LIMIT $1""",
                        20,
                    )
            report_codes = [r["report_code"] for r in report_rows]

            if report_codes:
                report_parse_stats = await sync_report_parses(
                    self.db_pool, wcl_client, report_codes, zone_name_map
                )
                logger.info("WCL report parse sync: %s", report_parse_stats)
            else:
                logger.info("WCL report parse sync: no eligible reports found")

            # Update sync status
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    """UPDATE guild_identity.wcl_config
                       SET last_sync = NOW(), last_sync_status = 'success',
                           last_sync_error = NULL, updated_at = NOW()
                       WHERE id = $1""",
                    config_id,
                )

        except WarcraftLogsError as exc:
            logger.error("WCL sync failed (WCL API error): %s", exc, exc_info=True)
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    """UPDATE guild_identity.wcl_config
                       SET last_sync = NOW(), last_sync_status = 'error',
                           last_sync_error = $1, updated_at = NOW()
                       WHERE id = $2""",
                    str(exc)[:500],
                    config_id,
                )
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "wcl_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "wcl_sync_failed", "critical",
                str(exc),
                result["is_first_occurrence"],
            )
        except Exception as exc:
            logger.error("WCL sync pipeline failed: %s", exc, exc_info=True)
            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    """UPDATE guild_identity.wcl_config
                       SET last_sync = NOW(), last_sync_status = 'error',
                           last_sync_error = $1, updated_at = NOW()
                       WHERE id = $2""",
                    str(exc)[:500],
                    config_id,
                )
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "wcl_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "wcl_sync_failed", "critical",
                str(exc),
                result["is_first_occurrence"],
            )
        finally:
            await wcl_client.close()

    async def run_ah_sync(self):
        """Auction House price sync pipeline. Runs every hour at :15.

        Pipeline:
          1. Load active_connected_realm_ids from site_config (resolve if empty)
          2. Call sync_ah_prices() — fetch commodities (realm_id=0) + per-realm auctions
          3. Daily cleanup of old price history (runs on the first call each day)
        """
        from .ah_sync import sync_ah_prices, cleanup_old_prices, get_active_connected_realm_ids

        try:
            # Load connected realm IDs from site_config
            connected_realm_ids: list[int] = []
            home_realm_slug: str | None = None

            async with self.db_pool.acquire() as conn:
                row = await conn.fetchrow(
                    "SELECT connected_realm_id, home_realm_slug, active_connected_realm_ids FROM common.site_config LIMIT 1"
                )
            if row:
                home_realm_slug = row["home_realm_slug"]
                stored_ids = row["active_connected_realm_ids"] or []
                connected_realm_ids = list(stored_ids)

            # Resolve the home realm ID if not yet stored
            if not connected_realm_ids and home_realm_slug:
                logger.info("AH sync: resolving connected realm IDs for slug '%s'", home_realm_slug)
                connected_realm_ids = await get_active_connected_realm_ids(
                    self.db_pool, self.blizzard_client
                )
                if not connected_realm_ids:
                    # Fall back to just the home realm
                    crid = await self.blizzard_client.get_connected_realm_id(home_realm_slug)
                    if crid:
                        connected_realm_ids = [crid]

                if connected_realm_ids:
                    async with self.db_pool.acquire() as conn:
                        await conn.execute(
                            "UPDATE common.site_config SET connected_realm_id = $1, active_connected_realm_ids = $2",
                            connected_realm_ids[0],
                            connected_realm_ids,
                        )
                    logger.info("AH sync: cached %d active realm(s): %s", len(connected_realm_ids), connected_realm_ids)

            # Daily refresh of active realm list (runs on the first sync after midnight)
            from datetime import datetime, timezone
            now_utc = datetime.now(timezone.utc)
            if now_utc.hour == 0 and home_realm_slug:
                try:
                    refreshed_ids = await get_active_connected_realm_ids(
                        self.db_pool, self.blizzard_client
                    )
                    if refreshed_ids:
                        connected_realm_ids = refreshed_ids
                        async with self.db_pool.acquire() as conn:
                            await conn.execute(
                                "UPDATE common.site_config SET active_connected_realm_ids = $1",
                                connected_realm_ids,
                            )
                        logger.info("AH sync: refreshed active realm list: %s", connected_realm_ids)
                except Exception as refresh_exc:
                    logger.warning("AH sync: realm list refresh failed (non-fatal): %s", refresh_exc)

            if not connected_realm_ids:
                logger.warning("AH sync: no connected_realm_ids available — skipping")
                return

            stats = await sync_ah_prices(self.db_pool, self.blizzard_client, connected_realm_ids)
            logger.info("AH sync complete: %s", stats)

            # Run cleanup once per day (on the first sync after midnight)
            if now_utc.hour == 0:
                cleanup_stats = await cleanup_old_prices(self.db_pool)
                logger.info("AH cleanup: %s", cleanup_stats)

        except Exception as exc:
            logger.error("AH sync failed: %s", exc, exc_info=True)
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "ah_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "ah_sync_failed", "critical",
                str(exc),
                result["is_first_occurrence"],
            )

    async def run_attendance_processing(self):
        """Voice attendance post-processing pipeline. Runs every 30 minutes.

        Picks up events that ended ≥30 minutes ago, have voice_tracking_enabled,
        and have not yet been processed. Runs both WCL and voice passes.

        Also snapshots signup data for events that have started but not yet
        been snapshotted (was_available + raid_helper_status).
        """
        from .attendance_processor import (
            get_unprocessed_events,
            get_unsnapshotted_events,
            process_event,
            snapshot_event_signups,
        )

        try:
            # Check if feature is enabled
            async with self.db_pool.acquire() as conn:
                enabled = await conn.fetchval(
                    "SELECT attendance_feature_enabled FROM common.discord_config LIMIT 1"
                )
            if not enabled:
                return

            # --- Signup snapshot pass (runs at event start) ---
            unsnapshotted = await get_unsnapshotted_events(self.db_pool)
            for event in unsnapshotted:
                logger.info(
                    "Signup snapshot: event %d (%s) started %s",
                    event["id"],
                    event["title"],
                    event["start_time_utc"],
                )
                await snapshot_event_signups(self.db_pool, event["id"])

            # --- Attendance processing pass (runs 30 min after event end) ---
            events = await get_unprocessed_events(self.db_pool)
            if not events:
                return

            audit_channel = self._get_audit_channel()
            for event in events:
                logger.info(
                    "Attendance processing: event %d (%s) ended %s",
                    event["id"],
                    event["title"],
                    event["end_time_utc"],
                )
                await process_event(self.db_pool, event["id"], audit_channel)

        except Exception as exc:
            logger.error("Attendance processing failed: %s", exc, exc_info=True)
            from sv_common.errors import report_error
            from guild_portal.services.error_routing import maybe_notify_discord
            result = await report_error(
                self.db_pool,
                "attendance_sync_failed",
                "critical",
                str(exc),
                "scheduler",
                details={"error": str(exc)},
            )
            await maybe_notify_discord(
                self.db_pool, self.discord_bot, self.audit_channel_id,
                "attendance_sync_failed", "critical",
                str(exc),
                result["is_first_occurrence"],
            )

    async def run_weekly_error_digest(self):
        """Post a grouped summary of all open errors to the audit channel.

        Runs Sunday 8:00 AM UTC. Silent if no open errors.
        """
        from sv_common.errors import get_unresolved

        audit_channel = self._get_audit_channel()
        if audit_channel is None:
            logger.warning("Weekly error digest: audit channel not available")
            return

        try:
            errors = await get_unresolved(self.db_pool, limit=200)
        except Exception as exc:
            logger.error("Weekly error digest: failed to fetch errors: %s", exc)
            return

        if not errors:
            logger.info("Weekly error digest: no open errors")
            return

        embeds = _build_digest_embeds(errors)
        try:
            for i in range(0, len(embeds), 10):
                await audit_channel.send(embeds=embeds[i:i + 10])
        except Exception as exc:
            logger.error("Weekly error digest: failed to post to Discord: %s", exc)

    async def run_archon_sync(self):
        """Retain the legacy job entry point without fetching an admin-only source."""
        logger.info("Archon BIS sync: provider is admin-only; scheduled sync skipped")

    async def run_encounter_probe(self):
        """Hourly patch-signal probe. Runs at :05 past each hour.

        Counts raid encounters in landing.blizzard_journal_encounters and compares
        to the cached baseline in site_config.bis_encounter_count. When the count
        rises, member-visible active targets are reset to 1-day backoff so the
        daily sync picks them up immediately after a patch.
        """
        try:
            async with self.db_pool.acquire() as conn:
                count = await conn.fetchval(
                    "SELECT COUNT(*) FROM landing.blizzard_journal_encounters"
                    " WHERE instance_type = 'raid'"
                )

            baseline = get_bis_encounter_baseline()

            if baseline is None:
                # First probe run — record the baseline without triggering a reset
                async with self.db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE common.site_config SET bis_encounter_count = $1",
                        count,
                    )
                set_bis_encounter_baseline(count)
                logger.info("Encounter probe: baseline initialised to %d raid encounters", count)
                return

            if count <= baseline:
                return  # no-op — no log spam on steady-state runs

            new_encounters = count - baseline
            logger.info(
                "Patch signal: %d new raid encounter(s) detected (was %d, now %d)"
                " — resetting member-visible scrape targets to daily",
                new_encounters, baseline, count,
            )

            async with self.db_pool.acquire() as conn:
                await conn.execute(
                    """
                    UPDATE config.bis_scrape_targets
                       SET check_interval_days = 1,
                           next_check_at       = NOW()
                     WHERE is_active = TRUE
                       AND source_id IN (
                               SELECT id
                                 FROM ref.bis_list_sources
                                WHERE is_active = TRUE
                                  AND NOT (COALESCE(origin, '') = ANY($1::text[]))
                           )
                    """,
                    list(HIDDEN_BIS_SOURCE_ORIGINS),
                )
                await conn.execute(
                    "UPDATE common.site_config SET bis_encounter_count = $1",
                    count,
                )

            set_bis_encounter_baseline(count)

        except Exception as exc:
            logger.error("Encounter probe failed: %s", exc, exc_info=True)

    async def run_bis_daily_sync(self, triggered_by: str = "scheduled"):
        """Daily BIS scrape + enrichment rebuild. Runs at 04:00 UTC.

        Fetches all active scrape targets whose next_check_at is due, calls
        sync_target() for each (with 2s intra-source rate limiting), rebuilds
        enrichment from landing data, captures a before/after delta, and records
        a bis_daily_runs row with full stats.
        """
        from datetime import datetime, timezone

        start_t = time.monotonic()
        logger.info("BIS daily sync: starting (triggered_by=%s)", triggered_by)

        counts = {"checked": 0, "changed": 0, "unchanged": 0, "failed": 0, "skipped": 0}
        notes_parts: list[str] = []

        try:
            async with self.db_pool.acquire() as conn:
                all_targets = await conn.fetch(
                    """
                    SELECT t.id, t.source_id, t.spec_id, t.hero_talent_id,
                           t.content_type, t.url, t.preferred_technique,
                           t.check_interval_days, t.items_found,
                           t.next_check_at, s.origin
                     FROM config.bis_scrape_targets t
                      JOIN ref.bis_list_sources s ON s.id = t.source_id
                     WHERE t.is_active = TRUE
                       AND s.is_active = TRUE
                       AND NOT (COALESCE(s.origin, '') = ANY($1::text[]))
                     ORDER BY t.source_id, t.spec_id
                    """,
                    list(HIDDEN_BIS_SOURCE_ORIGINS),
                )

            now = datetime.now(timezone.utc)
            due_targets = []
            for t in all_targets:
                t_dict = dict(t)
                if t_dict.get("next_check_at") is None or t_dict["next_check_at"] <= now:
                    due_targets.append(t_dict)
                else:
                    counts["skipped"] += 1

            prev_source_id = None
            blocked_origins: dict[str, str] = {}
            circuit_skip_counts: dict[str, int] = {}
            for target in due_targets:
                origin = target.get("origin", "")
                if origin in blocked_origins:
                    await _record_provider_circuit_skip(
                        self.db_pool,
                        target["id"],
                        target.get("preferred_technique") or "unknown",
                        target.get("items_found", 0),
                        blocked_origins[origin],
                    )
                    counts["skipped"] += 1
                    circuit_skip_counts[origin] = circuit_skip_counts.get(origin, 0) + 1
                    continue
                try:
                    if prev_source_id is not None and target["source_id"] == prev_source_id:
                        await asyncio.sleep(2.0)
                    result = await _bis_sync_target(
                        self.db_pool, target["id"], _target_row=target
                    )
                    counts["checked"] += 1
                    status = result.get("status", "failed")
                    if status in ("success", "partial"):
                        counts["changed"] += 1
                    elif status in ("unchanged", "skipped"):
                        counts["unchanged"] += 1
                    else:
                        counts["failed"] += 1
                    if result.get("provider_access_blocked"):
                        blocked_origins[origin] = result.get("error") or "provider access blocked"
                except Exception as exc:
                    logger.error(
                        "BIS daily sync: error on target %d: %s",
                        target["id"], exc, exc_info=True,
                    )
                    counts["checked"] += 1
                    counts["failed"] += 1
                prev_source_id = target["source_id"]

            for origin, skipped_count in sorted(circuit_skip_counts.items()):
                notes_parts.append(
                    f"{origin} provider circuit opened after access challenge; "
                    f"{skipped_count} remaining target(s) skipped"
                )

            # --- Phase 1.7-D: enrichment rebuild + delta capture ---
            before_snapshot: dict = {}
            after_snapshot: dict = {}
            before_trinket_count = 0
            after_bis_count = 0
            after_trinket_count = 0
            delta_added: list = []
            delta_removed: list = []

            try:
                async with self.db_pool.acquire() as conn:
                    before_snapshot = await _snapshot_bis_entries(
                        conn, HIDDEN_BIS_SOURCE_ORIGINS
                    )
                    before_trinket_count = await conn.fetchval(
                        """
                        SELECT COUNT(*)
                          FROM enrichment.trinket_ratings tr
                          JOIN ref.bis_list_sources bls ON bls.id = tr.source_id
                         WHERE bls.is_active = TRUE
                           AND NOT (COALESCE(bls.origin, '') = ANY($1::text[]))
                        """,
                        list(HIDDEN_BIS_SOURCE_ORIGINS),
                    ) or 0

                await _rebuild_bis_from_landing(self.db_pool)
                await _rebuild_trinket_ratings_from_landing(self.db_pool)
                await _rebuild_item_popularity_from_landing(self.db_pool)

                async with self.db_pool.acquire() as conn:
                    after_snapshot = await _snapshot_bis_entries(
                        conn, HIDDEN_BIS_SOURCE_ORIGINS
                    )
                    after_bis_count = await conn.fetchval(
                        """
                        SELECT COUNT(*)
                          FROM enrichment.bis_entries be
                          JOIN ref.bis_list_sources bls ON bls.id = be.source_id
                         WHERE bls.is_active = TRUE
                           AND NOT (COALESCE(bls.origin, '') = ANY($1::text[]))
                        """,
                        list(HIDDEN_BIS_SOURCE_ORIGINS),
                    ) or 0
                    after_trinket_count = await conn.fetchval(
                        """
                        SELECT COUNT(*)
                          FROM enrichment.trinket_ratings tr
                          JOIN ref.bis_list_sources bls ON bls.id = tr.source_id
                         WHERE bls.is_active = TRUE
                           AND NOT (COALESCE(bls.origin, '') = ANY($1::text[]))
                        """,
                        list(HIDDEN_BIS_SOURCE_ORIGINS),
                    ) or 0

                delta_added, delta_removed = _compute_delta(before_snapshot, after_snapshot)
                logger.info(
                    "BIS daily sync: enrichment rebuilt — %d bis_entries (%+d), "
                    "%d trinket_ratings (%+d); delta +%d/-%d items",
                    after_bis_count, after_bis_count - len(before_snapshot),
                    after_trinket_count, after_trinket_count - before_trinket_count,
                    len(delta_added), len(delta_removed),
                )
            except Exception as exc:
                notes_parts.append(f"enrichment rebuild failed: {exc}")
                logger.error("BIS daily sync: enrichment rebuild failed: %s", exc, exc_info=True)

            duration = round(time.monotonic() - start_t, 2)
            notes_str = "\n".join(notes_parts) if notes_parts else None

            run_id: int | None = None
            async with self.db_pool.acquire() as conn:
                run_id = await conn.fetchval(
                    """
                    INSERT INTO landing.bis_daily_runs
                        (triggered_by, targets_checked, targets_changed, targets_unchanged,
                         targets_failed, targets_skipped,
                         bis_entries_before, bis_entries_after,
                         trinket_ratings_before, trinket_ratings_after,
                         delta_added, delta_removed,
                         duration_seconds, notes)
                    VALUES ($1, $2, $3, $4, $5, $6, $7, $8, $9, $10, $11, $12, $13, $14)
                    RETURNING id
                    """,
                    triggered_by,
                    counts["checked"], counts["changed"], counts["unchanged"],
                    counts["failed"], counts["skipped"],
                    len(before_snapshot), after_bis_count,
                    before_trinket_count, after_trinket_count,
                    json.dumps(delta_added) if delta_added else None,
                    json.dumps(delta_removed) if delta_removed else None,
                    duration,
                    notes_str,
                )

            logger.info(
                "BIS daily sync: complete — checked=%d changed=%d unchanged=%d "
                "failed=%d skipped=%d (%.1fs)",
                counts["checked"], counts["changed"], counts["unchanged"],
                counts["failed"], counts["skipped"], duration,
            )

            # --- Phase 1.7-E: email report ---
            await self._send_bis_daily_email(
                run_id=run_id,
                triggered_by=triggered_by,
                counts=counts,
                before_snapshot=before_snapshot,
                after_bis_count=after_bis_count,
                before_trinket_count=before_trinket_count,
                after_trinket_count=after_trinket_count,
                delta_added=delta_added,
                delta_removed=delta_removed,
                duration=duration,
                notes_str=notes_str,
            )

        except Exception as exc:
            logger.error("BIS daily sync: pipeline failed: %s", exc, exc_info=True)

    async def _send_bis_daily_email(
        self,
        run_id: int | None,
        triggered_by: str,
        counts: dict,
        before_snapshot: dict,
        after_bis_count: int,
        before_trinket_count: int,
        after_trinket_count: int,
        delta_added: list,
        delta_removed: list,
        duration: float,
        notes_str: str | None,
    ) -> None:
        """Compose and send the BIS daily sync email. Errors are logged but never propagate."""
        from datetime import datetime, timezone

        try:
            smtp_cfg = get_smtp_config()
            report_email = get_bis_report_email()
            if not (smtp_cfg and report_email):
                return

            # Decrypt SMTP password (stored encrypted in site_config)
            jwt_secret = os.environ.get("JWT_SECRET_KEY", "")
            from sv_common.crypto import decrypt_secret
            try:
                plaintext_pw = decrypt_secret(smtp_cfg.password, jwt_secret)
            except Exception:
                plaintext_pw = smtp_cfg.password  # will fail at send if still encrypted

            smtp_decrypted = SmtpConfig(
                host=smtp_cfg.host,
                port=smtp_cfg.port,
                user=smtp_cfg.user,
                password=plaintext_pw,
                from_address=smtp_cfg.from_address,
            )

            from sv_common.guild_sync.bis_email import compose_bis_report
            from sv_common.email import send_email, EmailSendError

            run_data = {
                "run_at": datetime.now(timezone.utc),
                "triggered_by": triggered_by,
                "targets_checked": counts["checked"],
                "targets_changed": counts["changed"],
                "targets_failed": counts["failed"],
                "targets_skipped": counts["skipped"],
                "bis_entries_before": len(before_snapshot),
                "bis_entries_after": after_bis_count,
                "trinket_ratings_before": before_trinket_count,
                "trinket_ratings_after": after_trinket_count,
                "delta_added": delta_added,
                "delta_removed": delta_removed,
                "patch_signal": False,
                "duration_seconds": duration,
                "notes": notes_str,
            }

            async with self.db_pool.acquire() as _lconn:
                spec_rows = await _lconn.fetch(
                    "SELECT s.id, s.name AS spec_name, c.name AS class_name"
                    " FROM ref.specializations s JOIN ref.classes c ON c.id = s.class_id"
                )
                source_rows = await _lconn.fetch(
                    """
                    SELECT id, name
                      FROM ref.bis_list_sources
                     WHERE is_active = TRUE
                       AND NOT (COALESCE(origin, '') = ANY($1::text[]))
                    """,
                    list(HIDDEN_BIS_SOURCE_ORIGINS),
                )
            spec_map = {r["id"]: {"spec_name": r["spec_name"], "class_name": r["class_name"]} for r in spec_rows}
            source_map = {r["id"]: r["name"] for r in source_rows}

            subject, html_body = compose_bis_report(
                run_data=run_data,
                guild_name=get_guild_name(),
                app_url=get_app_url(),
                spec_map=spec_map,
                source_map=source_map,
            )

            await send_email(smtp_decrypted, report_email, subject, html_body)
            logger.info("BIS daily sync: email sent to %s", report_email)

            if run_id is not None:
                async with self.db_pool.acquire() as conn:
                    await conn.execute(
                        "UPDATE landing.bis_daily_runs SET email_sent_at = NOW() WHERE id = $1",
                        run_id,
                    )

        except Exception as exc:
            logger.error("BIS daily sync: email failed: %s", exc, exc_info=True)
            if run_id is not None:
                try:
                    async with self.db_pool.acquire() as conn:
                        await conn.execute(
                            """UPDATE landing.bis_daily_runs
                               SET notes = CASE
                                   WHEN notes IS NULL THEN $2
                                   ELSE notes || E'\\n' || $2
                               END
                               WHERE id = $1""",
                            run_id,
                            f"email failed: {exc}",
                        )
                except Exception:
                    pass  # don't cascade errors

    async def trigger_full_report(self):
        """Manual trigger: send a full report of ALL unresolved issues."""
        channel = self._get_audit_channel()
        if channel:
            await send_new_issues_report(self.db_pool, channel, force_full=True)

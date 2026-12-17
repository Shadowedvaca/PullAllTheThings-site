"""Browser coverage of routine rank discrepancies and recording a review."""

from datetime import datetime, timezone
from types import SimpleNamespace

from playwright.sync_api import Page, expect

from guild_portal.services.rank_audit import CharacterRankReview, RankReview
from sv_common.db.models import GuildRank


def test_rank_review_shows_routine_discrepancies_and_records_decision(
    page: Page, live_test_url: str, e2e_database, monkeypatch
):
    e2e_database.player.guild_rank = GuildRank(id=4, name="Officer", level=4)
    e2e_database.player.guild_rank_id = 4
    case = RankReview(
        player_id=2,
        name="Fixture member",
        guild="retail:synthetic:roster",
        source="blizzard_api",
        observed_at=None,
        winning_character="Fixturemain",
        expected_rank="Member",
        expected_discord_role="Member",
        website_rank="Initiate",
        previous_website_rank="Initiate",
        website_source="wow_character",
        source_outcome="unchanged",
        discord_roles=("Veteran",),
        discord_seen=None,
        discord_current=True,
        status="Discrepancy",
        reason="Compare the observations before deciding how to correct the discrepancy.",
        characters=[
            CharacterRankReview(
                name="Fixturealt",
                realm="synthetic",
                guild="retail:synthetic:roster",
                observed_at=None,
                raw_rank=4,
                actual_rank="Initiate",
                expected_rank="Member",
                recommendation="Promote in WoW",
            )
        ],
        last_action=None,
    )
    submitted = []

    async def reviews(db, player_id=None):
        return [case]

    async def review_action(db, actor, player_id, action):
        submitted.append((actor.id, player_id, action))
        return True

    monkeypatch.setattr(
        "guild_portal.pages.admin_pages.rank_audit.load_rank_reviews", reviews
    )
    monkeypatch.setattr(
        "guild_portal.pages.admin_pages.rank_audit.record_rank_review", review_action
    )

    path = "/admin/data-quality"
    page.goto(f"{live_test_url}/login?next={path}")
    page.locator("#discord_username").fill("synthetic-member")
    page.locator("#password").fill("synthetic-password")
    page.get_by_role("button", name="Sign In").click()
    role_mismatch = page.locator("#rule-role_mismatch")
    expect(role_mismatch.get_by_role("heading", name="Role Mismatch")).to_be_visible()
    role_mismatch.get_by_role("link", name="Review flagged ranks").click()
    expect(page.get_by_role("heading", name="Data Quality")).to_be_visible()
    role_mismatch.locator("summary").filter(has_text="Fixture member").click()
    expect(role_mismatch.get_by_text("Fixturealt")).to_be_visible()
    expect(page.get_by_text("Promote in WoW")).to_be_visible()
    expect(page.get_by_text("Veteran", exact=True)).to_be_visible()
    role_mismatch.get_by_label("Review action").select_option("rank_recheck")
    role_mismatch.get_by_role("button", name="Record review").click()
    expect(role_mismatch.get_by_role("status")).to_have_text("Review recorded.")
    assert submitted == [(1, 2, "rank_recheck")]


def test_rank_audit_shows_unknown_discord_result_after_bot_write(
    page: Page, live_test_url: str, e2e_database, monkeypatch
):
    e2e_database.player.guild_rank = GuildRank(id=4, name="Officer", level=4)
    e2e_database.player.guild_rank_id = 4

    async def history(db):
        return [
            SimpleNamespace(
                player_id=2,
                player=SimpleNamespace(display_name="Fixture member"),
                created_at=datetime.now(timezone.utc),
                action="rank_discord_reconciliation",
                details={
                    "actor": "Discord bot",
                    "outcome": "Needs review",
                    "reason": "Discord role state could not be verified",
                    "before": {"discord": ["Member"]},
                    "after": {"discord": None, "observed": False},
                    "expected_discord_role": "Officer",
                },
            )
        ]

    monkeypatch.setattr(
        "guild_portal.pages.admin_pages.rank_audit.rank_review_history", history
    )

    path = "/admin/audit-log?show=rank_reviews"
    page.goto(f"{live_test_url}/login?next={path}")
    page.locator("#discord_username").fill("synthetic-member")
    page.locator("#password").fill("synthetic-password")
    page.get_by_role("button", name="Sign In").click()

    row = page.get_by_role("row", name="Fixture member", exact=False)
    expect(row.get_by_text("Discord bot role correction")).to_be_visible()
    expect(row.get_by_text("Discord: Member → Unknown")).to_be_visible()
    expect(row.get_by_text("Expected: Officer")).to_be_visible()
    expect(row.get_by_text("Needs review")).to_be_visible()

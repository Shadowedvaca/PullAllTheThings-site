"""Browser coverage of routine rank discrepancies and recording a review."""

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

    path = "/admin/data-quality/rank-review?player_id=2"
    page.goto(f"{live_test_url}/login?next={path}")
    page.locator("#discord_username").fill("synthetic-member")
    page.locator("#password").fill("synthetic-password")
    page.get_by_role("button", name="Sign In").click()
    expect(page.get_by_role("heading", name="Rank Review")).to_be_visible()
    expect(page.get_by_text("Fixturealt")).to_be_visible()
    expect(page.get_by_text("Promote in WoW")).to_be_visible()
    expect(page.get_by_text("Veteran", exact=True)).to_be_visible()
    page.get_by_label("Review action").select_option("rank_recheck")
    page.get_by_role("button", name="Record review").click()
    expect(page.get_by_role("status")).to_have_text("Review recorded.")
    assert submitted == [(1, 2, "rank_recheck")]

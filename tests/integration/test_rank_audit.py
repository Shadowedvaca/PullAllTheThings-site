import pytest
from datetime import datetime, timedelta, timezone

from guild_portal.deps import COOKIE_NAME
from guild_portal.pages.admin_pages import _compute_best_rank
from guild_portal.services.rank_audit import (
    load_rank_reviews,
    rank_review_history,
    record_rank_review,
)
from sv_common.auth.sessions import issue_session_token
from sv_common.db.models import (
    DiscordUser,
    GuildRank,
    GuildSyncLog,
    Player,
    PlayerCharacter,
    User,
    WowCharacter,
)

RETAIL = "retail:us:synthetic:roster"
SECOND_GUILD = "forever:synthetic:roster"


async def seed_case(db, *, discord_roles=None, website_level=2, alt_ranks=()):
    now = datetime.now(timezone.utc)
    ranks = {
        level: GuildRank(name=name, level=level)
        for level, name in enumerate(
            ("Initiate", "Member", "Veteran", "Officer", "Guild Leader"), 1
        )
    }
    db.add_all(ranks.values())
    await db.flush()
    discord = DiscordUser(
        discord_id="synthetic-169",
        username="rank-fixture",
        is_present=True,
        all_guild_roles=discord_roles if discord_roles is not None else ["Member"],
        last_sync=now,
    )
    db.add(discord)
    await db.flush()
    player = Player(
        display_name="Rank fixture",
        guild_rank_id=ranks[website_level].id,
        discord_user_id=discord.id,
    )
    db.add(player)
    await db.flush()

    all_members = [(2, RETAIL), *alt_ranks]
    for guild in {guild for _, guild in all_members}:
        db.add(
            GuildSyncLog(
                source="blizzard_api",
                status="success",
                rank_guild=guild,
                rank_observed_at=now,
                rank_status="accepted",
            )
        )
    winner = None
    for index, (level, guild) in enumerate(all_members):
        character = WowCharacter(
            character_name=f"Toon{index}",
            realm_slug="synthetic",
            in_guild=True,
            guild_rank_id=ranks[level].id,
            wow_rank_observation={
                "source": "blizzard_api",
                "guild": guild,
                "observed_at": now.isoformat(),
                "raw_rank": 5 - level,
                "mapped_rank_id": ranks[level].id,
                "mapped_rank": ranks[level].name,
            },
        )
        db.add(character)
        await db.flush()
        db.add(
            PlayerCharacter(
                player_id=player.id,
                character_id=character.id,
                link_source="manual",
                confidence="confirmed",
            )
        )
        if index == 0:
            winner = character.id
    player.wow_rank_decision = {
        "guild": RETAIL,
        "source": "blizzard_api",
        "observed_at": now.isoformat(),
        "winning_character_id": winner,
        "candidate_rank_id": ranks[2].id,
        "previous_rank_id": ranks[website_level].id,
        "outcome": "unchanged",
        "reason": "fresh_roster",
    }
    await db.flush()
    return player, discord, ranks, now


async def test_discrepancies_include_routine_ranks_every_toon_and_extra_discord_flags(
    db_session,
):
    player, discord, _, _ = await seed_case(
        db_session,
        website_level=1,
        discord_roles=["Member", "Initiate"],
        alt_ranks=[(1, RETAIL), (3, SECOND_GUILD)],
    )
    review = (await load_rank_reviews(db_session, player.id))[0]

    assert review.status == "Discrepancy"
    assert review.expected_rank == review.expected_discord_role == "Member"
    assert review.website_rank == "Initiate"
    assert review.discord_roles == ("Member", "Initiate")
    assert review.winning_character == "Toon0"
    assert [
        (row.guild, row.actual_rank, row.expected_rank, row.recommendation)
        for row in review.characters
    ] == [
        (RETAIL, "Initiate", "Member", "Promote in WoW"),
        (SECOND_GUILD, "Veteran", "Member", "Demote in WoW"),
    ]

    player.guild_rank_id = player.wow_rank_decision["candidate_rank_id"]
    await db_session.flush()
    assert (await load_rank_reviews(db_session, player.id))[0].status == "Discrepancy"
    discord.all_guild_roles = ["Member"]
    await db_session.flush()
    assert (await load_rank_reviews(db_session, player.id))[0].status == "Discrepancy"


@pytest.mark.parametrize(
    ("reason", "expected"),
    [
        ("missing_source", "Confirm guild membership"),
        ("stale_snapshot", "Wait for a current roster"),
        ("unmapped_or_conflicting_rank", "Check the raw WoW rank"),
        ("ambiguous_identity", "Confirm the character identity"),
        ("privileged_review", "Review the access change"),
        ("manual_override", "Review the website rank override"),
    ],
)
async def test_held_review_names_source_reason_and_retains_observed_ranks(
    db_session, reason, expected
):
    player, _, ranks, now = await seed_case(db_session)
    if reason == "missing_source":
        player.wow_rank_decision = None
    elif reason == "stale_snapshot":
        player.wow_rank_decision = {
            **player.wow_rank_decision,
            "observed_at": (now - timedelta(hours=7)).isoformat(),
        }
    elif reason == "ambiguous_identity":
        db_session.add(
            GuildSyncLog(
                source="blizzard_api",
                status="error",
                rank_guild=RETAIL,
                rank_observed_at=now + timedelta(microseconds=1),
                rank_status="held",
                rank_reason=reason,
            )
        )
    elif reason == "manual_override":
        player.guild_rank_source = "admin_override"
    else:
        player.wow_rank_decision = {
            **player.wow_rank_decision,
            "outcome": "held",
            "reason": reason,
        }
    actor = Player(display_name="Synthetic reviewer", guild_rank=ranks[4])
    db_session.add(actor)
    await db_session.flush()

    review = (await load_rank_reviews(db_session, player.id))[0]
    assert review.status == "Held"
    assert review.reason.startswith(expected)
    assert review.website_rank == "Member" and review.discord_roles == ("Member",)
    assert await record_rank_review(db_session, actor, player.id, "rank_recheck")
    assert (await rank_review_history(db_session))[0].details["outcome"] == "Suppressed"


async def test_reported_discord_failure_needs_a_new_observation_to_verify(db_session):
    player, discord, ranks, _ = await seed_case(db_session, discord_roles=[])
    officer = Player(display_name="Synthetic reviewer", guild_rank=ranks[4])
    db_session.add(officer)
    await db_session.flush()
    assert await record_rank_review(
        db_session, officer, player.id, "rank_discord_failure"
    )

    discord.all_guild_roles = ["Member"]
    await db_session.flush()
    for _ in range(2):
        assert await record_rank_review(db_session, officer, player.id, "rank_recheck")
        assert (await rank_review_history(db_session))[0].details[
            "outcome"
        ] == "Recheck needed"

    discord.last_sync = datetime.now(timezone.utc)
    await db_session.flush()
    assert await record_rank_review(db_session, officer, player.id, "rank_recheck")
    latest = (await rank_review_history(db_session))[0]
    assert latest.details["verified"] is True
    assert latest.details["actor"] == "Synthetic reviewer"
    assert latest.details["outcome"] == "Verified"
    assert latest.details["after"] == {"website": "Member", "discord": ["Member"]}
    assert discord.all_guild_roles == ["Member"]


async def test_rank_review_page_and_history_require_authorized_actor(
    client, db_session
):
    player, _, ranks, _ = await seed_case(db_session, website_level=1)
    legacy_path = f"/admin/data-quality/rank-review?player_id={player.id}"
    path = f"/admin/data-quality?rank_review=true&player_id={player.id}"
    action_path = f"/admin/data-quality/rank-review/{player.id}"
    sign_in = await client.get(path, follow_redirects=False)
    assert sign_in.status_code == 302
    assert sign_in.next_request.url.params["next"] == path
    assert (
        await client.post(action_path, data={"action": "rank_recheck"})
    ).status_code == 403

    user = User(email="rank-review@example.invalid", password_hash="synthetic")
    db_session.add(user)
    await db_session.flush()
    actor = Player(
        display_name="Rank reviewer", website_user_id=user.id, guild_rank_id=ranks[4].id
    )
    db_session.add(actor)
    await db_session.flush()
    token = await issue_session_token(
        db_session, user_id=user.id, member_id=actor.id, rank_level=4
    )
    client.cookies.set(COOKIE_NAME, token.token)

    redirect = await client.get(legacy_path, follow_redirects=False)
    assert redirect.status_code == 302
    assert redirect.next_request.url.params["player_id"] == str(player.id)
    assert redirect.next_request.url.params["rank_review"] == "true"
    assert redirect.next_request.url.fragment == "rule-role_mismatch"

    page = await client.get(path)
    assert page.status_code == 200
    assert "Role Mismatch" in page.text
    assert "Rank fixture" in page.text and "Expected person rank" in page.text
    assert "Initiate" in page.text and "Member" in page.text
    assert (
        await client.post(action_path, data={"action": "apply_role"})
    ).status_code == 400
    response = await client.post(
        action_path, data={"action": "rank_no_change"}, follow_redirects=False
    )
    assert response.status_code == 303
    recorded_page = await client.get(response.headers["location"])
    assert "Review recorded." in recorded_page.text
    history = await client.get("/admin/audit-log?show=rank_reviews")
    assert history.status_code == 200
    assert "Rank reviewer" in history.text
    assert "No action" in history.text
    assert (await load_rank_reviews(db_session, player.id))[
        0
    ].website_rank == "Initiate"


@pytest.mark.parametrize(("website_level", "alt_level"), [(2, 4), (4, 2)])
async def test_player_manager_links_do_not_change_privileged_website_rank(
    db_session, website_level, alt_level
):
    player, _, _, _ = await seed_case(
        db_session,
        website_level=website_level,
        alt_ranks=[(alt_level, RETAIL)],
    )

    assert await _compute_best_rank(db_session, player.id) == (None, None)

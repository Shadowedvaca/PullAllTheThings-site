"""Browser coverage for Player Manager's GuildSync key lifecycle."""

import re
from datetime import datetime, timedelta, timezone
from uuid import UUID

from playwright.sync_api import expect
import pytest

from guild_portal.config import get_settings
from sv_common.db.models import GuildRank
from sv_common.guild_sync import forever_installations, forever_notes, scoped_rosters


SCOPE = {
    "scope_key": "fixture",
    "guild_name": "Fixture Guild",
    "region": "us",
    "ruleset": "pve",
    "game": "forever",
}
RETAIL_SCOPE = {
    **SCOPE,
    "scope_key": "fixture-retail",
    "game": "retail",
    "ruleset": "live",
    "realm_slug": "fixture-realm",
}
LEGACY_ID = UUID(int=1)
NEW_ID = UUID(int=2)
PLAYERS = [
    {
        "id": 2,
        "display_name": "Fixture Member",
        "rank_name": "Member",
        "rank_level": 1,
        "registered": True,
        "timezone": "America/Chicago",
    }
]


class UploadPool:
    def __init__(self):
        self.devices = [self.device(LEGACY_ID, None, paired=True)]
        self.events = []

    @staticmethod
    def device(identifier, owner, *, paired=False, scope=SCOPE):
        now = datetime.now(timezone.utc)
        return {
            **scope,
            "id": identifier,
            "created_at": now,
            "assigned_player_id": owner,
            "paired_at": now if paired else None,
            "revoked_at": None,
            "last_upload_at": now if paired else None,
            "pairing_expires_at": now + timedelta(hours=24),
            "pairing_expired": False,
        }

    async def fetch(self, sql):
        assert "guild_identity.guild_scopes" in sql
        return [
            {
                **SCOPE,
                "latest_received": 1,
                "latest_completed": datetime.now(timezone.utc),
            },
            {**RETAIL_SCOPE, "latest_received": None, "latest_completed": None},
        ]

    def event(self, device, kind):
        self.events.insert(
            0,
            {
                **(RETAIL_SCOPE if device["scope_key"] == "fixture-retail" else SCOPE),
                "event_type": kind,
                "player_id": device["assigned_player_id"],
                "player_name": "Fixture Member",
                "occurred_at": datetime.now(timezone.utc),
            },
        )


@pytest.fixture
def configured_uploads(e2e_database, monkeypatch):
    pool = UploadPool()
    e2e_database.upload_pool = pool

    async def installations(_pool):
        return pool.devices

    async def activity(_pool, *, player_id=None, scope_key=None):
        return [
            row
            for row in pool.events
            if (player_id is None or row["player_id"] == player_id)
            and (scope_key is None or row["scope_key"] == scope_key)
        ]

    async def issue(_pool, scope_keys, actor, owner):
        assert (actor, owner) == (1, 2)
        assert set(scope_keys) == {"fixture", "fixture-retail"}
        device = pool.device(
            NEW_ID, owner, scope={"scope_key": None, "scope_keys": scope_keys}
        )
        pool.devices.append(device)
        pool.event(device, "issued")
        return f"{NEW_ID.hex}.{'a' * 32}"

    async def assign(_pool, identifier, owner, actor):
        assert (identifier, owner, actor) == (LEGACY_ID, 2, 1)
        pool.devices[0]["assigned_player_id"] = owner
        pool.event(pool.devices[0], "assigned")

    async def revoke(_pool, identifier, *, actor_player_id):
        assert actor_player_id == 1
        device = next(d for d in pool.devices if d["id"] == identifier)
        device["revoked_at"] = datetime.now(timezone.utc)
        pool.event(device, "revoked")
        return True

    async def observations(_pool):
        return [
            {
                "scope_key": "fixture",
                "character_key": "Player-123-ABC",
                "display_name": "Fixture-Realm",
                "public_note": "Captured public note",
                "exported_at": datetime.now(timezone.utc),
            }
        ]

    async def rosters(_pool, scope_key=None):
        return [
            {**SCOPE, "members": 1, "verified": 0, "observed_at": None, "status": None},
        ]

    async def refresh_roster(_pool, *_credentials, scope_key):
        assert scope_key == "fixture"
        return [{"scope_key": scope_key, "status": "accepted", "members": 1}]

    async def roster_members(_pool, scope_key):
        assert scope_key == "fixture"
        return [
            {
                "character_name": "Fixture Totem",
                "roster_rank": 5,
                "ownership": "unresolved",
            }
        ]

    monkeypatch.setattr(scoped_rosters, "roster_diagnostics", rosters)
    monkeypatch.setattr(scoped_rosters, "refresh_scoped_rosters", refresh_roster)
    monkeypatch.setattr(scoped_rosters, "roster_members", roster_members)
    monkeypatch.setattr(forever_installations, "installations", installations)
    monkeypatch.setattr(forever_installations, "activity", activity)
    monkeypatch.setattr(forever_installations, "issue_shared_pairing", issue)
    monkeypatch.setattr(forever_installations, "assign_installation", assign)
    monkeypatch.setattr(forever_installations, "revoke_installation", revoke)
    monkeypatch.setattr(forever_notes, "guild_observations", observations)
    monkeypatch.setattr(
        get_settings(),
        "forever_upload_url",
        "https://uploads.example.test/api/guild-sync/forever-upload",
    )
    return e2e_database


def test_guild_leader_manages_any_players_keys_in_player_manager(
    page, configured_uploads, live_test_url
):
    page.clock.install()
    data_url = f"{live_test_url}/admin/players/guildsync"

    def sign_in():
        page.goto(f"{live_test_url}/login?next=/api/v1/auth/me")
        page.locator("#discord_username").fill("synthetic-member")
        page.locator("#password").fill("synthetic-password")
        page.get_by_role("button", name="Sign In").click()

    for rank in (
        GuildRank(id=1, name="Member", level=1),
        GuildRank(id=4, name="Officer", level=4),
    ):
        configured_uploads.player.guild_rank = rank
        sign_in()
        assert page.goto(data_url).status == 403
        assert page.request.get(f"{data_url}/rosters/fixture").status == 403
        assert page.request.post(f"{data_url}/rosters/fixture").status == 403
        assert (
            page.request.post(
                f"{live_test_url}/admin/players/2/guildsync/issue",
                form={"scope_keys": "fixture"},
            ).status
            == 403
        )
    configured_uploads.player.guild_rank = GuildRank(id=5, name="Guild Leader", level=5)
    sign_in()
    page.route(
        "**/admin/players-data",
        lambda route: route.fulfill(
            json={
                "ok": True,
                "data": {"discord_users": [], "players": PLAYERS, "characters": []},
            }
        ),
    )
    assert (
        page.goto(f"{live_test_url}/admin/data-quality/forever-uploads").status == 200
    )
    expect(page).to_have_url(f"{live_test_url}/admin/players#guildsync-activity")
    card = page.locator('.pm-player-card[data-member-id="2"]')
    toggle = card.get_by_role("button", name="Upload Key")
    expect(toggle).to_be_visible()
    style = "(el) => ['fontSize','fontFamily','paddingTop','paddingBottom','borderRadius'].map(k=>getComputedStyle(el)[k])"
    assert toggle.evaluate(style) == card.locator(".pm-reg-btn").evaluate(style)
    expect(page.get_by_text("Unassigned keys (1)")).to_be_visible()
    page.get_by_role("button", name="Refresh API roster").click()
    expect(page.locator("#pm-status")).to_have_text("Imported 1 roster members.")
    page.get_by_role("button", name="View roster").click()
    api_row = page.get_by_role("row", name=re.compile("Fixture Totem"))
    expect(api_row).to_contain_text("unresolved")
    assert page.locator(".pm-three-col + #guildsync-activity").count() == 1

    toggle.click()
    expect(card.get_by_text("No upload key assigned.")).to_be_visible()
    expect(card.get_by_label("Device name")).to_have_count(0)
    expect(card.get_by_label("Assign existing key")).to_be_visible()
    card.get_by_label("Assign existing key").select_option(str(LEGACY_ID))
    card.get_by_role("button", name="Assign Key").click()
    revoke = card.get_by_role("button", name="Revoke Key")
    generate = card.get_by_role("button", name="Generate Key")
    expect(revoke).to_be_visible()
    expect(generate).to_have_count(0)
    expect(card.get_by_label("Assign existing key")).to_have_count(0)
    page.on("dialog", lambda dialog: dialog.accept())
    revoke.click()

    expect(generate).to_be_visible()
    generate.click()
    expect(page.locator("#pm-status")).to_have_text(
        "Select at least one guild for this pairing."
    )
    card.get_by_role("checkbox", name=re.compile("Forever")).check()
    card.get_by_role("checkbox", name=re.compile("Retail.*fixture-realm")).check()
    generate.click()
    expect(card.get_by_label("Pairing code")).to_have_value(f"{NEW_ID.hex}.{'a' * 32}")
    expect(revoke).to_have_count(1)
    expect(card.get_by_text("Code expires")).to_be_visible()
    copy = card.get_by_role("button", name="Copy code")
    page.clock.fast_forward(20 * 60 * 1000)
    copy.click()
    expect(page.locator("#pm-status")).to_have_text(
        re.compile("Pairing code copied|Select and copy the pairing code")
    )
    revoke.click()
    expect(generate).to_be_visible()
    expect(card.get_by_label("Pairing code")).to_have_count(0)

    section = page.locator("#guildsync-activity")
    expect(section.get_by_text("Key generated")).to_have_count(1)
    expect(section.get_by_text("Key assigned")).to_be_visible()
    expect(section.get_by_text("Revoked", exact=True)).to_have_count(2)
    section.locator("#guildsync-player-filter").select_option("0")
    expect(section.get_by_text("No activity for these filters.")).to_be_visible()
    section.locator("#guildsync-player-filter").select_option("2")
    expect(section.get_by_text("Key assigned")).to_be_visible()
    section.get_by_text("1 captured notes").click()
    expect(
        section.get_by_role("cell", name="Fixture-Realm", exact=True)
    ).to_be_visible()
    expect(section.get_by_text("Captured public note")).to_be_visible()

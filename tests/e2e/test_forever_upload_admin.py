"""Browser coverage for the Guild Leader's pairing and revocation controls."""

from playwright.sync_api import expect
import pytest

from guild_portal.config import get_settings
from sv_common.db.models import GuildRank


class UploadPool:
    def __init__(self):
        self.installation = None

    async def fetch(self, sql):
        if "FROM guild_identity.guild_note_observations" in sql:
            from datetime import datetime, timezone

            return [
                {
                    "scope_key": "fixture",
                    "character_key": "Player-123-ABC",
                    "display_name": "Fixture-Realm",
                    "public_note": "Captured public note",
                    "exported_at": datetime.now(timezone.utc),
                }
            ]
        if "JOIN guild_identity.guild_scopes" in sql:
            return [self.installation] if self.installation else []
        return [
            {
                "scope_key": "fixture",
                "guild_name": "Fixture Guild",
                "region": "us",
                "ruleset": "pve",
            }
        ]

    async def fetchval(self, sql, installation_id, label, player_id, digest, scope_key):
        assert scope_key == "fixture" and player_id == 1 and len(digest) == 64
        self.installation = {
            "id": installation_id,
            "scope_key": scope_key,
            "label": label,
            "paired_at": None,
            "revoked_at": None,
            "last_upload_at": None,
            "pairing_expired": False,
        }
        return installation_id

    async def execute(self, sql, installation_id):
        assert installation_id == self.installation["id"]
        self.installation["revoked_at"] = True


@pytest.fixture
def configured_uploads(e2e_database, monkeypatch):
    e2e_database.upload_pool = UploadPool()
    monkeypatch.setattr(
        get_settings(),
        "forever_upload_url",
        "https://uploads.example.test/api/guild-sync/forever-upload",
    )
    return e2e_database


def test_only_guild_leader_can_issue_and_revoke_devices(
    page, configured_uploads, live_test_url
):
    url = f"{live_test_url}/admin/data-quality/forever-uploads"

    def sign_in():
        page.goto(f"{live_test_url}/login?next=/api/v1/auth/me")
        page.locator("#discord_username").fill("synthetic-member")
        page.locator("#password").fill("synthetic-password")
        page.get_by_role("button", name="Sign In").click()

    sign_in()
    assert page.goto(url).status == 403
    configured_uploads.player.guild_rank = GuildRank(id=4, name="Officer", level=4)
    sign_in()
    assert page.goto(url).status == 403
    configured_uploads.player.guild_rank = GuildRank(id=5, name="Guild Leader", level=5)
    sign_in()
    assert page.goto(url).status == 200
    page.get_by_text("1 captured notes").click()
    expect(page.get_by_text("Fixture-Realm")).to_be_visible()
    expect(page.get_by_text("Captured public note")).to_be_visible()
    page.get_by_label("Installation name").fill("Fixture Officer PC")
    page.get_by_role("button", name="Issue pairing code").click()
    code = page.get_by_role("textbox", name="Pairing code").input_value()
    assert len(code.split(".")) == 2
    expect(page.get_by_text("Awaiting pairing")).to_be_visible()
    page.get_by_role("button", name="Revoke Fixture Officer PC").click()
    expect(page.get_by_text("Revoked", exact=True)).to_be_visible()
    expect(page.get_by_role("textbox", name="Pairing code")).to_have_count(0)

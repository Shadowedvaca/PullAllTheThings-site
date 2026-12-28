"""Pairing keeps secrets out of installer settings and retries the same device."""

import httpx
import ssl
import pytest

from companion_app import forever_pairing, watch_forever_notes


class Vault:
    def __init__(self):
        self.entries = {}

    def get_password(self, service, target):
        return self.entries.get((service, target))

    def set_password(self, service, target, value):
        self.entries[service, target] = value


@pytest.mark.parametrize(
    ("environment", "expected_auth"),
    [("Development", None), ("Test", ("fixture-user", "fixture-password"))],
)
def test_pairing_reuses_the_key_after_a_lost_response_and_keeps_it_in_the_vault(
    monkeypatch,
    environment,
    expected_auth,
):
    code = f"{'a' * 32}.{'b' * 32}"
    requests = []
    vault = Vault()

    def post(url, **request):
        context = request.pop("verify")
        assert isinstance(context, ssl.SSLContext)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        requests.append((url, request))
        if len(requests) == 1:
            raise httpx.ReadTimeout("synthetic failure")
        return httpx.Response(
            200,
            json={
                "ok": True,
                "data": {
                    "scope_key": "fixture",
                    "region": "us",
                    "ruleset": "pve",
                    "guild_name": "Fixture Guild",
                },
            },
        )

    arguments = dict(
        guild="Fixture Guild",
        region="us",
        auth=("fixture-user", "fixture-password"),
        vault=vault,
        post=post,
    )
    with pytest.raises(ValueError, match="Retry setup"):
        forever_pairing.pair(environment, code, **arguments)
    settings = forever_pairing.pair(environment, code, **arguments)
    assert requests[0] == requests[1]
    url, request = requests[1]
    assert url == settings["url"] and url.endswith("/api/guild-sync/forever-upload")
    assert request["headers"]["X-Pairing-Code"] == code
    assert request["follow_redirects"] is False
    assert request["auth"] == expected_auth
    target = forever_pairing.device_target(url, settings["installation_id"])
    if expected_auth is None:
        assert set(forever_pairing.read_secret(target, vault=vault)) == {"key"}
    assert "key" not in settings and "auth" not in settings
    monkeypatch.setattr(forever_pairing, "_vault", lambda: vault)
    connection = watch_forever_notes.load_device(settings)
    assert connection.paired and connection.api_key == request["headers"]["X-API-Key"]
    assert connection.auth == expected_auth
    with pytest.raises(ValueError, match="website upload address"):
        watch_forever_notes.load_device(
            {**settings, "url": "https://other.example/upload"}
        )


def test_retail_pairing_and_saved_variables_use_the_same_guild_scope(
    tmp_path, monkeypatch
):
    code = f"{'c' * 32}.{'d' * 32}"
    vault = Vault()

    def pair_request(url, **request):
        assert request["json"] == {"action": "pair", "game": "retail"}
        assert request["auth"] is None
        return httpx.Response(
            200,
            json={
                "ok": True,
                "data": {
                    "scope_key": "fixture-retail",
                    "guild_name": "Fixture Guild",
                    "game": "retail",
                    "region": "us",
                    "ruleset": "live",
                    "realm_slug": "senjin",
                },
            },
        )

    device = forever_pairing.pair(
        "Development",
        code,
        guild="Fixture Guild",
        region="us",
        game="retail",
        vault=vault,
        post=pair_request,
    )
    monkeypatch.setattr(forever_pairing, "_vault", lambda: vault)
    connection = watch_forever_notes.load_device(device)
    assert connection.scope == {
        "scope_key": "fixture-retail",
        "region": "us",
        "ruleset": "live",
        "game": "retail",
        "realm_slug": "senjin",
    }
    source = tmp_path / "GuildSyncRetail.lua"
    source.write_text(
        """
GuildSyncRetailDB = {lastExport = {
    version=2, game="retail", guildName="Fixture Guild", guildRealm="Sen'jin",
    region="us", exportTime=1796845713, rosterSource="roster_update",
    notes={{characterKey="Player-123-ABC", publicNote="a public note", displayName="Example-Senjin"}}
}}
""",
        encoding="utf-8",
    )
    requests = []

    def upload(url, key, payload, *, auth, paired):
        assert (
            url == device["url"]
            and key == connection.api_key
            and auth is None
            and paired
        )
        requests.append(payload)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "status": "completed",
                "scope_key": "fixture-retail",
                "data": {
                    "id": 1,
                    "received": 1,
                    "updated": 1,
                    "unchanged": 0,
                    "unmatched": 0,
                    "stale": 0,
                    "conflicting": 0,
                    "roster_source": payload["roster_source"],
                    "exported_at": payload["exported_at"],
                    "completed_at": payload["exported_at"],
                },
            },
        )

    monkeypatch.setattr(watch_forever_notes, "submit_notes", upload)
    receipt = tmp_path / "retail-last-upload.json"
    result = watch_forever_notes.process_saved_notes(
        source, receipt, connection, watch_forever_notes.file_stamp(source)
    )
    assert result["id"] == 1 and receipt.is_file()
    assert requests[0]["guild_realm_slug"] == "senjin"
    assert requests[0]["notes"] == [
        {
            "character_key": "Player-123-ABC",
            "public_note": "a public note",
            "display_name": "Example-Senjin",
        }
    ]
    source.write_text(
        source.read_text().replace("Sen'jin", "Wrong Realm"), encoding="utf-8"
    )
    with pytest.raises(ValueError, match="different guild realm"):
        watch_forever_notes.process_saved_notes(
            source, receipt, connection, watch_forever_notes.file_stamp(source)
        )
    assert len(requests) == 1


def test_shared_pairing_keeps_one_credential_and_refreshes_assigned_guilds():
    code = f"{'c' * 32}.{'d' * 32}"
    vault = Vault()
    requests = []
    guilds = [
        dict(
            scope_key="forever",
            guild_name="Two Games",
            game="forever",
            region="us",
            ruleset="pve",
            realm_slug=None,
        ),
        dict(
            scope_key="retail",
            guild_name="Two Games",
            game="retail",
            region="us",
            ruleset="live",
            realm_slug="senjin",
        ),
    ]

    def post(url, **request):
        assert request["follow_redirects"] is False and "auth" not in request
        assert request["verify"].check_hostname
        requests.append(request)
        if len(requests) == 1:
            raise httpx.ReadTimeout("lost response")
        return httpx.Response(200, json={"ok": True, "data": {"guilds": guilds}})

    with pytest.raises(ValueError, match="Retry Setup"):
        forever_pairing.pair_guilds("Development", code, vault=vault, post=post)
    device = forever_pairing.pair_guilds("Development", code, vault=vault, post=post)
    assert requests[0]["headers"] == requests[1]["headers"]
    assert requests[1]["json"] == {"action": "pair-guilds"}
    assert device["guilds"] == guilds and set(device) == {
        "url",
        "installation_id",
        "guilds",
    }
    assert forever_pairing.refresh_guilds(device, vault=vault, post=post) == device
    assert requests[2]["json"] == {"action": "configuration"}
    assert requests[2]["headers"] == {"X-API-Key": requests[0]["headers"]["X-API-Key"]}
    assert len(vault.entries) == 1

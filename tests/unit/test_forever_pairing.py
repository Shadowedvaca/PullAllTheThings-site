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

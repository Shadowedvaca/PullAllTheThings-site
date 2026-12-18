"""The installed watcher retries a saved note until the database acknowledges it."""

import json
import ssl

import httpx
import pytest

from companion_app import watch_forever_notes as watcher


def test_unacknowledged_export_is_retried_and_receipt_is_written(tmp_path, monkeypatch):
    source = tmp_path / "GuildSyncForever.lua"
    source.write_text(
        'GuildSyncForeverDB = {lastExport = {version=2,game="forever",'
        'guildName="Fixture Guild",exportTime=1796845713,rosterSource="roster_update",'
        'notes={{characterKey="Player-123-ABC",publicNote="fixture note"}}}}',
        encoding="utf-8",
    )
    output = tmp_path / "last-upload.json"
    connection = watcher.NotesConnection(
        "http://127.0.0.1/api",
        {"scope_key": "fixture-pve", "region": "us", "ruleset": "pve"},
        "synthetic-token",
    )
    calls = []

    def post(url, **request):
        assert url == connection.api_url + "/guild-sync/addon-upload/v2"
        assert request["headers"]["X-API-Key"] == "synthetic-token"
        assert not request["follow_redirects"]
        context = request["verify"]
        assert isinstance(context, ssl.SSLContext)
        assert context.check_hostname and context.verify_mode == ssl.CERT_REQUIRED
        assert not output.exists()
        payload = request["json"]
        calls.append(payload)
        if len(calls) == 1:
            return httpx.Response(503)
        return httpx.Response(
            200,
            json={
                "ok": True,
                "status": "completed",
                "scope_key": payload["scope_key"],
                "data": {
                    "id": 4,
                    "received": 1,
                    "updated": 1,
                    "unchanged": 0,
                    "unmatched": 0,
                    "stale": 0,
                    "conflicting": 0,
                    "completed_at": payload["exported_at"],
                    "exported_at": payload["exported_at"],
                    "roster_source": "roster_update",
                },
            },
        )

    pauses = []

    def pause(delay):
        pauses.append(delay)
        if output.exists():
            raise KeyboardInterrupt
        assert len(pauses) < 4, "The watcher failed to retry the saved export."

    monkeypatch.setattr("companion_app.forever_notes_client.httpx.post", post)
    monkeypatch.setattr(watcher.time, "sleep", pause)
    with pytest.raises(KeyboardInterrupt):
        watcher.watch(source, output, connection)
    assert calls[0] == calls[1]
    assert json.loads(output.read_text(encoding="utf-8"))["id"] == 4
    assert source.is_file()


def test_upload_profile_rejects_nonlocal_plain_http(tmp_path):
    profile = tmp_path / "profile.env"
    profile.write_text(
        chr(10).join(
            (
                "GUILD_SYNC_API_URL=http://fixture.invalid/api",
                "GUILD_SYNC_FOREVER_GUILD=fixture-pve",
                "GUILD_SYNC_FOREVER_REGION=us",
                "GUILD_SYNC_FOREVER_RULESET=pve",
                "GUILD_SYNC_API_KEY=fixture-key",
            )
        ),
        encoding="utf-8",
    )
    with pytest.raises(ValueError, match="HTTPS"):
        watcher.load_connection(profile, region="us")

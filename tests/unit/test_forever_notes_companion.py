"""Exercise the Windows companion's versioned note payload without network calls."""

from pathlib import Path

import httpx
import pytest

from companion_app import guild_sync_watcher as watcher


EXPORT = """
GuildSyncForeverDB = {
    ["lastExport"] = {
        ["version"] = 2,
        ["game"] = "forever",
        ["guildName"] = "Fixture Guild",
        ["exportTime"] = 1796845713,
        ["rosterSource"] = "client_cache",
        ["notes"] = {
            [1] = {
                ["characterKey"] = "Player-123-ABC",
                ["publicNote"] = "",
            },
        },
    },
}
"""


@pytest.fixture
def saved_variables(monkeypatch, tmp_path):
    monkeypatch.setattr(watcher, "PROFILE", "forever")
    monkeypatch.setattr(watcher, "TARGET_FILE", "GuildSyncForever.lua")
    monkeypatch.setattr(
        watcher,
        "FOREVER_SCOPE",
        {
            "scope_key": "fixture-pve",
            "region": "us",
            "ruleset": "pve",
        },
    )
    monkeypatch.setattr(watcher, "API_URL", "http://127.0.0.1:8000/api")
    monkeypatch.setattr(watcher.time, "sleep", lambda _: None)
    path = tmp_path / "GuildSyncForever.lua"
    path.write_text(EXPORT, encoding="utf-8")
    return path


def test_companion_archives_exact_snapshot_only_after_matching_completion(
    saved_variables, monkeypatch
):
    calls = []
    replies = [
        {"ok": True, "status": "processing", "scope_key": "fixture-pve", "data": None},
        {"ok": True, "status": "completed", "scope_key": "fixture-pvp", "data": {}},
        {
            "ok": True,
            "status": "completed",
            "scope_key": "fixture-pve",
            "data": {
                "completed_at": "2026-12-09T20:00:00Z",
                "exported_at": "2026-12-09T19:48:33Z",
                "roster_source": "client_cache",
                "received": 1,
                "updated": 1,
                "unchanged": 0,
                "unmatched": 0,
                "stale": 0,
                "conflicting": 0,
                "replay": False,
            },
        },
    ]

    def post(url, *, json, headers, timeout):
        calls.append((url, json))
        return httpx.Response(200, json=replies.pop(0))

    monkeypatch.setattr(watcher.httpx, "post", post)
    client = watcher.SyncWatcher()
    archive = saved_variables.parent / "archive"

    for _ in range(2):
        client.last_upload_time = 0
        client._process_file(str(saved_variables))
        assert not archive.exists()

    client.last_upload_time = 0
    client._process_file(str(saved_variables))
    assert saved_variables.read_text(encoding="utf-8") == EXPORT
    (archived,) = archive.glob("GuildSyncForever_*.lua")
    assert archived.read_bytes() == saved_variables.read_bytes()
    assert calls[-1] == (
        "http://127.0.0.1:8000/api/guild-sync/addon-upload/v2",
        {
            "scope_key": "fixture-pve",
            "region": "us",
            "ruleset": "pve",
            "game": "forever",
            "guild_name": "Fixture Guild",
            "exported_at": "2026-12-09T19:48:33+00:00",
            "roster_source": "client_cache",
            "notes": [{"character_key": "Player-123-ABC", "public_note": ""}],
        },
    )
    client.last_upload_time = 0
    client._process_file(str(saved_variables))
    assert len(calls) == 3


@pytest.mark.parametrize(
    "replace",
    [
        ('["version"] = 2', '["version"] = 1'),
        ('["game"] = "forever"', '["game"] = "retail"'),
        ('["publicNote"] = ""', '["withheld"] = true'),
        ('["exportTime"] = 1796845713', '["exportTime"] = 0'),
    ],
)
def test_companion_rejects_unknown_format_and_withheld_notes(
    saved_variables: Path, monkeypatch, replace
):
    saved_variables.write_text(EXPORT.replace(*replace), encoding="utf-8")
    monkeypatch.setattr(
        watcher.httpx, "post", lambda *_, **__: pytest.fail("Unexpected request")
    )
    watcher.SyncWatcher()._process_file(str(saved_variables))
    assert not (saved_variables.parent / "archive").exists()

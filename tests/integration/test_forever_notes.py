"""Verify the scoped Forever upload against PostgreSQL and the website API."""

import asyncio
import json
from datetime import datetime, timedelta, timezone
from hashlib import sha256

from fastapi import FastAPI
from httpx import ASGITransport, AsyncClient
import pytest
import pytest_asyncio

from companion_app import watch_forever_notes
from sv_common.guild_sync.api.routes import guild_sync_router

PATH = "/api/guild-sync/addon-upload/v2"
PVE_KEY = "isolated-pve-notes-credential"
PVP_KEY = "isolated-pvp-notes-credential"
CHARACTER = "Player-123-ABC"


def request_body(*notes, **changes):
    body = {
        "scope_key": "fixture-pve",
        "game": "forever",
        "region": "us",
        "ruleset": "pve",
        "guild_name": "Fixture Guild",
        "exported_at": (datetime.now(timezone.utc) - timedelta(seconds=30)).isoformat(),
        "roster_source": "client_cache",
        "notes": [{"character_key": key, "public_note": note} for key, note in notes],
    }
    return {**body, **changes}


async def add_guild(conn, key, game, ruleset, token, *, realm_slug=None):
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.guild_scopes
            (scope_key, game, region, ruleset, guild_name, notes_key_digest, realm_slug)
        VALUES ($1, $2, 'us', $3, 'Fixture Guild', $4, $5) RETURNING id
        """,
        key,
        game,
        ruleset,
        sha256(token.encode()).hexdigest(),
        realm_slug,
    )


async def add_character(conn, game, ruleset, character_key=CHARACTER):
    return await conn.fetchval(
        """
        INSERT INTO guild_identity.scoped_characters
            (game, region, ruleset, source_key, character_name, realm_name)
        VALUES ($1, 'us', $2, $3, 'Same Name', 'Fixture Realm') RETURNING id
        """,
        game,
        ruleset,
        character_key,
    )


async def add_member(conn, guild, character, note, *, verified=True, removed=False):
    await conn.execute(
        """
        INSERT INTO guild_identity.guild_memberships
            (guild_id, character_id, verified_at, removed_at, public_note)
        VALUES ($1, $2, CASE WHEN $4 THEN now() END, CASE WHEN $5 THEN now() END, $3)
        """,
        guild,
        character,
        note,
        verified,
        removed,
    )


@pytest_asyncio.fixture
async def site(guild_db):
    async with guild_db.acquire() as conn:
        await conn.execute(
            "TRUNCATE guild_identity.guild_scopes, guild_identity.scoped_characters CASCADE"
        )
        pve = await add_guild(conn, "fixture-pve", "forever", "pve", PVE_KEY)
        pvp = await add_guild(conn, "fixture-pvp", "forever", "pvp", PVP_KEY)
        retail = await add_guild(
            conn, "fixture-retail", "retail", "live", "retail-fixture-key"
        )
        pve_character = await add_character(conn, "forever", "pve")
        pvp_character = await add_character(conn, "forever", "pvp")
        retail_character = await add_character(
            conn, "retail", "live", "Player-123-RETAIL"
        )
        await add_member(conn, pve, pve_character, "old Forever note")
        await add_member(conn, pvp, pvp_character, "PvP note")
        await add_member(conn, retail, retail_character, "scoped Retail note")
        # Even a bad binding supplied by an external setup tool cannot let the
        # adapter write a Retail character's note in a Forever scope.
        await add_member(conn, pve, retail_character, "wrong-scope binding")
        for key, verified, removed in (
            ("Player-123-UNCERTAIN", False, False),
            ("Player-123-REMOVED", True, True),
        ):
            character = await add_character(conn, "forever", "pve", key)
            await add_member(
                conn,
                pve,
                character,
                "keep existing note",
                verified=verified,
                removed=removed,
            )
        await conn.execute(
            """
            INSERT INTO guild_identity.wow_characters
                (character_name, realm_slug, guild_note, officer_note)
            VALUES ('Same Name', 'fixture-realm', 'legacy Retail note', 'legacy officer note')
            """
        )

    app = FastAPI()
    app.include_router(guild_sync_router)
    app.state.guild_sync_pool = guild_db
    try:
        async with AsyncClient(
            transport=ASGITransport(app=app), base_url="http://test"
        ) as client:
            yield client
    finally:
        async with guild_db.acquire() as conn:
            await conn.execute(
                "TRUNCATE guild_identity.guild_scopes, guild_identity.scoped_characters CASCADE"
            )


async def test_captures_all_forever_notes_and_projects_verified_scoped_row(
    site, guild_db
):
    headers = {"X-API-Key": PVE_KEY}
    response = await site.post(
        PATH,
        headers=headers,
        json=request_body(
            (CHARACTER, 'Fresh public note — "quoted"'),
            ("Player-123-RETAIL", "Wrong game"),
            ("Player-123-UNCERTAIN", "Unverified"),
            ("Player-123-REMOVED", "Removed"),
            ("Player-123-MISSING", "Unknown"),
        ),
    )
    assert response.status_code == 200, response.text
    result = response.json()
    assert result["status"] == "completed"
    assert result["data"]["received"] == 5
    assert result["data"]["updated"] == 5
    assert result["data"]["unmatched"] == 0
    assert result["data"]["unlinked"] == 4
    assert result["data"]["roster_source"] == "client_cache"
    assert result["data"]["replay"] is False
    status = await site.get(PATH + "/fixture-pve/status", headers=headers)
    assert status.json()["data"]["completed_at"] == result["data"]["completed_at"]

    async with guild_db.acquire() as conn:
        rows = await conn.fetch(
            """
            SELECT g.scope_key, c.source_key, m.public_note
            FROM guild_identity.guild_memberships m
            JOIN guild_identity.guild_scopes g ON g.id = m.guild_id
            JOIN guild_identity.scoped_characters c ON c.id = m.character_id
            """
        )
        legacy = await conn.fetchrow(
            "SELECT guild_note, officer_note FROM guild_identity.wow_characters"
        )
        captured = await conn.fetch(
            """SELECT g.scope_key, o.character_key, o.public_note
               FROM guild_identity.guild_note_observations o
               JOIN guild_identity.guild_scopes g ON g.id=o.guild_id"""
        )
    assert {
        (r["scope_key"], r["character_key"]): r["public_note"] for r in captured
    } == {
        ("fixture-pve", CHARACTER): 'Fresh public note — "quoted"',
        ("fixture-pve", "Player-123-RETAIL"): "Wrong game",
        ("fixture-pve", "Player-123-UNCERTAIN"): "Unverified",
        ("fixture-pve", "Player-123-REMOVED"): "Removed",
        ("fixture-pve", "Player-123-MISSING"): "Unknown",
    }
    assert {
        (row["scope_key"], row["source_key"]): row["public_note"] for row in rows
    } == {
        ("fixture-pve", CHARACTER): 'Fresh public note — "quoted"',
        ("fixture-pvp", CHARACTER): "PvP note",
        ("fixture-retail", "Player-123-RETAIL"): "scoped Retail note",
        ("fixture-pve", "Player-123-RETAIL"): "wrong-scope binding",
        ("fixture-pve", "Player-123-UNCERTAIN"): "keep existing note",
        ("fixture-pve", "Player-123-REMOVED"): "keep existing note",
    }
    assert dict(legacy) == {
        "guild_note": "legacy Retail note",
        "officer_note": "legacy officer note",
    }


async def test_installed_watcher_gets_receipt_after_database_commit(
    site, guild_db, tmp_path, monkeypatch
):
    profile = tmp_path / "website.env"
    profile.write_text(
        chr(10).join(
            (
                "GUILD_SYNC_API_URL=http://127.0.0.1/api",
                f"GUILD_SYNC_API_KEY={PVE_KEY}",
                "GUILD_SYNC_FOREVER_GUILD=fixture-pve",
                "GUILD_SYNC_FOREVER_REGION=us",
                "GUILD_SYNC_FOREVER_RULESET=pve",
            )
        ),
        encoding="utf-8",
    )
    time = int(datetime.now(timezone.utc).timestamp()) - 15
    saved = tmp_path / "GuildSyncForever.lua"
    receipt = tmp_path / "last-upload.json"
    saved.write_text(
        f'GuildSyncForeverDB = {{lastExport = {{version=2,game="forever",'
        f'guildName="Fixture Guild",exportTime={time},rosterSource="roster_update",'
        f'notes={{{{characterKey="{CHARACTER}",publicNote="Installed desktop note"}}}}}}}}',
        encoding="utf-8",
    )
    loop = asyncio.get_running_loop()

    def deliver(url, payload, *, headers=None):
        return asyncio.run_coroutine_threadsafe(
            site.post(PATH, json=payload, headers=headers), loop
        ).result(timeout=10)

    def post(url, **kwargs):
        assert url == "http://127.0.0.1" + PATH
        return deliver(url, kwargs["json"], headers=kwargs["headers"])

    monkeypatch.setattr("companion_app.forever_notes_client.httpx.post", post)
    connection = watch_forever_notes.load_connection(profile, region="us")
    completed = await asyncio.to_thread(
        watch_forever_notes.process_saved_notes,
        saved,
        receipt,
        connection,
        watch_forever_notes.file_stamp(saved),
    )
    assert json.loads(receipt.read_text(encoding="utf-8")) == completed
    assert completed["updated"] == 1 and completed["unmatched"] == 0
    assert saved.is_file()
    async with guild_db.acquire() as conn:
        record = await conn.fetchrow(
            """
            SELECT m.public_note, m.note_imported_at, r.completed_at
              FROM guild_identity.guild_note_imports r
              JOIN guild_identity.guild_memberships m ON m.guild_id = r.guild_id
              JOIN guild_identity.scoped_characters c ON c.id = m.character_id
             WHERE r.id = $1 AND c.source_key = $2
            """,
            completed["id"],
            CHARACTER,
        )
    assert record["public_note"] == "Installed desktop note"
    assert record["note_imported_at"] == record["completed_at"]


async def test_completed_response_is_replay_safe_and_old_notes_do_not_win(
    site, guild_db
):
    headers = {"X-API-Key": PVE_KEY}
    export = request_body((CHARACTER, ""))
    pair = await asyncio.gather(
        site.post(PATH, headers=headers, json=export),
        site.post(PATH, headers=headers, json=export),
    )
    results = [response.json()["data"] for response in pair]
    assert results[0]["id"] == results[1]["id"]
    assert {item["replay"] for item in results} == {False, True}
    original_time = datetime.fromisoformat(export["exported_at"])

    old = await site.post(
        PATH,
        headers=headers,
        json=request_body(
            (CHARACTER, "stale"),
            exported_at=(original_time - timedelta(seconds=1)).isoformat(),
        ),
    )
    assert old.json()["data"]["stale"] == 1
    conflict = await site.post(
        PATH,
        headers=headers,
        json=request_body(
            (CHARACTER, "same time, different text"),
            exported_at=export["exported_at"],
        ),
    )
    assert conflict.json()["data"]["conflicting"] == 1
    unchanged = await site.post(
        PATH,
        headers=headers,
        json={
            **export,
            "roster_source": "roster_update",
        },
    )
    assert unchanged.json()["data"]["unchanged"] == 1

    async with guild_db.acquire() as conn:
        assert (
            await conn.fetchval(
                """
            SELECT m.public_note FROM guild_identity.guild_memberships m
            JOIN guild_identity.guild_scopes g ON g.id=m.guild_id
            JOIN guild_identity.scoped_characters c ON c.id=m.character_id
            WHERE g.scope_key='fixture-pve' AND c.source_key=$1
            """,
                CHARACTER,
            )
            == ""
        )


@pytest.mark.parametrize(
    ("headers", "changes", "expected"),
    [
        ({}, {}, 401),
        ({"X-API-Key": PVP_KEY}, {}, 401),
        ({"X-API-Key": PVE_KEY}, {"scope_key": "unknown"}, 401),
        ({"X-API-Key": PVE_KEY}, {"ruleset": "pvp"}, 409),
        ({"X-API-Key": PVE_KEY}, {"region": "eu"}, 409),
        ({"X-API-Key": PVE_KEY}, {"guild_name": "Other guild"}, 409),
        ({"X-API-Key": PVE_KEY}, {"game": "retail"}, 422),
        (
            {"X-API-Key": PVE_KEY},
            {"notes": [{"character_key": CHARACTER, "public_note": "no\0"}]},
            422,
        ),
        ({"X-API-Key": PVE_KEY}, {"exported_at": "2999-01-01T00:00:00Z"}, 422),
        (
            {"X-API-Key": PVE_KEY},
            {
                "notes": [
                    {"character_key": CHARACTER, "public_note": "first"},
                    {"character_key": CHARACTER, "public_note": "second"},
                ]
            },
            422,
        ),
    ],
)
async def test_invalid_uploads_do_not_create_receipts(site, headers, changes, expected):
    response = await site.post(
        PATH, headers=headers, json=request_body((CHARACTER, "example"), **changes)
    )
    assert response.status_code == expected, response.text
    status = await site.get(
        PATH + "/fixture-pve/status", headers={"X-API-Key": PVE_KEY}
    )
    assert status.json()["data"] is None
    denied = await site.get(
        PATH + "/fixture-pve/status", headers={"X-API-Key": PVP_KEY}
    )
    assert denied.status_code == 401


@pytest_asyncio.fixture
async def public_site(site, guild_db, monkeypatch):
    from guild_portal.api import forever_upload
    from guild_portal.config import get_settings

    monkeypatch.setattr(
        get_settings(),
        "forever_upload_url",
        f"https://uploads.example.test{forever_upload.PATH}",
    )
    app = FastAPI()
    app.include_router(forever_upload.router)
    app.state.guild_sync_pool = guild_db
    async with AsyncClient(
        transport=ASGITransport(app=app), base_url="https://uploads.example.test"
    ) as client:
        yield client, forever_upload.PATH


async def test_paired_installations_are_independent_scoped_and_revocable(
    public_site, guild_db
):
    from uuid import UUID

    from sv_common.guild_sync.forever_installations import (
        issue_pairing,
        revoke_installation,
    )

    client, path = public_site
    pve = request_body((CHARACTER, "Completed public note"))
    pvp = request_body(
        (CHARACTER, "Must not change"), scope_key="fixture-pvp", ruleset="pvp"
    )
    code = await issue_pairing(guild_db, "fixture-pve", 1)
    another_code = await issue_pairing(guild_db, "fixture-pve", 1)
    ident = code.split(".")[0]
    device = f"{ident}.{'a' * 43}"
    other = f"{another_code.split('.')[0]}.{'b' * 43}"
    headers = {"X-API-Key": device}
    pair_headers = {**headers, "X-Pairing-Code": code}
    pairing = {"action": "pair"}
    assert (await client.post(path, json=pve)).status_code == 401
    assert (
        await client.post(path, json=pve, headers={"X-API-Key": PVE_KEY})
    ).status_code == 401
    assert (await client.post(path, json=pve, headers=headers)).status_code == 401
    assert (await client.get(path)).status_code == 405
    assert (
        await client.post(
            path, json=pairing, headers={**pair_headers, "Host": "portal.example.test"}
        )
    ).status_code == 404
    assert (
        await client.post(
            path, content=b"{}", headers={**pair_headers, "Content-Type": "text/plain"}
        )
    ).status_code == 415
    response = await client.post(path, json=pairing, headers=pair_headers)
    assert response.json() == {
        "ok": True,
        "data": {
            "scope_key": "fixture-pve",
            "region": "us",
            "ruleset": "pve",
            "guild_name": "Fixture Guild",
        },
    }
    assert (
        await client.post(path, json=pairing, headers=pair_headers)
    ).status_code == 200
    assert (
        await client.post(
            path,
            json=pairing,
            headers={**pair_headers, "X-API-Key": f"{ident}.{'c' * 43}"},
        )
    ).status_code == 401
    assert (
        await client.post(
            path,
            json=pairing,
            headers={**pair_headers, "X-Pairing-Code": f"{ident}.{'z' * 43}"},
        )
    ).status_code == 401
    assert (
        await client.post(
            path,
            json=pairing,
            headers={"X-API-Key": other, "X-Pairing-Code": another_code},
        )
    ).status_code == 200
    assert (await client.post(path, json=pvp, headers=headers)).status_code == 401
    first = (await client.post(path, json=pve, headers=headers)).json()["data"]
    assert first["updated"] == 1 and first["unmatched"] == 0
    replay = (await client.post(path, json=pve, headers={"X-API-Key": other})).json()[
        "data"
    ]
    assert replay["id"] == first["id"] and replay["replay"]
    audit = await guild_db.fetchrow(
        """SELECT i.installation_id, m.public_note
           FROM guild_identity.guild_note_imports i JOIN guild_identity.guild_memberships m
           ON m.guild_id = i.guild_id WHERE i.id = $1 AND m.public_note = $2""",
        first["id"],
        "Completed public note",
    )
    assert audit["installation_id"] == UUID(hex=ident)
    await revoke_installation(guild_db, UUID(hex=ident))
    assert (await client.post(path, json=pve, headers=headers)).status_code == 401
    assert (
        await client.post(path, json=pairing, headers=pair_headers)
    ).status_code == 401
    assert (
        await client.post(path, json=pve, headers={"X-API-Key": other})
    ).status_code == 200


async def test_first_pairing_deadline_and_same_installation_retry(
    public_site, guild_db
):
    from uuid import UUID

    from sv_common.guild_sync.forever_installations import issue_pairing

    before = await guild_db.fetchval("SELECT clock_timestamp()")
    code = await issue_pairing(guild_db, "fixture-pve", 1)
    after = await guild_db.fetchval("SELECT clock_timestamp()")
    installation_id = UUID(hex=code.split(".")[0])
    first_deadline = await guild_db.fetchval(
        "SELECT pairing_expires_at FROM guild_identity.forever_upload_installations WHERE id=$1",
        installation_id,
    )
    assert before + timedelta(hours=24) <= first_deadline <= after + timedelta(hours=24)

    original_deadline = await guild_db.fetchval(
        """
        UPDATE guild_identity.forever_upload_installations
        SET created_at=created_at - interval '23 hours',
            pairing_expires_at=pairing_expires_at - interval '23 hours'
        WHERE id=$1 RETURNING pairing_expires_at
        """,
        installation_id,
    )
    client, path = public_site
    headers = {"X-API-Key": f"{installation_id.hex}.{'a' * 43}", "X-Pairing-Code": code}
    first = await client.post(path, json={"action": "pair"}, headers=headers)
    assert first.status_code == 200
    dates = await guild_db.fetchrow(
        "SELECT paired_at,pairing_expires_at FROM guild_identity.forever_upload_installations WHERE id=$1",
        installation_id,
    )
    assert dates["pairing_expires_at"] == dates["paired_at"] + timedelta(minutes=15)
    assert dates["pairing_expires_at"] < original_deadline
    assert (
        await client.post(path, json={"action": "pair"}, headers=headers)
    ).status_code == 200

    await guild_db.execute(
        "UPDATE guild_identity.forever_upload_installations SET pairing_expires_at=now() WHERE id=$1",
        installation_id,
    )
    assert (
        await client.post(path, json={"action": "pair"}, headers=headers)
    ).status_code == 401
    upload = await client.post(
        path,
        json=request_body((CHARACTER, "Upload after the pairing window")),
        headers={"X-API-Key": headers["X-API-Key"]},
    )
    assert upload.status_code == 200
    assert upload.json()["data"]["updated"] == 1


async def test_expired_pairing_and_installation_budget(public_site, guild_db):
    from uuid import UUID

    from sv_common.guild_sync.forever_installations import issue_pairing

    client, path = public_site
    code = await issue_pairing(guild_db, "fixture-pve", 1)
    ident = code.split(".")[0]
    key = f"{ident}.{'j' * 43}"
    headers = {"X-API-Key": key, "X-Pairing-Code": code}
    await guild_db.execute(
        "UPDATE guild_identity.forever_upload_installations SET pairing_expires_at = now() WHERE id = $1",
        UUID(hex=ident),
    )
    assert (
        await client.post(path, json={"action": "pair"}, headers=headers)
    ).status_code == 401
    near_deadline = await guild_db.fetchval(
        """UPDATE guild_identity.forever_upload_installations
           SET pairing_expires_at = now() + interval '1 minute' WHERE id = $1
           RETURNING pairing_expires_at""",
        UUID(hex=ident),
    )
    assert (
        await client.post(path, json={"action": "pair"}, headers=headers)
    ).status_code == 200
    assert (
        await guild_db.fetchval(
            "SELECT pairing_expires_at FROM guild_identity.forever_upload_installations WHERE id=$1",
            UUID(hex=ident),
        )
        == near_deadline
    )
    payload = request_body((CHARACTER, "Bounded upload"))
    for _ in range(12):
        assert (
            await client.post(path, json=payload, headers=headers)
        ).status_code == 200
    limited = await client.post(path, json=payload, headers=headers)
    assert limited.status_code == 429 and limited.headers["Retry-After"] == "60"
    await guild_db.execute(
        """UPDATE guild_identity.forever_upload_installations
           SET window_started_at = now() - interval '1 minute' WHERE id = $1""",
        UUID(hex=ident),
    )
    assert (await client.post(path, json=payload, headers=headers)).status_code == 200


async def test_replay_of_previous_receipt_recovers_all_222_notes_from_either_device(
    public_site, guild_db
):
    from sv_common.guild_sync.forever_installations import issue_pairing

    client, path = public_site
    notes = [(CHARACTER, "Verified note")] + [
        (f"Player-GUILD-{i}", f"Public note {i}") for i in range(1, 222)
    ]
    payload = request_body(*notes)
    exported_at = datetime.fromisoformat(payload["exported_at"]).astimezone(
        timezone.utc
    )
    previous_digest = sha256(
        json.dumps(
            {
                "exported_at": exported_at.isoformat(),
                "roster_source": payload["roster_source"],
                "notes": sorted(notes),
            },
            ensure_ascii=False,
        ).encode()
    ).hexdigest()

    previous_id = await guild_db.fetchval(
        """
        INSERT INTO guild_identity.guild_note_imports
            (guild_id,payload_digest,exported_at,roster_source,received,updated,unchanged,
             unmatched,stale,conflicting,completed_at)
        SELECT id,$1,$2,$3,222,1,0,221,0,0,now()
        FROM guild_identity.guild_scopes WHERE scope_key='fixture-pve'
        RETURNING id
        """,
        previous_digest,
        exported_at,
        payload["roster_source"],
    )

    keys = []
    for _ in range(2):
        code = await issue_pairing(guild_db, "fixture-pve", 1)
        key = f"{code.split('.')[0]}.{'p' * 43}"
        assert (
            await client.post(
                path,
                headers={"X-API-Key": key, "X-Pairing-Code": code},
                json={"action": "pair"},
            )
        ).status_code == 200
        keys.append(key)

    result = (
        await client.post(path, json=payload, headers={"X-API-Key": keys[0]})
    ).json()["data"]
    assert result["id"] != previous_id
    assert result["received"] == result["updated"] == 222
    assert result["unmatched"] == 0 and result["unlinked"] == 221
    replay = (
        await client.post(path, json=payload, headers={"X-API-Key": keys[1]})
    ).json()["data"]
    assert replay["id"] == result["id"] and replay["replay"]
    assert (
        await guild_db.fetchval(
            "SELECT unmatched FROM guild_identity.guild_note_imports WHERE id=$1",
            previous_id,
        )
        == 221
    )

    changed = request_body(
        *notes, exported_at=(exported_at + timedelta(seconds=1)).isoformat()
    )
    changed["notes"][1]["public_note"] = "Note from second officer"
    changed["notes"][1]["display_name"] = "Member-Realm"
    second = (
        await client.post(path, json=changed, headers={"X-API-Key": keys[1]})
    ).json()["data"]
    assert second["received"] == second["updated"] == 222
    assert second["unmatched"] == 0 and second["unlinked"] == 221
    older = (
        await client.post(
            path,
            json={**payload, "roster_source": "roster_update"},
            headers={"X-API-Key": keys[0]},
        )
    ).json()["data"]
    assert older["stale"] == 222
    captured = await guild_db.fetch(
        """SELECT o.character_key,o.public_note,o.display_name FROM guild_identity.guild_note_observations o
           JOIN guild_identity.guild_scopes g ON g.id=o.guild_id WHERE g.scope_key='fixture-pve'"""
    )
    assert len(captured) == 222
    target = next(row for row in captured if row["character_key"] == "Player-GUILD-1")
    assert target["public_note"] == "Note from second officer"
    assert target["display_name"] == "Member-Realm"


async def test_legacy_client_can_refresh_note_without_erasing_observed_display_name(
    site, guild_db
):
    headers = {"X-API-Key": PVE_KEY}
    payload = request_body(("Player-999-UNKNOWN", "First"))
    initial = (await site.post(PATH, json=payload, headers=headers)).json()["data"]
    assert initial["updated"] == 1 and initial["unlinked"] == 1
    enriched = {
        **payload,
        "notes": [{**payload["notes"][0], "display_name": "Observed-Realm"}],
    }
    same_note = (await site.post(PATH, json=enriched, headers=headers)).json()["data"]
    assert same_note["unchanged"] == 1
    next_time = datetime.fromisoformat(payload["exported_at"]) + timedelta(seconds=1)
    newer = request_body(
        ("Player-999-UNKNOWN", "Updated"), exported_at=next_time.isoformat()
    )
    assert (await site.post(PATH, json=newer, headers=headers)).json()["data"][
        "updated"
    ] == 1
    row = await guild_db.fetchrow(
        """SELECT display_name, public_note FROM guild_identity.guild_note_observations
           WHERE character_key='Player-999-UNKNOWN'"""
    )
    assert dict(row) == {"display_name": "Observed-Realm", "public_note": "Updated"}


async def test_player_key_assignment_and_upload_activity(public_site, guild_db):
    from uuid import UUID

    from sv_common.guild_sync.forever_installations import (
        activity,
        assign_installation,
        installations,
        issue_pairing,
        revoke_installation,
    )

    actor = await guild_db.fetchval(
        "INSERT INTO guild_identity.players(display_name) VALUES ('Fixture GL') RETURNING id"
    )
    member = await guild_db.fetchval(
        "INSERT INTO guild_identity.players(display_name) VALUES ('Fixture Member') RETURNING id"
    )
    other = await guild_db.fetchval(
        "INSERT INTO guild_identity.players(display_name) VALUES ('Other Member') RETURNING id"
    )
    code = await issue_pairing(
        guild_db, "fixture-pve", actor, assigned_player_id=member
    )
    legacy_code = await issue_pairing(guild_db, "fixture-pve", actor)
    member_id = UUID(hex=code.split(".")[0])
    legacy_id = UUID(hex=legacy_code.split(".")[0])
    assert {
        row["id"]: row["assigned_player_id"] for row in await installations(guild_db)
    } == {
        member_id: member,
        legacy_id: None,
    }
    await assign_installation(guild_db, legacy_id, other, actor)
    with pytest.raises(ValueError):
        await assign_installation(guild_db, legacy_id, member, actor)
    with pytest.raises(ValueError):
        await issue_pairing(guild_db, "fixture-pve", actor, assigned_player_id=-1)

    client, path = public_site
    member_headers = {"X-API-Key": f"{member_id.hex}.{'a' * 43}"}
    other_headers = {"X-API-Key": f"{legacy_id.hex}.{'b' * 43}"}
    for headers, pairing in ((member_headers, code), (other_headers, legacy_code)):
        response = await client.post(
            path,
            json={"action": "pair"},
            headers={**headers, "X-Pairing-Code": pairing},
        )
        assert response.status_code == 200
    pve = request_body((CHARACTER, "Shared guild-public note"))
    first = (await client.post(path, json=pve, headers=member_headers)).json()["data"]
    replay = (await client.post(path, json=pve, headers=other_headers)).json()["data"]
    assert replay["id"] == first["id"] and replay["replay"]
    pvp = request_body(
        (CHARACTER, "Wrong guild"), scope_key="fixture-pvp", ruleset="pvp"
    )
    assert (await client.post(path, json=pvp, headers=other_headers)).status_code == 401
    assert await revoke_installation(guild_db, member_id, actor_player_id=actor)
    assert not await revoke_installation(guild_db, member_id, actor_player_id=actor)
    assert (
        await client.post(path, json=pve, headers=member_headers)
    ).status_code == 401

    member_events = await activity(guild_db, player_id=member, scope_key="fixture-pve")
    assert [e["event_type"] for e in member_events] == [
        "revoked",
        "upload",
        "paired",
        "issued",
    ]
    assert all(e["player_name"] == "Fixture Member" for e in member_events)
    assert member_events[0]["actor_name"] == "Fixture GL"
    assert member_events[1]["receipt_id"] == first["id"]
    other_events = await activity(guild_db, player_id=other)
    assert [e["event_type"] for e in other_events] == [
        "failed",
        "upload",
        "paired",
        "assigned",
    ]
    assert other_events[0]["detail"] == "HTTP 401"
    assert other_events[1]["detail"] == "replay"
    assert other_events[1]["receipt_id"] == first["id"]
    assert [e["event_type"] for e in await activity(guild_db, player_id=0)] == [
        "issued"
    ]
    assert await activity(guild_db, scope_key="fixture-pvp") == []


async def test_player_can_only_have_one_current_key_per_guild(public_site, guild_db):
    from uuid import UUID

    from sv_common.guild_sync.forever_installations import (
        PlayerAlreadyHasUploadKey,
        assign_installation,
        issue_pairing,
    )

    member = await guild_db.fetchval(
        "INSERT INTO guild_identity.players(display_name) VALUES ('Single Key Member') RETURNING id"
    )
    legacy_code = await issue_pairing(guild_db, "fixture-pve", member)
    legacy_id = UUID(hex=legacy_code.split(".")[0])

    results = await asyncio.gather(
        issue_pairing(guild_db, "fixture-pve", member, assigned_player_id=member),
        assign_installation(guild_db, legacy_id, member, member),
        return_exceptions=True,
    )
    assert sum(isinstance(result, PlayerAlreadyHasUploadKey) for result in results) == 1
    assert sum(not isinstance(result, Exception) for result in results) == 1
    original_code = results[0] if isinstance(results[0], str) else legacy_code
    assigned_id = await guild_db.fetchval(
        "SELECT id FROM guild_identity.forever_upload_installations WHERE assigned_player_id=$1",
        member,
    )
    assert (
        await guild_db.fetchval(
            "SELECT count(*) FROM guild_identity.forever_upload_installations WHERE assigned_player_id=$1",
            member,
        )
        == 1
    )
    with pytest.raises(PlayerAlreadyHasUploadKey):
        await issue_pairing(guild_db, "fixture-pve", member, assigned_player_id=member)
    with pytest.raises(PlayerAlreadyHasUploadKey):
        await assign_installation(guild_db, legacy_id, member, member)

    await guild_db.execute(
        "UPDATE guild_identity.forever_upload_installations SET pairing_expires_at=now() WHERE id=$1",
        assigned_id,
    )
    replacement = await issue_pairing(
        guild_db, "fixture-pve", member, assigned_player_id=member
    )
    assert UUID(hex=replacement.split(".")[0]) != assigned_id
    assert await guild_db.fetchval(
        "SELECT pairing_digest IS NULL FROM guild_identity.forever_upload_installations WHERE id=$1",
        assigned_id,
    )

    client, path = public_site
    old_headers = {
        "X-API-Key": f"{assigned_id.hex}.{'a' * 43}",
        "X-Pairing-Code": original_code,
    }
    assert (
        await client.post(path, json={"action": "pair"}, headers=old_headers)
    ).status_code == 401
    replacement_headers = {
        "X-API-Key": f"{replacement.split('.')[0]}.{'b' * 43}",
        "X-Pairing-Code": replacement,
    }
    assert (
        await client.post(path, json={"action": "pair"}, headers=replacement_headers)
    ).status_code == 200
    with pytest.raises(PlayerAlreadyHasUploadKey):
        await issue_pairing(guild_db, "fixture-pve", member, assigned_player_id=member)


async def test_shared_companion_keeps_retail_and_forever_guilds_isolated(
    public_site, guild_db
):
    from uuid import UUID

    from sv_common.guild_sync.forever_installations import (
        issue_pairing,
        revoke_installation,
    )

    member = await guild_db.fetchval(
        "INSERT INTO guild_identity.players(display_name) VALUES ('Both Games') RETURNING id"
    )
    with pytest.raises(ValueError, match="configured upload guild"):
        await issue_pairing(
            guild_db, "fixture-retail", member, assigned_player_id=member
        )
    await guild_db.execute(
        "UPDATE guild_identity.guild_scopes SET realm_slug='first-realm' WHERE scope_key='fixture-retail'"
    )
    await add_guild(
        guild_db,
        "fixture-other-retail",
        "retail",
        "live",
        "synthetic-other",
        realm_slug="other-realm",
    )
    await add_member(
        guild_db,
        await guild_db.fetchval(
            "SELECT id FROM guild_identity.guild_scopes WHERE scope_key='fixture-retail'"
        ),
        await add_character(guild_db, "retail", "live"),
        "old scoped Retail note",
    )

    client, path = public_site
    headers = {}
    for game, scope in (("forever", "fixture-pve"), ("retail", "fixture-retail")):
        code = await issue_pairing(guild_db, scope, member, assigned_player_id=member)
        identifier = code.split(".")[0]
        keys = {"X-API-Key": f"{identifier}.{'a' * 43}", "X-Pairing-Code": code}
        if game == "retail":
            wrong = await client.post(path, json={"action": "pair"}, headers=keys)
            assert wrong.status_code == 401
        paired = await client.post(
            path, json={"action": "pair", "game": game}, headers=keys
        )
        assert paired.status_code == 200
        assert paired.json()["data"]["scope_key"] == scope
        if game == "retail":
            assert paired.json()["data"]["realm_slug"] == "first-realm"
            retail_device_id = UUID(hex=identifier)
        headers[game] = {"X-API-Key": keys["X-API-Key"]}

    retail = request_body(
        (CHARACTER, "Retail public note"),
        game="retail",
        ruleset="live",
        scope_key="fixture-retail",
        guild_realm_slug="first-realm",
    )
    forever = request_body((CHARACTER, "Forever public note"))
    assert (
        await client.post(path, json=retail, headers=headers["forever"])
    ).status_code == 401
    assert (
        await client.post(path, json=forever, headers=headers["retail"])
    ).status_code == 401
    wrong_realm = {**retail, "guild_realm_slug": "other-realm"}
    assert (
        await client.post(path, json=wrong_realm, headers=headers["retail"])
    ).status_code == 409
    wrong_guild = {**wrong_realm, "scope_key": "fixture-other-retail"}
    assert (
        await client.post(path, json=wrong_guild, headers=headers["retail"])
    ).status_code == 401
    private = {**retail, "notes": [{**retail["notes"][0], "officer_note": "private"}]}
    assert (
        await client.post(path, json=private, headers=headers["retail"])
    ).status_code == 422

    result = await client.post(path, json=retail, headers=headers["retail"])
    assert result.status_code == 200 and result.json()["data"]["unlinked"] == 0
    repeated = await client.post(path, json=retail, headers=headers["retail"])
    assert repeated.json()["data"]["id"] == result.json()["data"]["id"]
    assert repeated.json()["data"]["replay"] is True
    assert await revoke_installation(guild_db, retail_device_id, actor_player_id=member)
    assert (
        await client.post(path, json=retail, headers=headers["retail"])
    ).status_code == 401
    assert (
        await client.post(path, json=forever, headers=headers["forever"])
    ).status_code == 200
    assert {
        (row["game"], row["public_note"])
        for row in await guild_db.fetch(
            """SELECT g.game, o.public_note FROM guild_identity.guild_note_observations o
               JOIN guild_identity.guild_scopes g ON g.id=o.guild_id"""
        )
    } == {("forever", "Forever public note"), ("retail", "Retail public note")}
    assert dict(
        await guild_db.fetchrow(
            "SELECT guild_note,officer_note FROM guild_identity.wow_characters"
        )
    ) == {"guild_note": "legacy Retail note", "officer_note": "legacy officer note"}


async def test_one_pairing_returns_and_authorizes_all_selected_guilds(
    public_site, guild_db
):
    from sv_common.guild_sync.forever_installations import (
        PlayerAlreadyHasUploadKey,
        activity,
        issue_shared_pairing,
        revoke_installation,
    )
    from uuid import UUID

    player = await guild_db.fetchval(
        "INSERT INTO guild_identity.players(display_name) VALUES ('Shared Account') RETURNING id"
    )
    await add_guild(
        guild_db, "retail-first", "retail", "live", "one", realm_slug="senjin"
    )
    await add_guild(
        guild_db, "retail-second", "retail", "live", "two", realm_slug="thrall"
    )
    await add_guild(
        guild_db, "retail-unassigned", "retail", "live", "three", realm_slug="area-52"
    )
    scopes = ["fixture-pve", "retail-first", "retail-second"]
    with pytest.raises(ValueError, match="cannot be distinguished"):
        await issue_shared_pairing(
            guild_db, ["fixture-pve", "fixture-pvp"], player, player
        )
    results = await asyncio.gather(
        issue_shared_pairing(guild_db, scopes, player, player),
        issue_shared_pairing(guild_db, scopes, player, player),
        return_exceptions=True,
    )
    assert sum(isinstance(r, PlayerAlreadyHasUploadKey) for r in results) == 1
    code = next(r for r in results if isinstance(r, str))
    installation_id = UUID(hex=code.split(".")[0])
    headers = {"X-API-Key": f"{installation_id.hex}.{'k' * 43}"}
    client, path = public_site

    setup_request = {"action": "pair-guilds"}
    assert (
        await client.post(path, json=setup_request, headers=headers)
    ).status_code == 401
    config_request = {"action": "configuration"}
    assert (
        await client.post(path, json=config_request, headers=headers)
    ).status_code == 401
    response = await client.post(
        path, json=setup_request, headers={**headers, "X-Pairing-Code": code}
    )
    assert response.status_code == 200
    guilds = {g["scope_key"]: g for g in response.json()["data"]["guilds"]}
    assert set(guilds) == set(scopes)
    assert guilds["retail-first"]["realm_slug"] == "senjin"
    assert guilds["retail-second"]["realm_slug"] == "thrall"
    assert guilds["fixture-pve"]["ruleset"] == "pve"
    assert (
        await client.post(path, json=config_request, headers=headers)
    ).json() == response.json()

    forever = request_body((CHARACTER, "Forever public note"))
    assert (await client.post(path, json=forever, headers=headers)).status_code == 200
    retail = request_body(
        (CHARACTER, "Retail public note"),
        game="retail",
        ruleset="live",
        scope_key="retail-first",
        guild_realm_slug="senjin",
    )
    wrong_realm = {**retail, "guild_realm_slug": "thrall"}
    assert (
        await client.post(path, json=wrong_realm, headers=headers)
    ).status_code == 409
    assert (await client.post(path, json=retail, headers=headers)).status_code == 200
    second_guild = {**wrong_realm, "scope_key": "retail-second"}
    assert (
        await client.post(path, json=second_guild, headers=headers)
    ).status_code == 200
    outsider = {
        **retail,
        "scope_key": "retail-unassigned",
        "guild_realm_slug": "area-52",
    }
    assert (await client.post(path, json=outsider, headers=headers)).status_code == 401

    events = await activity(guild_db, player_id=player)
    assert {e["scope_key"] for e in events if e["event_type"] == "upload"} == set(
        scopes
    )
    assert await revoke_installation(guild_db, installation_id)
    for body in (forever, retail, second_guild, config_request):
        assert (await client.post(path, json=body, headers=headers)).status_code == 401

"""Build scoped public-note requests and verify committed imports."""

import re
import ssl
from datetime import UTC, datetime
from urllib.parse import urlsplit

import httpx


def validate_destination(api_url: str, scope_key: str) -> str:
    address = api_url.strip().rstrip("/")
    parsed = urlsplit(address)
    loopback = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
    if (
        not parsed.hostname
        or parsed.username is not None
        or parsed.password is not None
        or parsed.query
        or parsed.fragment
        or (parsed.scheme != "https" and not (parsed.scheme == "http" and loopback))
    ):
        raise ValueError("Enter an HTTPS website API URL or a loopback test URL.")
    if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", scope_key):
        raise ValueError("Enter the website's Forever guild scope key.")
    return address


def realm_slug(realm: str) -> str:
    return re.sub(r"\s+", "-", realm.strip().lower().replace("'", "").replace("’", ""))


def matches_guild(export: dict, scope: dict) -> bool:
    name = export.get("guildName")
    if not isinstance(name, str) or name.casefold() != scope["guild_name"].casefold():
        return False
    if export.get("game") != scope["game"]:
        return False
    if scope["game"] == "forever":
        return True
    realm = export.get("guildRealm")
    return (
        isinstance(realm, str)
        and realm_slug(realm) == scope["realm_slug"]
        and export.get("region") == scope["region"]
    )


def forever_payload(export: dict, scope: dict) -> dict:
    """Translate the Forever addon's public-note payload without inventing missing fields."""
    exported_at = export.get("exportTime")
    game = scope.get("game", "forever")
    if export.get("version") != 2 or export.get("game") != game:
        raise ValueError(f"Expected a version 2 {game} export")
    realm_payload = {}
    if game == "retail":
        realm = export.get("guildRealm")
        if not isinstance(realm, str) or export.get("region") != scope["region"]:
            raise ValueError(
                "The Retail export needs its guild realm and matching region."
            )
        slug = realm_slug(realm)
        if slug != scope.get("realm_slug"):
            raise ValueError("The Retail export belongs to a different guild realm.")
        realm_payload["guild_realm_slug"] = slug
    if type(exported_at) is not int or exported_at <= 0:
        raise ValueError("Forever export has no usable timestamp")
    guild_name = export.get("guildName")
    roster_source = export.get("rosterSource")
    if not isinstance(guild_name, str) or not guild_name.strip():
        raise ValueError("Forever export has no guild name")
    if roster_source not in ("roster_update", "client_cache"):
        raise ValueError("Forever export has no usable roster source")
    rows = export.get("notes")
    if isinstance(rows, dict) and set(rows) == set(range(1, len(rows) + 1)):
        rows = [rows[index] for index in range(1, len(rows) + 1)]
    if not isinstance(rows, list) or not rows:
        raise ValueError("Forever export contains no readable notes")
    notes = []
    for row in rows:
        if not isinstance(row, dict) or not isinstance(row.get("characterKey"), str):
            raise ValueError("Forever note has no character identity")
        if not isinstance(row.get("publicNote"), str):
            raise ValueError("Forever note is missing or unreadable")
        note = {"character_key": row["characterKey"], "public_note": row["publicNote"]}
        if isinstance(row.get("displayName"), str) and row["displayName"]:
            note["display_name"] = row["displayName"]
        notes.append(note)

    return {
        "scope_key": scope["scope_key"],
        "region": scope["region"],
        "ruleset": scope["ruleset"],
        "game": game,
        **realm_payload,
        "guild_name": guild_name,
        "exported_at": datetime.fromtimestamp(exported_at, UTC).isoformat(),
        "roster_source": roster_source,
        "notes": notes,
    }


def matching_receipt(receipt: dict, payload: dict) -> dict | None:
    if not isinstance(receipt, dict):
        return None
    completed = receipt.get("data")
    if (
        receipt.get("ok") is not True
        or receipt.get("status") != "completed"
        or receipt.get("scope_key") != payload["scope_key"]
        or not isinstance(completed, dict)
        or not completed.get("completed_at")
        or completed.get("received") != len(payload["notes"])
        or not isinstance(completed.get("exported_at"), str)
        or completed.get("roster_source") != payload["roster_source"]
    ):
        return None
    if datetime.fromisoformat(completed["exported_at"].replace("Z", "+00:00")) != (
        datetime.fromisoformat(payload["exported_at"])
    ):
        return None
    return completed


def submit_notes(api_url: str, api_key: str, payload: dict, *, auth=None, paired=False):
    return httpx.post(
        api_url if paired else f"{api_url.rstrip('/')}/guild-sync/addon-upload/v2",
        json=payload,
        headers={"X-API-Key": api_key, "Content-Type": "application/json"},
        auth=auth,
        follow_redirects=False,
        verify=ssl.create_default_context(),
        timeout=15.0,
    )

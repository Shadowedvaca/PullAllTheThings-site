"""Watch the installed Forever addon and retain the site's completed import receipt."""

import time
from dataclasses import dataclass, field
from pathlib import Path

import httpx
from dotenv import dotenv_values

from . import forever_pairing
from .export_roster_json import write_document
from .forever_notes_client import (
    forever_payload,
    matches_guild,
    matching_receipt,
    submit_notes,
    validate_destination,
)
from .saved_variables import LuaParser
from .watch_forever_roster import file_stamp


class UploadRejected(ValueError):
    """A safe error message from our own receipt and HTTP status checks."""


@dataclass(frozen=True)
class NotesConnection:
    api_url: str
    scope: dict
    api_key: str = field(repr=False)
    auth: tuple[str, str] | None = field(default=None, repr=False)
    paired: bool = False


def load_device(device: dict) -> NotesConnection:
    scope = {field: device[field] for field in ("scope_key", "region", "ruleset")}
    game = device.get("game", "forever")
    if game == "retail":
        scope.update(game=game, realm_slug=device["realm_slug"])
    url = validate_destination(device["url"], scope["scope_key"])
    secret = forever_pairing.read_secret(
        forever_pairing.device_target(url, device["installation_id"])
    )
    if not secret:
        raise ValueError("Pair this installation with the website in Setup.")
    auth = tuple(secret["auth"]) if secret.get("auth") else None
    return NotesConnection(url, scope, secret["key"], auth, paired=True)


def load_shared_device(device: dict, client: str) -> list[NotesConnection]:
    url = device["url"]
    secret = forever_pairing.read_secret(
        forever_pairing.device_target(url, device["installation_id"])
    )
    if not secret:
        raise ValueError("Pair this installation with the website in Setup.")
    return [
        NotesConnection(
            validate_destination(url, guild["scope_key"]),
            guild,
            secret["key"],
            paired=True,
        )
        for guild in device["guilds"]
        if guild["game"] == client
    ]


def load_connection(path: Path, *, region: str) -> NotesConnection:
    with path.open(encoding="utf-8-sig") as profile:
        values = dotenv_values(stream=profile, interpolate=False)
    scope_key = values.get("GUILD_SYNC_FOREVER_GUILD") or ""
    url = validate_destination(values.get("GUILD_SYNC_API_URL") or "", scope_key)
    key = values.get("GUILD_SYNC_API_KEY")
    if not key or any(ord(character) < 32 for character in key):
        raise ValueError("The website upload profile needs its scoped upload key.")
    ruleset = values.get("GUILD_SYNC_FOREVER_RULESET")
    if values.get("GUILD_SYNC_FOREVER_REGION") != region or not ruleset:
        raise ValueError(
            "The upload profile must provide the matching region and its website ruleset."
        )
    username = values.get("GUILD_SYNC_HTTP_USER") or ""
    password = values.get("GUILD_SYNC_HTTP_PASSWORD") or ""
    if bool(username) != bool(password):
        raise ValueError(
            "The upload profile must supply both website sign-in fields or neither."
        )
    return NotesConnection(
        url,
        {"scope_key": scope_key, "region": region, "ruleset": ruleset},
        key,
        (username, password) if username else None,
    )


def upload_snapshot(export: dict, connection: NotesConnection) -> dict:
    payload = forever_payload(export, connection.scope)
    response = submit_notes(
        connection.api_url,
        connection.api_key,
        payload,
        auth=connection.auth,
        paired=connection.paired,
    )
    if response.status_code != 200:
        raise UploadRejected(
            f"The website rejected the upload (HTTP {response.status_code})."
        )
    result = matching_receipt(response.json(), payload)
    if result is None:
        raise UploadRejected("The website returned no matching completed import.")
    return {
        "scope_key": payload["scope_key"],
        **{
            key: result[key]
            for key in (
                "id",
                "exported_at",
                "completed_at",
                "received",
                "updated",
                "unchanged",
                "unmatched",
                "stale",
                "conflicting",
            )
        },
    }


def process_saved_notes(
    source: Path, receipt: Path, connection: NotesConnection, observed
):
    table = (
        "GuildSyncRetailDB"
        if connection.scope.get("game") == "retail"
        else "GuildSyncForeverDB"
    )
    data = LuaParser.parse_file(source, table_name=table)
    if file_stamp(source) != observed:
        return None
    result = upload_snapshot(data.get("lastExport") or {}, connection)
    write_document(receipt, result, replace=True)
    return result


def watch_exports(source, game, process):
    last_completed = None
    last_error = None
    delay = 15
    while True:
        try:
            observed = file_stamp(source)
            if observed != last_completed and process(observed):
                last_completed = observed
                last_error = None
                delay = 15
        except (
            OSError,
            ValueError,
            TypeError,
            KeyError,
            RecursionError,
            httpx.HTTPError,
        ) as exc:
            reason = str(exc) if isinstance(exc, UploadRejected) else type(exc).__name__
            if reason != last_error:
                print(
                    f"Waiting for a saved {game} notes export or website receipt ({reason}).",
                    flush=True,
                )
                last_error = reason
            time.sleep(delay)
            delay = min(delay * 2, 300)
        time.sleep(5)


def watch(source: Path, receipt: Path, connection: NotesConnection):
    def process(observed):
        result = process_saved_notes(source, receipt, connection, observed)
        if result is None:
            return False
        print(
            f"Website import {result['id']} completed. "
            f"{result['updated']} updated, {result['unmatched']} unmatched.",
            flush=True,
        )
        return True

    watch_exports(source, connection.scope.get("game", "forever").title(), process)


def process_shared_notes(source, receipt, connections, observed, completed):
    game = connections[0].scope["game"]
    table = "GuildSyncRetailDB" if game == "retail" else "GuildSyncForeverDB"
    data = LuaParser.parse_file(source, table_name=table)
    if file_stamp(source) != observed:
        return False
    exports = data.get("exportsByGuild") or []
    failure = None
    for connection in connections:
        scope = connection.scope
        snapshot = next(
            (item for item in reversed(exports) if matches_guild(item, scope)), None
        )
        if snapshot is None or completed.get(scope["scope_key"]) == snapshot:
            continue
        try:
            result = upload_snapshot(snapshot, connection)
            write_document(receipt, result, replace=True)
        except (OSError, ValueError, TypeError, KeyError, httpx.HTTPError) as exc:
            failure = exc
        else:
            completed[scope["scope_key"]] = snapshot
            print(
                f"Website import {result['id']} completed for {scope['scope_key']}. "
                f"{result['updated']} updated, {result['unmatched']} unmatched.",
                flush=True,
            )
    if failure is not None:
        raise failure
    return True


def watch_shared(source, receipt, connections):
    completed = {}

    def process(observed):
        return process_shared_notes(source, receipt, connections, observed, completed)

    watch_exports(source, connections[0].scope["game"].title(), process)

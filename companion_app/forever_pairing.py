"""Pair the desktop watcher with the website and keep its key in Windows."""

import json
import re
import ssl
from secrets import token_urlsafe

import httpx

UPLOAD_PATH = "/api/guild-sync/forever-upload"
SITE_PASSWORD_ENVIRONMENT = "Test"
UPLOAD_HOSTS = {
    "Production": "uploads.pullallthethings.com",
    "Development": "dev.pullallthethings.com",
    "Test": "test.pullallthethings.com",
}
_CODE = re.compile(r"([a-f0-9]{32})\.[A-Za-z0-9_-]{32,64}")
_CREDENTIALS = "PATT Forever Roster Export"


def device_target(url: str, installation_id: str) -> str:
    if not re.fullmatch(r"[a-f0-9]{32}", installation_id):
        raise ValueError("Setup has an invalid installation ID.")
    for host in UPLOAD_HOSTS.values():
        if url == f"https://{host}{UPLOAD_PATH}":
            return f"{host}/{installation_id}"
    raise ValueError("Setup has an invalid website upload address.")


def _vault():
    from keyring.backends.Windows import WinVaultKeyring

    return WinVaultKeyring()


def read_secret(target: str, *, vault=None) -> dict | None:
    try:
        saved = (vault or _vault()).get_password(_CREDENTIALS, target)
    except Exception as exc:
        raise ValueError(
            "Windows Credential Manager could not read the upload credential."
        ) from exc
    return json.loads(saved) if saved else None


def save_secret(target: str, secret: dict, *, vault=None):
    try:
        (vault or _vault()).set_password(_CREDENTIALS, target, json.dumps(secret))
    except Exception as exc:
        raise ValueError(
            "Windows Credential Manager could not save the upload credential."
        ) from exc


def delete_secret(target: str):
    try:
        vault = _vault()
        if vault.get_password(_CREDENTIALS, target):
            vault.delete_password(_CREDENTIALS, target)
    except Exception as exc:
        raise ValueError(
            "Windows Credential Manager could not remove the upload credential."
        ) from exc


def _configuration_response(url, key, action, *, code=None, post=httpx.post):
    headers = {"X-API-Key": key}
    if code is not None:
        headers["X-Pairing-Code"] = code
    try:
        response = post(
            url,
            json={"action": action},
            headers=headers,
            follow_redirects=False,
            verify=ssl.create_default_context(),
            timeout=15,
        )
    except httpx.HTTPError as exc:
        raise ValueError("Could not reach the website. Retry Setup.") from exc
    if response.status_code != 200:
        raise ValueError(
            f"The website rejected GuildSync setup (HTTP {response.status_code}). Check the environment and pairing code."
        )
    try:
        guilds = response.json()["data"]["guilds"]
        if not isinstance(guilds, list) or not 1 <= len(guilds) <= 25:
            raise ValueError
        for guild in guilds:
            if guild["game"] not in ("forever", "retail"):
                raise ValueError
            for field in ("scope_key", "guild_name", "region", "ruleset"):
                if not isinstance(guild[field], str) or not guild[field].strip():
                    raise ValueError
            if not re.fullmatch(r"[a-z0-9][a-z0-9-]{0,99}", guild["scope_key"]):
                raise ValueError
            if guild["game"] == "retail" and not re.fullmatch(
                r"[a-z0-9][a-z0-9-]{0,63}", guild["realm_slug"] or ""
            ):
                raise ValueError
        if len({g["scope_key"] for g in guilds}) != len(guilds):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError(
            "The website returned an invalid guild configuration."
        ) from exc
    return guilds


def pair_guilds(environment, code, *, vault=None, post=httpx.post):
    code = code.strip()
    match = _CODE.fullmatch(code)
    if match is None:
        raise ValueError("Paste a valid pairing code from Player Manager.")
    installation_id = match[1]
    url = f"https://{UPLOAD_HOSTS[environment]}{UPLOAD_PATH}"
    target = device_target(url, installation_id)
    existing = read_secret(target, vault=vault)
    key = existing["key"] if existing else f"{installation_id}.{token_urlsafe(32)}"
    # Keep the same credential for retries if the first response is lost.
    save_secret(target, {"key": key}, vault=vault)
    guilds = _configuration_response(url, key, "pair-guilds", code=code, post=post)
    return {"url": url, "installation_id": installation_id, "guilds": guilds}


def refresh_guilds(device, *, vault=None, post=httpx.post):
    target = device_target(device["url"], device["installation_id"])
    secret = read_secret(target, vault=vault)
    if not secret:
        raise ValueError("Enter a pairing code from Player Manager.")
    guilds = _configuration_response(
        device["url"], secret["key"], "configuration", post=post
    )
    return {
        "url": device["url"],
        "installation_id": device["installation_id"],
        "guilds": guilds,
    }


def pair(
    environment: str,
    code: str,
    *,
    guild: str,
    region: str,
    game: str = "forever",
    auth: tuple[str, str] | None = None,
    vault=None,
    post=httpx.post,
) -> dict:
    match = _CODE.fullmatch(code.strip())
    if match is None:
        raise ValueError("Paste a valid pairing code from the website.")
    installation_id = match[1]
    host = UPLOAD_HOSTS[environment]
    url = f"https://{host}{UPLOAD_PATH}"
    target = device_target(url, installation_id)
    existing = read_secret(target, vault=vault)
    key = existing["key"] if existing else f"{installation_id}.{token_urlsafe(32)}"
    # Persist the same device key before the request so a lost response is retryable.
    secret = {"key": key}
    if environment == SITE_PASSWORD_ENVIRONMENT and auth is not None:
        secret["auth"] = auth
    else:
        auth = None
    save_secret(target, secret, vault=vault)
    pair_request = {"action": "pair"}
    if game == "retail":
        pair_request["game"] = game
    try:
        response = post(
            url,
            json=pair_request,
            headers={"X-API-Key": key, "X-Pairing-Code": code.strip()},
            auth=auth,
            follow_redirects=False,
            verify=ssl.create_default_context(),
            timeout=15,
        )
    except httpx.HTTPError as exc:
        raise ValueError(
            "Could not reach the website. Retry setup with the same pairing code."
        ) from exc
    if response.status_code != 200:
        raise ValueError(
            f"The website rejected pairing (HTTP {response.status_code}). Check the WoW version, environment, and code."
        )
    try:
        scope = response.json()["data"]
        issued_scope = {
            field: scope[field]
            for field in ("scope_key", "guild_name", "region", "ruleset")
        }
        if scope.get("game", "forever") != game:
            raise ValueError
        if game == "retail":
            issued_scope.update(game=game, realm_slug=scope["realm_slug"])
        if not all(isinstance(value, str) and value for value in issued_scope.values()):
            raise ValueError
    except (KeyError, TypeError, ValueError) as exc:
        raise ValueError("The website returned an invalid pairing response.") from exc
    if (
        issued_scope["guild_name"].casefold() != guild.casefold()
        or issued_scope["region"] != region
    ):
        raise ValueError("The pairing code belongs to a different guild or region.")
    return {"url": url, "installation_id": installation_id, **issued_scope}

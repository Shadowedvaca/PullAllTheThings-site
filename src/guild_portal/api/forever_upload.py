"""The public GuildSync endpoint accepts pairing and public note uploads."""

import logging
from typing import Annotated, Literal
from urllib.parse import urlsplit

import asyncpg
from fastapi import APIRouter, Depends, Header, HTTPException, Request
from pydantic import BaseModel, ConfigDict

from guild_portal.config import get_settings
from sv_common.guild_sync.api.routes import get_db_pool
from sv_common.guild_sync.forever_installations import (
    UploadRateExceeded,
    credential_parts,
    pair_installation,
    record_failed_upload,
    shared_configuration,
)
from sv_common.guild_sync.forever_notes import (
    ForeverNoteExport,
    RetailNoteExport,
    apply_guild_notes,
)

logger = logging.getLogger(__name__)
PATH = "/api/guild-sync/forever-upload"
router = APIRouter()


class PairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pair"]
    game: Literal["retail", "forever"] = "forever"


class SharedPairRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["pair-guilds"]


class ConfigurationRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    action: Literal["configuration"]


async def _require_upload_host(request: Request) -> None:
    address = urlsplit(get_settings().forever_upload_url)
    if (
        address.scheme != "https"
        or address.path != PATH
        or address.hostname != request.url.hostname
    ):
        raise HTTPException(404, "Not found")
    if (
        request.headers.get("content-type", "").partition(";")[0].strip().lower()
        != "application/json"
    ):
        raise HTTPException(415, "Expected application/json")


@router.post(
    PATH, include_in_schema=False, dependencies=[Depends(_require_upload_host)]
)
async def forever_upload(
    payload: ForeverNoteExport
    | RetailNoteExport
    | PairRequest
    | SharedPairRequest
    | ConfigurationRequest,
    pool: Annotated[asyncpg.Pool, Depends(get_db_pool)],
    x_api_key: Annotated[str | None, Header()] = None,
    x_pairing_code: Annotated[str | None, Header()] = None,
):
    try:
        if isinstance(payload, (PairRequest, SharedPairRequest)):
            game = payload.game if isinstance(payload, PairRequest) else None
            data = await pair_installation(pool, x_pairing_code, x_api_key, game=game)
            return {"ok": True, "data": data}
        if isinstance(payload, ConfigurationRequest):
            return {"ok": True, "data": await shared_configuration(pool, x_api_key)}
        result = await apply_guild_notes(pool, payload, x_api_key, installed=True)
    except PermissionError as exc:
        await record_failed_upload(pool, x_api_key, status=401)
        raise HTTPException(
            401, "Invalid installation credential or pairing code"
        ) from exc
    except UploadRateExceeded as exc:
        await record_failed_upload(pool, x_api_key, status=429)
        raise HTTPException(
            429, "Upload rate exceeded", headers={"Retry-After": "60"}
        ) from exc
    except ValueError as exc:
        await record_failed_upload(pool, x_api_key, status=409)
        raise HTTPException(409, str(exc)) from exc
    installation_id, _ = credential_parts(x_api_key)
    logger.info(
        "Forever upload installation=%s receipt=%s received=%d updated=%d unmatched=%d unlinked=%d replay=%s",
        installation_id,
        result["id"],
        result["received"],
        result["updated"],
        result["unmatched"],
        result["unlinked"],
        result["replay"],
    )
    return {
        "ok": True,
        "status": "completed",
        "scope_key": payload.scope_key,
        "data": result,
    }

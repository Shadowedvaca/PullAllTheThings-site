"""Application settings loaded from environment variables / .env file."""

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", extra="ignore")

    database_url: str
    jwt_secret_key: str
    jwt_algorithm: str = "HS256"
    jwt_member_expire_minutes: int = 10080  # 7 days
    jwt_privileged_expire_minutes: int = 720  # 12 hours
    jwt_privileged_rank_level: int = 4
    discord_bot_token: str = ""
    discord_guild_id: str = ""
    google_apps_script_url: str = ""
    app_env: str = "development"
    app_port: int = 8100
    app_host: str = "0.0.0.0"
    commit_sha: str = "unknown"

    # Blizzard API (Phase 2.5)
    blizzard_client_id: str = ""
    blizzard_client_secret: str = ""

    # Guild sync config (fallback env vars — overridden by site_config DB table)
    guild_realm_slug: str = "senjin"
    guild_name_slug: str = "pull-all-the-things"

    # Companion app API key
    guild_sync_api_key: str = ""
    forever_upload_url: str = ""

    # Public-facing app URL (used for OAuth redirect URIs — no trailing slash)
    # e.g. https://dev.pullallthethings.com
    app_url: str = ""

    # Battle.net OAuth token encryption (separate key from JWT — see docs/OPERATIONS.md)
    bnet_token_encryption_key: str = ""


_settings: Settings | None = None


def get_settings() -> Settings:
    global _settings
    if _settings is None:
        _settings = Settings()
    return _settings

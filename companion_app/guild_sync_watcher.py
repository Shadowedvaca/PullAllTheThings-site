#!/usr/bin/env python3
"""
Guild Sync Companion App

Watches for WoW addon SavedVariables updates and uploads guild roster data
to the guild API server automatically.

Runs as a background process on the gaming PC.
Minimal resource usage — just watches a single file for changes.

Usage:
    python guild_sync_watcher.py

Or install as a Windows service / startup task.
"""

import json
import logging
import os
import sys
import time
from threading import Lock
from datetime import datetime
from pathlib import Path
from urllib.parse import urlparse

import httpx
from dotenv import load_dotenv
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

if __package__:
    from .saved_variables import LuaParser
    from .forever_notes_client import forever_payload as scoped_forever_payload, matching_receipt
else:
    from saved_variables import LuaParser
    from forever_notes_client import forever_payload as scoped_forever_payload, matching_receipt

# Load config
load_dotenv()

API_URL = os.getenv("GUILD_SYNC_API_URL", "")
if not API_URL:
    logging.basicConfig(level=logging.ERROR)
    logging.error("GUILD_SYNC_API_URL is not set. Set it in your .env file (e.g. GUILD_SYNC_API_URL=https://yoursite.com/api)")
    sys.exit(1)
API_KEY = os.getenv("GUILD_SYNC_API_KEY", "")
WOW_SV_PATH = os.getenv("WOW_SAVED_VARIABLES_PATH", "")
POLL_INTERVAL = int(os.getenv("POLL_INTERVAL", "30"))
DEBUG = os.getenv("DEBUG", "false").lower() == "true"

# File to watch
PROFILE = os.getenv("GUILD_SYNC_PROFILE", "retail").strip().lower()
TARGET_FILE = "GuildSyncForever.lua" if PROFILE == "forever" else "GuildSync.lua"
FOREVER_HTTP_USER = os.getenv("GUILD_SYNC_HTTP_USER", "")
FOREVER_HTTP_PASSWORD = os.getenv("GUILD_SYNC_HTTP_PASSWORD", "")
FOREVER_SCOPE = {
    "scope_key": os.getenv("GUILD_SYNC_FOREVER_GUILD", "").strip(),
    "region": os.getenv("GUILD_SYNC_FOREVER_REGION", "").strip(),
    "ruleset": os.getenv("GUILD_SYNC_FOREVER_RULESET", "").strip(),
}

# Minimum time between uploads (prevent rapid-fire on multiple writes)
UPLOAD_DEBOUNCE_SECONDS = 10

# Setup logging
log_level = logging.DEBUG if DEBUG else logging.INFO
logging.basicConfig(
    level=log_level,
    format="%(asctime)s [%(levelname)s] %(message)s",
    handlers=[
        logging.StreamHandler(),
        logging.FileHandler("guild_sync_watcher.log", encoding="utf-8"),
    ],
)
logger = logging.getLogger("GuildSync")


def forever_payload(export: dict) -> dict:
    return scoped_forever_payload(export, FOREVER_SCOPE)


class SyncWatcher(FileSystemEventHandler):
    """Watches for changes to the GuildSync SavedVariables file."""

    def __init__(self):
        self.last_upload_time = 0.0
        self.last_export_time = 0
        self._file_lock = Lock()
        self._last_forever_snapshot = None

    def _handle_event(self, event):
        if event.is_directory:
            return
        path = event.dest_path if event.event_type == "moved" else event.src_path
        if os.path.basename(path) != TARGET_FILE:
            return
        logger.info("Detected %s on %s", event.event_type, TARGET_FILE)
        self._process_file(path)

    def on_modified(self, event):
        """WoW sometimes modifies in place."""
        self._handle_event(event)

    def on_created(self, event):
        """WoW often does atomic writes: delete old file + create new one."""
        self._handle_event(event)

    def on_moved(self, event):
        """Handle a completed file renamed into the watch folder."""
        self._handle_event(event)

    def _process_file(self, filepath: str):
        """Serialize observer notifications and the fallback poll."""
        if not self._file_lock.acquire(blocking=False):
            return
        try:
            if PROFILE == "forever":
                self._process_forever_file(Path(filepath))
            else:
                self._process_retail_file(filepath)
        finally:
            self._file_lock.release()

    def _process_forever_file(self, filepath: Path):
        now = time.monotonic()
        if self.last_upload_time and now - self.last_upload_time < UPLOAD_DEBOUNCE_SECONDS:
            return
        try:
            time.sleep(1)
            snapshot = filepath.read_bytes()
            if snapshot == self._last_forever_snapshot:
                return
            export = LuaParser.parse(snapshot.decode("utf-8-sig"), "GuildSyncForeverDB")
            payload = forever_payload(export.get("lastExport") or {})
        except (OSError, ValueError, TypeError, OverflowError):
            logger.warning("Waiting for a usable Forever notes export")
            return

        self.last_upload_time = now
        if not self._upload(payload):
            return
        self._last_forever_snapshot = snapshot
        try:
            archive = filepath.parent / "archive"
            archive.mkdir(exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
            (archive / f"{filepath.stem}_{timestamp}.lua").write_bytes(snapshot)
        except OSError:
            logger.warning("Forever import completed but the export snapshot could not be archived")

    def _process_retail_file(self, filepath: str):
        """Parse and upload a legacy Retail export."""
        # Debounce: don't upload too frequently
        now = time.time()
        if now - self.last_upload_time < UPLOAD_DEBOUNCE_SECONDS:
            logger.debug("Debouncing — too soon since last upload")
            return

        try:
            # Wait a moment for the file to finish writing
            time.sleep(1)

            data = LuaParser.parse_file(filepath)

            last_export = data.get("lastExport")
            if not last_export:
                logger.warning("No lastExport data found in SavedVariables")
                return

            export_time = last_export.get("exportTime", 0)

            # Only upload if this is a NEW export
            if export_time <= self.last_export_time:
                logger.debug("Export time hasn't changed, skipping upload")
                return

            characters = last_export.get("characters", [])
            if not characters:
                logger.warning("No characters in export data")
                return

            logger.info(
                "New export detected: %d characters, exported at %s",
                len(characters),
                last_export.get("exportTimeISO", "unknown"),
            )

            # Transform to API format
            api_payload = {
                "characters": [
                    {
                        "name": char.get("name", ""),
                        "realm": char.get("realm", ""),
                        "class": char.get("class", ""),
                        "level": char.get("level", 0),
                        "rank": char.get("rank", 99),
                        "rank_name": char.get("rankName", "Unknown"),
                        "guild_note": char.get("note", ""),
                        "officer_note": char.get("officerNote", ""),
                        "is_online": char.get("isOnline", False),
                        "last_online": char.get("lastOnline", ""),
                        "zone": char.get("zone", ""),
                    }
                    for char in characters
                ],
                "addon_version": last_export.get("addonVersion", "unknown"),
                "uploaded_by": "companion_app",
            }

            # Upload to API
            if self._upload(api_payload):
                self.last_export_time = export_time
                self.last_upload_time = now
                self._archive(filepath)
            else:
                self.last_upload_time = now  # still debounce on failure

        except Exception as e:
            logger.error("Error processing SavedVariables: %s", e, exc_info=True)

    def _upload(self, payload: dict) -> bool:
        """Upload parsed data to the guild API. Returns True on success."""
        version = "/v2" if PROFILE == "forever" else ""
        url = f"{API_URL.rstrip('/')}/guild-sync/addon-upload{version}"

        try:
            options = {}
            if PROFILE == "forever" and FOREVER_HTTP_USER:
                options["auth"] = (FOREVER_HTTP_USER, FOREVER_HTTP_PASSWORD)
            response = httpx.post(
                url,
                json=payload,
                headers={
                    "X-API-Key": API_KEY,
                    "Content-Type": "application/json",
                },
                timeout=30.0,
                **options,
            )

            if PROFILE == "forever":
                return self._report_forever_upload(response, payload)
            if response.status_code == 200:
                result = response.json()
                logger.info(
                    "Upload successful: %d characters processed",
                    result.get("characters_received", 0),
                )
                return True
            else:
                logger.error(
                    "Upload failed (HTTP %d): %s",
                    response.status_code,
                    response.text[:500],
                )
                return False

        except httpx.ConnectError:
            logger.error("Cannot connect to API at %s — is the server running?", API_URL)
            return False
        except Exception as e:
            if PROFILE == "forever":
                logger.error("Forever upload could not be verified: %s", type(e).__name__)
            else:
                logger.error("Upload error: %s", e, exc_info=True)
            return False

    @staticmethod
    def _report_forever_upload(response: httpx.Response, payload: dict) -> bool:
        if response.status_code != 200:
            logger.error("Forever notes upload failed (HTTP %d)", response.status_code)
            return False
        completed = matching_receipt(response.json(), payload)
        if completed is None:
            logger.warning("The website has not returned a matching completed Forever import")
            return False
        logger.info(
            "Forever import completed: %d updated, %d unchanged, %d unmatched, "
            "%d stale, %d conflicting (replay=%s)",
            completed["updated"], completed["unchanged"], completed["unmatched"],
            completed["stale"], completed["conflicting"], completed["replay"],
        )
        return True

    def _archive(self, filepath: str):
        """Move the uploaded file to an archive subfolder."""
        try:
            archive_dir = os.path.join(os.path.dirname(filepath), "archive")
            os.makedirs(archive_dir, exist_ok=True)
            timestamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            stem = os.path.splitext(os.path.basename(filepath))[0]
            dest = os.path.join(archive_dir, f"{stem}_{timestamp}.lua")
            os.rename(filepath, dest)
            logger.info("Archived to %s", dest)
        except Exception as e:
            logger.warning("Could not archive file: %s", e)


def validate_config():
    """Validate configuration before starting."""
    errors = []

    if PROFILE not in {"retail", "forever"}:
        errors.append("GUILD_SYNC_PROFILE must be retail or forever")
    if PROFILE == "forever":
        if not all(FOREVER_SCOPE.values()):
            errors.append("Forever profile requires guild, region, and ruleset")
        target = urlparse(API_URL)
        if target.username or target.password:
            errors.append("Configure Forever HTTP credentials outside the API URL")
        if bool(FOREVER_HTTP_USER) != bool(FOREVER_HTTP_PASSWORD):
            errors.append("Set both Forever HTTP credential fields or leave both empty")
        if target.scheme != "https" and (
            target.scheme != "http" or target.hostname not in {"localhost", "127.0.0.1", "::1"}
        ):
            errors.append("Forever profile requires HTTPS or a loopback test URL")

    if not API_URL:
        errors.append("GUILD_SYNC_API_URL is not set")
    if not API_KEY:
        errors.append("GUILD_SYNC_API_KEY is not set")
    if not WOW_SV_PATH:
        errors.append("WOW_SAVED_VARIABLES_PATH is not set")
    elif not os.path.isdir(WOW_SV_PATH):
        errors.append(f"WOW_SAVED_VARIABLES_PATH does not exist: {WOW_SV_PATH}")

    if errors:
        for err in errors:
            logger.error("Config error: %s", err)
        logger.error("Copy .env.example to .env and fill in your values")
        sys.exit(1)


def main():
    """Main entry point."""
    print("=" * 50)
    print("  Guild Sync Companion App")
    print("  Watching for WoW addon exports...")
    print("=" * 50)

    validate_config()

    watch_path = WOW_SV_PATH
    target_file = os.path.join(watch_path, TARGET_FILE)

    logger.info("Watching: %s", watch_path)
    logger.info("Target file: %s", TARGET_FILE)
    logger.info("API endpoint: %s", API_URL)

    # Process existing file on startup (in case we missed an export)
    watcher = SyncWatcher()
    if os.path.exists(target_file):
        logger.info("Found existing SavedVariables file, checking for unuploaded data...")
        watcher._process_file(target_file)
    else:
        logger.info("No existing file found — waiting for first export from WoW addon")

    # Start watching
    observer = Observer()
    observer.schedule(watcher, watch_path, recursive=False)
    observer.start()

    try:
        while True:
            time.sleep(POLL_INTERVAL)
            # Periodic fallback poll — catches any events watchdog missed
            if os.path.exists(target_file):
                logger.debug("Periodic poll: checking %s", TARGET_FILE)
                watcher._process_file(target_file)
    except KeyboardInterrupt:
        logger.info("Shutting down...")
        observer.stop()

    observer.join()
    logger.info("Companion app stopped.")


if __name__ == "__main__":
    main()

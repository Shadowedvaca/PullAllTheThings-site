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
from datetime import datetime, timezone
from pathlib import Path

import httpx
from dotenv import load_dotenv
from watchdog.events import FileSystemEventHandler
from watchdog.observers import Observer

if __package__:
    from .saved_variables import LuaParser
else:
    from saved_variables import LuaParser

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
TARGET_FILE = "GuildSync.lua"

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


class SyncWatcher(FileSystemEventHandler):
    """Watches for changes to the GuildSync SavedVariables file."""

    def __init__(self):
        self.last_upload_time = 0.0
        self.last_export_time = 0

    def _handle_event(self, event):
        if event.is_directory:
            return
        filename = os.path.basename(event.src_path)
        if filename != TARGET_FILE:
            return
        logger.info("Detected %s on %s", event.event_type, TARGET_FILE)
        self._process_file(event.src_path)

    def on_modified(self, event):
        """WoW sometimes modifies in place."""
        self._handle_event(event)

    def on_created(self, event):
        """WoW often does atomic writes: delete old file + create new one."""
        self._handle_event(event)

    def _process_file(self, filepath: str):
        """Parse the SavedVariables file and upload if there's new data."""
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
        url = f"{API_URL}/guild-sync/addon-upload"

        try:
            response = httpx.post(
                url,
                json=payload,
                headers={
                    "X-API-Key": API_KEY,
                    "Content-Type": "application/json",
                },
                timeout=30.0,
            )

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
            logger.error("Upload error: %s", e, exc_info=True)
            return False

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

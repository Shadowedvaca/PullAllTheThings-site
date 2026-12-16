"""Export one saved WoW Forever roster observation as local JSON."""

import argparse
from datetime import datetime, timezone
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from .saved_variables import LuaParser

_DIAGNOSTIC_VERSION = "forever-note-trace"
_ROSTER_SOURCES = {
    "roster event": "roster_event",
    "roster update": "roster_event",
    "client cache": "client_cache",
}
_REGIONS = ("us", "eu", "kr", "tw", "cn")
_RULESETS = ("normal", "pvp", "roleplay", "roleplay-pvp")


def observation_time(export_time):
    if type(export_time) is not int or export_time <= 0:
        raise ValueError("The export has no valid observation time.")
    try:
        observed_at = datetime.fromtimestamp(export_time, timezone.utc)
    except (OverflowError, OSError, ValueError) as exc:
        raise ValueError("The export has no valid observation time.") from exc
    return observed_at.isoformat(timespec="seconds").replace("+00:00", "Z")


def member_note(note, include_member_notes):
    if not include_member_notes:
        return {"status": "withheld"}
    if note == "":
        return {"status": "empty"}
    if isinstance(note, str):
        return {"status": "observed", "value": note}
    return {"status": "unavailable"}


def build_document(data, *, region, ruleset, include_member_notes=False):
    """Convert a known diagnostic snapshot without copying any raw tables."""
    export = data.get("lastExport") if isinstance(data, dict) else None
    if (
        not isinstance(export, dict)
        or export.get("addonVersion") != _DIAGNOSTIC_VERSION
    ):
        raise ValueError("Expected a saved Forever GuildSync diagnostic export.")

    guild_name = export.get("guildName")
    if not isinstance(guild_name, str) or not guild_name.strip():
        raise ValueError("The export has no guild name.")

    roster_source = export.get("rosterSource")
    if not isinstance(roster_source, str) or roster_source not in _ROSTER_SOURCES:
        raise ValueError("The export has no recognized roster source.")

    observed_at = observation_time(export.get("exportTime"))
    if export.get("exportTimeISO") != observed_at:
        raise ValueError("The timestamps in the export disagree.")

    characters = export.get("characters")
    count = export.get("memberCount")
    if type(count) is not int or count != 1:
        raise ValueError("Expected one character from the Forever diagnostic.")
    if not isinstance(characters, list) or len(characters) != count:
        raise ValueError("The export does not identify a unique roster row.")
    character = characters[0]
    name = character.get("name") if isinstance(character, dict) else None
    if not isinstance(name, str) or not name.strip():
        raise ValueError("The roster row has no display name.")

    return {
        "schema_version": 1,
        "game": "wow-forever",
        "region": region,
        "ruleset": ruleset,
        "guild": {"name": guild_name},
        "snapshot": {
            "observed_at": observed_at,
            "source": "guildsync-forever-diagnostic",
            "roster_source": _ROSTER_SOURCES[roster_source],
            "partial": True,
        },
        "characters": [
            {
                "identity": {"display_name": name, "kind": "display_name"},
                "member_note": member_note(character.get("note"), include_member_notes),
            }
        ],
    }


def write_document(output, document, *, replace=False):
    """Publish a complete JSON file and replace only when authorized by the caller."""
    serialized = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    temporary_path = None
    try:
        with NamedTemporaryFile(
            mode="w", encoding="utf-8", newline="\n", dir=output.parent, delete=False
        ) as temporary_file:
            temporary_path = Path(temporary_file.name)
            temporary_file.write(serialized)
        if replace:
            os.replace(temporary_path, output)
        else:
            os.link(temporary_path, output)
    finally:
        if temporary_path is not None:
            temporary_path.unlink(missing_ok=True)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="SavedVariables GuildSync.lua file")
    parser.add_argument("output", type=Path, help="path to a new JSON file")
    parser.add_argument("--region", choices=_REGIONS, required=True)
    parser.add_argument("--ruleset", choices=_RULESETS, required=True)
    parser.add_argument(
        "--include-member-notes",
        action="store_true",
        help="include the visible guild member note in the exported file",
    )
    args = parser.parse_args(argv)

    try:
        data = LuaParser.parse_file(args.source)
    except (ValueError, TypeError, RecursionError):
        parser.error("Could not read a GuildSync SavedVariables table.")
    except OSError as exc:
        parser.error(f"Could not read the input file: {exc.strerror}")

    try:
        document = build_document(
            data,
            region=args.region,
            ruleset=args.ruleset,
            include_member_notes=args.include_member_notes,
        )
        write_document(args.output, document)
    except ValueError as exc:
        parser.error(str(exc))
    except FileExistsError:
        parser.error("The output file already exists. Choose a new output path.")
    except OSError as exc:
        parser.error(f"Could not write the output file: {exc.strerror}")


if __name__ == "__main__":
    main()

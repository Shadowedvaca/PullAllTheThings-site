"""Automatically convert saved Forever roster snapshots to local JSON."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import time

from .export_roster_json import (
    _REGIONS,
    _RULESETS,
    member_note,
    observation_time,
    write_document,
)
from .saved_variables import LuaParser

_ADDON_NAME = "ForeverRosterExport"
_ORIGIN = "forever-roster-export"


def build_snapshot(data, *, guild, region, ruleset, include_member_notes=False):
    export = None
    if isinstance(data, dict):
        exports = data.get("exportsByGuild") or [data.get("lastExport")]
        export = next(
            (
                item
                for item in reversed(exports)
                if isinstance(item, dict) and item.get("guildName") == guild
            ),
            data.get("lastExport"),
        )
    if (
        not isinstance(export, dict)
        or type(export.get("version")) is not int
        or export["version"] != 1
    ):
        raise ValueError("Expected a saved Forever Roster Export snapshot.")
    if export.get("guildName") != guild:
        raise ValueError("The saved snapshot was captured for a different guild.")

    source = export.get("rosterSource")
    reported = export.get("reportedMembers")
    rows = export.get("characters")
    if source != "roster_event":
        raise ValueError("The saved snapshot has no recognized roster source.")
    if (
        type(reported) is not int
        or not isinstance(rows, list)
        or not 0 < len(rows) <= reported
    ):
        raise ValueError("The saved snapshot has an invalid roster count.")

    names = []
    for row in rows:
        name = row.get("name") if isinstance(row, dict) else None
        names.append(name.strip().casefold() if isinstance(name, str) else "")
    counts = Counter(names)
    characters = [
        {
            "identity": {"display_name": row["name"], "kind": "display_name"},
            "member_note": member_note(row.get("note"), include_member_notes),
        }
        for row, name in zip(rows, names)
        if name and counts[name] == 1
    ]
    if not characters:
        raise ValueError("The saved snapshot has no uniquely readable names.")

    return {
        "schema_version": 2,
        "game": "wow-forever",
        "region": region,
        "ruleset": ruleset,
        "guild": {"name": guild},
        "snapshot": {
            "observed_at": observation_time(export.get("exportTime")),
            "source": _ORIGIN,
            "roster_source": source,
            "partial": len(characters) < reported,
            "reported_members": reported,
        },
        "characters": characters,
    }


def update_output(output, document):
    """Replace only this watcher's snapshot and reject an older observation."""
    try:
        with output.open(encoding="utf-8") as current:
            previous = json.load(current)
    except FileNotFoundError:
        write_document(output, document)
        return True

    if not isinstance(previous, dict) or any(
        previous.get(key) != document[key]
        for key in ("schema_version", "game", "region", "ruleset", "guild")
    ):
        raise ValueError("The output path already contains a different export.")
    snapshot = previous.get("snapshot")
    if not isinstance(snapshot, dict) or snapshot.get("source") != _ORIGIN:
        raise ValueError("The output path already contains a different export.")
    old_time = snapshot.get("observed_at")
    if not isinstance(old_time, str):
        raise ValueError("The existing export is missing its observation time.")
    if old_time > document["snapshot"]["observed_at"] or previous == document:
        return False
    write_document(output, document, replace=True)
    return True


def file_stamp(path):
    entry = path.stat()
    return entry.st_ino, entry.st_size, entry.st_mtime_ns


def watch(args):
    last_processed = None
    last_error = None
    while True:
        try:
            stamp = file_stamp(args.source)
            if stamp != last_processed:
                data = LuaParser.parse_file(
                    args.source, table_name="ForeverRosterExportDB"
                )
                if file_stamp(args.source) == stamp:
                    document = build_snapshot(
                        data,
                        guild=args.guild,
                        region=args.region,
                        ruleset=args.ruleset,
                        include_member_notes=args.include_member_notes,
                    )
                    if update_output(args.output, document):
                        print(
                            f"Updated local roster JSON ({len(document['characters'])} rows).",
                            flush=True,
                        )
                    last_processed = stamp
                    last_error = None
        except (OSError, ValueError, TypeError, RecursionError) as exc:
            # Avoid copying source paths, parser contents, or note text into logs.
            error = type(exc).__name__
            if error != last_error:
                print(
                    f"Waiting for a readable Forever snapshot or writable output ({error}).",
                    flush=True,
                )
                last_error = error
        time.sleep(2)


def lock_output(lock_file):
    if os.name == "nt":
        import msvcrt

        msvcrt.locking(lock_file.fileno(), msvcrt.LK_NBLCK, 1)
    else:
        import fcntl

        fcntl.flock(lock_file, fcntl.LOCK_EX | fcntl.LOCK_NB)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "source", type=Path, help="path to ForeverRosterExport.lua in SavedVariables"
    )
    parser.add_argument("output", type=Path, help="path for the latest roster JSON")
    parser.add_argument("--guild", required=True, help="exact in-game guild name")
    parser.add_argument("--region", choices=_REGIONS, required=True)
    parser.add_argument("--ruleset", choices=_RULESETS, required=True)
    parser.add_argument("--include-member-notes", action="store_true")
    args = parser.parse_args(argv)
    if (
        args.source.name != _ADDON_NAME + ".lua"
        or args.output.suffix.lower() != ".json"
    ):
        parser.error(
            "Use the ForeverRosterExport.lua SavedVariables file and a .json destination."
        )
    try:
        lock_path = args.output.with_name(args.output.name + ".lock")
        with lock_path.open("a+b") as lock_file:
            lock_output(lock_file)
            watch(args)
    except KeyboardInterrupt:
        return
    except OSError as exc:
        parser.error(f"Cannot reserve the output for this watcher ({exc.strerror}).")


if __name__ == "__main__":
    main()

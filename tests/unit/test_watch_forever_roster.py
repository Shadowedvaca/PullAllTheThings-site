"""Check the automatic watcher without live game or website dependencies."""

import json
from pathlib import Path
import subprocess
import sys
import time

import pytest

from companion_app.saved_variables import LuaParser
from companion_app.watch_forever_roster import build_snapshot, update_output


def capture(rows, *, reported=None, timestamp=1785600000):
    return {
        "lastExport": {
            "version": 1,
            "guildName": "Example Guild",
            "exportTime": timestamp,
            "rosterSource": "roster_event",
            "reportedMembers": reported if reported is not None else len(rows),
            "characters": rows,
        }
    }


def convert(data, *, include_member_notes=False):
    return build_snapshot(
        data,
        guild="Example Guild",
        region="us",
        ruleset="normal",
        include_member_notes=include_member_notes,
    )


def test_roster_snapshot_withholds_notes_by_default():
    raw = capture(
        [
            {
                "name": "Example One",
                "note": "Member text",
                "officerNote": "Private text",
            },
            {"name": "Example Two"},
        ]
    )
    document = convert(raw)
    assert document["schema_version"] == 2
    assert document["snapshot"]["reported_members"] == 2
    assert not document["snapshot"]["partial"]
    assert [row["member_note"] for row in document["characters"]] == [
        {"status": "withheld"}
    ] * 2
    opt_in = convert(raw, include_member_notes=True)
    assert opt_in["characters"][0]["member_note"] == {
        "status": "observed",
        "value": "Member text",
    }
    assert opt_in["characters"][1]["member_note"] == {"status": "unavailable"}
    assert "Private text" not in json.dumps(opt_in)


def test_ambiguous_and_unreadable_rows_are_partial():
    document = convert(
        capture(
            [
                {"name": "Same Name"},
                {"name": "same name"},
                {"name": "Distinct Name"},
                {},
            ],
            reported=5,
        )
    )
    assert document["snapshot"]["partial"]
    assert [row["identity"]["display_name"] for row in document["characters"]] == [
        "Distinct Name"
    ]


def test_wrong_guild_and_unfinished_file_are_rejected(tmp_path):
    raw = capture([{"name": "Example One"}])
    raw["lastExport"]["guildName"] = "Another Guild"
    with pytest.raises(ValueError, match="different guild"):
        convert(raw)
    source = tmp_path / "ForeverRosterExport.lua"
    source.write_text(
        "ForeverRosterExportDB = {lastExport = { version = 1 }", encoding="utf-8"
    )
    with pytest.raises(ValueError, match="Unterminated table"):
        LuaParser.parse_file(source, table_name="ForeverRosterExportDB")


def test_output_retains_newest_snapshot_and_rejects_foreign_export(tmp_path):
    output = tmp_path / "latest.json"
    latest = convert(capture([{"name": "Current Name"}], timestamp=1785600100))
    older = convert(capture([{"name": "Old Name"}]))
    assert update_output(output, latest)
    assert not update_output(output, latest)
    assert not update_output(output, older)
    assert json.loads(output.read_text(encoding="utf-8")) == latest
    foreign = dict(latest, ruleset="pvp")
    with pytest.raises(ValueError, match="different export"):
        update_output(output, foreign)


def saved_text(name, timestamp):
    return f"""ForeverRosterExportDB = {{
        lastExport = {{
            version = 1, guildName = "Example Guild", exportTime = {timestamp},
            rosterSource = "roster_event", reportedMembers = 1, characters = {{{{name = "{name}"}}}},
        }},
    }}"""


def wait_until_exported(output, name):
    end = time.monotonic() + 12
    while time.monotonic() < end:
        if output.exists():
            document = json.loads(output.read_text(encoding="utf-8"))
            if document["characters"][0]["identity"]["display_name"] == name:
                return document
        time.sleep(0.05)
    pytest.fail(f"Watcher never published {name}")


def test_running_watcher_publishes_new_file_and_replacement(tmp_path):
    source = tmp_path / "ForeverRosterExport.lua"
    output = tmp_path / "latest.json"
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "companion_app.watch_forever_roster",
            str(source),
            str(output),
            "--guild",
            "Example Guild",
            "--region",
            "us",
            "--ruleset",
            "normal",
        ],
        cwd=Path(__file__).resolve().parents[2],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        source.write_text(saved_text("Example One", 1785600000), encoding="utf-8")
        first = wait_until_exported(output, "Example One")
        previous = json.loads(output.read_text(encoding="utf-8"))
        assert first == previous
        replacement = source.with_suffix(".incoming")
        replacement.write_text(saved_text("Example Two", 1785600100), encoding="utf-8")
        replacement.replace(source)
        assert (
            wait_until_exported(output, "Example Two")["snapshot"]["partial"] is False
        )
    finally:
        process.terminate()
        process.wait(timeout=10)


def test_main_keeps_last_good_output_and_retries(monkeypatch, tmp_path, capsys):
    from companion_app import watch_forever_roster as watcher

    source = tmp_path / "ForeverRosterExport.lua"
    output = tmp_path / "latest.json"
    stages = iter(["invalid", "updated", "repeat", "complete"])
    source.write_text(saved_text("First Name", 1785600000), encoding="utf-8")

    def run_stage(_seconds):
        stage = next(stages)
        current = json.loads(output.read_text(encoding="utf-8"))
        if stage == "invalid":
            assert current["characters"][0]["identity"]["display_name"] == "First Name"
            source.write_text("partial SaveVariables file", encoding="utf-8")
        elif stage == "updated":
            assert current["characters"][0]["identity"]["display_name"] == "First Name"
            source.write_text(saved_text("Second Name", 1785600100), encoding="utf-8")
        elif stage == "repeat":
            assert current["characters"][0]["identity"]["display_name"] == "Second Name"
        else:
            assert current["characters"][0]["identity"]["display_name"] == "Second Name"
            raise KeyboardInterrupt

    monkeypatch.setattr(watcher.time, "sleep", run_stage)
    watcher.main(
        [
            str(source),
            str(output),
            "--guild",
            "Example Guild",
            "--region",
            "us",
            "--ruleset",
            "normal",
        ]
    )
    messages = capsys.readouterr().out
    assert messages.count("Updated local roster JSON (1 rows).") == 2
    assert messages.count("Waiting for a readable Forever snapshot") == 1

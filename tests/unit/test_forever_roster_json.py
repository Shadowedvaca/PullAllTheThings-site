"""Regression tests for the local Forever roster JSON export."""

from datetime import datetime, timezone
import json
from pathlib import Path
import subprocess
import sys

import pytest

from companion_app.export_roster_json import build_document
from companion_app.saved_variables import LuaParser


_CAPTURE_TIME = int(datetime(2026, 12, 11, 7, 43, 33, tzinfo=timezone.utc).timestamp())
_CAPTURE = f"""
GuildSyncDB = {{
    lastExport = {{
        addonVersion = "forever-note-trace",
        guildName = "Example Guild",
        rosterSource = "roster event",
        exportTime = {_CAPTURE_TIME},
        exportTimeISO = "2026-12-11T07:43:33Z",
        memberCount = 1,
        characters = {{
            {{
                name = "Sample Member",
                realm = "Member",
                note = "Invite to groupe café",
                officerNote = "private-officer-text",
                accountId = "private-account-value",
            }},
        }},
    }},
    lastTrace = {{debug = "private-debug-value"}},
}}
"""


@pytest.fixture
def saved_capture(tmp_path):
    source = tmp_path / "GuildSync.lua"
    source.write_text(_CAPTURE, encoding="utf-8")
    return source


def run_export(source, output, *flags):
    return subprocess.run(
        [
            sys.executable,
            "-m",
            "companion_app.export_roster_json",
            str(source),
            str(output),
            "--region",
            "us",
            "--ruleset",
            "normal",
            *flags,
        ],
        cwd=Path(__file__).resolve().parents[2],
        capture_output=True,
        text=True,
        check=False,
    )


def test_default_output_matches_documented_example(saved_capture, tmp_path):
    output = tmp_path / "roster.json"
    result = run_export(saved_capture, output)
    assert result.returncode == 0, result.stderr
    example_path = (
        Path(__file__).resolve().parents[2]
        / "companion_app"
        / "roster_snapshot.example.json"
    )
    assert json.loads(output.read_text(encoding="utf-8")) == json.loads(
        example_path.read_text(encoding="utf-8")
    )
    assert saved_capture.read_text(encoding="utf-8") == _CAPTURE


def test_opt_in_includes_only_member_note(saved_capture, tmp_path):
    output = tmp_path / "roster.json"
    result = run_export(saved_capture, output, "--include-member-notes")
    assert result.returncode == 0, result.stderr
    encoded = output.read_text(encoding="utf-8")
    character = json.loads(encoded)["characters"][0]
    assert character["member_note"] == {
        "status": "observed",
        "value": "Invite to groupe café",
    }
    for marker in (
        "officerNote",
        "private-officer-text",
        "private-account-value",
        "private-debug-value",
    ):
        assert marker not in encoded


def test_existing_output_or_source_is_never_replaced(saved_capture, tmp_path):
    output = tmp_path / "roster.json"
    output.write_text("existing output", encoding="utf-8")
    for existing in (output, saved_capture):
        result = run_export(saved_capture, existing)
        assert result.returncode == 2
        assert "already exists" in result.stderr
    assert output.read_text(encoding="utf-8") == "existing output"
    assert saved_capture.read_text(encoding="utf-8") == _CAPTURE
    assert sorted(path.name for path in tmp_path.iterdir()) == [
        "GuildSync.lua",
        "roster.json",
    ]


@pytest.mark.parametrize(
    ("original", "replacement", "message"),
    [
        (
            'addonVersion = "forever-note-trace"',
            'addonVersion = "1.0.0"',
            "diagnostic export",
        ),
        ("memberCount = 1", "memberCount = 2", "Expected one character"),
        ('name = "Sample Member"', 'name = ""', "no display name"),
        (
            'rosterSource = "roster event"',
            'rosterSource = "unknown"',
            "no recognized roster source",
        ),
        ("07:43:33Z", "07:43:34Z", "timestamps in the export disagree"),
        ("GuildSyncDB", "OtherAddonDB", "Could not read"),
    ],
)
def test_rejects_unsupported_or_invalid_snapshot(
    saved_capture, tmp_path, original, replacement, message
):
    saved_capture.write_text(_CAPTURE.replace(original, replacement), encoding="utf-8")
    output = tmp_path / "roster.json"
    result = run_export(saved_capture, output, "--include-member-notes")
    assert result.returncode == 2
    assert message in result.stderr
    assert not output.exists()


@pytest.mark.parametrize(("note", "status"), [("", "empty"), (None, "unavailable")])
def test_note_status_preserves_empty_and_unavailable(saved_capture, note, status):
    data = LuaParser.parse_file(saved_capture)
    data["lastExport"]["characters"][0]["note"] = note
    data["lastExport"]["rosterSource"] = "client cache"
    result = build_document(data, region="us", ruleset="pvp", include_member_notes=True)
    assert result["snapshot"]["roster_source"] == "client_cache"
    assert result["ruleset"] == "pvp"
    assert result["characters"][0]["member_note"] == {"status": status}

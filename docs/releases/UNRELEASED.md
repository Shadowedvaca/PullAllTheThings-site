# Pull All The Things Unreleased

## Highlights

- Export a saved WoW Forever diagnostic snapshot to local JSON for use by other tools. The export keeps guild scope, source, capture time, and the observed display name. Guild member notes require explicit inclusion.

## Fixes/Changes

- Add a standalone companion command, a versioned JSON schema, and a synthetic example for the single-character diagnostic used in #175, part of #174.

## Validation

- Passed 36 focused Windows tests. Python JSON Schema validation and PowerShell parsing confirmed the sample and owner-approved Forever capture. The saved capture was unchanged, and the JSON withheld its member note. Authenticated Blizzard coverage remains under #115.

## Deployment/Migrations

- Local Python companion command. No website runtime, configuration, migration, or deployment change.

## Rollback

- Stop using the local export command or revert its commit. Input SavedVariables, prior exports, and upload configuration stay intact.

## Known Limitations

- The supported diagnostic is partial and carries display names without verified provider IDs. Region and ruleset are supplied by the operator. The dedicated Forever notes upload has a separate format.

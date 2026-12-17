# Pull All The Things Unreleased

## Highlights

- Export a saved WoW Forever diagnostic snapshot to local JSON for use by other tools. The export keeps guild scope, source, capture time, and the observed display name. Guild member notes require explicit inclusion.
- Restore the hosted pull-request recovery rehearsal after the default runner changed its PostgreSQL client version.

## Fixes/Changes

- Add a self-contained Windows setup executable for the Forever addon and sign-in companion. See #181.
- Capture the WoW Forever roster automatically and update the local JSON when WoW saves the roster snapshot. See #179.
- Add a standalone companion command, a versioned JSON schema, and a synthetic example for the single-character diagnostic used in #175, part of #174.
- Run pull-request validation on Ubuntu 24.04 and require PostgreSQL 16 `pg_dump` and `pg_restore` for the PostgreSQL 16 database service. See #177.

## Validation

- Passed 48 focused Python tests and a Windows end-to-end setup, automatic JSON, repair, and removal check in an isolated installation.
- Lua 5.1 roster-event tests and 42 focused Python tests passed, covering automatic startup, atomic replacement, partial data, and note privacy. Both JSON schema versions validated.
- Passed 36 focused Windows tests. Python JSON Schema validation and PowerShell parsing confirmed the synthetic sample and two owner-approved Forever captures. The in-game files were unchanged and the saved JSON withheld the member notes. The Blizzard comparison in #115 confirmed that the guild member note was unavailable through the checked endpoints and that one roster-visible character lacked a profile.
- Workflow YAML and Bash syntax passed locally. The guard accepted PostgreSQL 16.16 tools and rejected a simulated PostgreSQL 18 client. [Hosted recovery and quality checks](https://github.com/Shadowedvaca/PullAllTheThings-site/actions/runs/49378170028) passed, and the [automatic Test deployment](https://github.com/Shadowedvaca/PullAllTheThings-site/actions/runs/49415184998) verified the merge commit and Alembic head `0188`.

## Deployment/Migrations

- The Windows setup executable installs the local addon and desktop watcher for the current user.
- Install the Forever Roster Export addon and configure a local watcher at desktop sign-in.
- Local Python companion command, pull-request validation workflow, and documentation. No application runtime configuration or database migration change.

## Rollback

- Run the Windows setup executable and choose Remove to keep the saved roster files and stop automatic startup.
- Disable Forever Roster Export and stop its desktop watcher to roll back automatic capture.
- Stop using the local export command or revert its commit. Existing SavedVariables and exported files remain available.
- Revert the workflow and testing-profile change if needed. The previous runner setup can fail while restoring to PostgreSQL 16.

## Known Limitations

- The automatic exporter waits for WoW to write SavedVariables on logout, exit, or UI reload. Rows with ambiguous display names produce a partial snapshot.
- The supported diagnostic is partial and carries display names without verified provider IDs. Region and ruleset are supplied by the operator. The dedicated Forever notes upload has a separate format.
- The recovery check depends on the Ubuntu 24.04 runner providing PostgreSQL 16 client binaries.

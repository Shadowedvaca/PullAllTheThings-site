# Pull All The Things Unreleased

## Highlights

- Restore the hosted pull-request recovery rehearsal after the default runner changed its PostgreSQL client version.

## Fixes/Changes

- Run pull-request validation on Ubuntu 24.04 and require PostgreSQL 16 `pg_dump` and `pg_restore` for the PostgreSQL 16 database service. See #177.

## Validation

- Workflow YAML and Bash syntax passed locally. The guard accepted PostgreSQL 16.16 tools and rejected a simulated PostgreSQL 18 client. The exact hosted run supplies recovery and required quality evidence.

## Deployment/Migrations

- Pull-request validation workflow and documentation only. No runtime configuration or database migration change.

## Rollback

- Revert the workflow and testing-profile change if needed. The previous runner setup can fail while restoring to PostgreSQL 16.

## Known Limitations

- The recovery check depends on the Ubuntu 24.04 runner providing PostgreSQL 16 client binaries.

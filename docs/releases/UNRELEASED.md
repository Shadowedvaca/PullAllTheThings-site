# Pull All The Things Unreleased

## Highlights

- Prepare the scoped upload of readable public guild notes from WoW Forever.

## Fixes/Changes

- Match uploads to the configured guild and verified character identity.
- Preserve files that occupy the Windows addon's installation path when repairing setup.

## Validation

- Check database upgrades from the existing Retail and Forever notes revisions.
- Verify a completed import receipt and the stored note from a saved client export.

## Deployment/Migrations

- Join both database histories at one Alembic head.
- Enable uploads with the configured guild's scoped credential.

## Rollback

- Retain the source SavedVariables and local roster export when disabling uploads.
- Preserve guild note import evidence before any schema downgrade.

## Known Limitations

- The importer updates public notes for verified guild memberships. Guild provisioning and officer notes are outside this scope.

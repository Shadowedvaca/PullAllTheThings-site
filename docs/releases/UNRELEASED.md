# Pull All The Things Unreleased

## Highlights

- Prepare the scoped upload of readable public guild notes from WoW Forever.

## Fixes/Changes

- Persist every readable public note by configured guild and exact game character ID, including unlinked characters.
- Retry the automatic Forever notes capture when guild information arrives after login.
- Verify upload HTTPS with the Windows certificate store and hostname checks.
- Pair each Windows installation with a revocable website upload credential.
- Provide an HTTPS upload gateway with request limits and a dedicated
  application disable switch.
- Preserve files that occupy the Windows addon's installation path when repairing setup.

## Validation

- Check database upgrades from the existing Retail and Forever notes revisions.
- Verify a completed import receipt and the stored note from a saved client export.

## Deployment/Migrations

- Join both database histories, then add upload installations and their
  receipt attribution and durable guild-wide note observations.
- Configure the dedicated Nginx endpoint and its HTTPS hostname before
  enabling uploads. See the deployment runbook.

## Rollback

- Retain the source SavedVariables and local roster export when disabling uploads.
- Preserve guild note import evidence before any schema downgrade.

## Known Limitations

- Observations can be captured before website identity links exist. The membership projection requires verified identity, and officer notes remain outside the upload scope.

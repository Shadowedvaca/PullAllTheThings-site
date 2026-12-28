# Pull All The Things Unreleased

## Highlights

- Pair Retail and Forever for public guild-note uploads with one Windows installer.

## Fixes/Changes

- Persist every readable public note by configured guild and exact game character ID, including unlinked characters.
- Retry the automatic Forever notes capture when guild information arrives after login.
- Verify upload HTTPS with the Windows certificate store and hostname checks.
- Give each newly generated pairing code 24 hours for first-time use, then issue
  a revocable credential for website uploads.
- Manage one current upload key per player per guild directly in Player Manager. Generate
  a pairing code by selecting the guild. Review activity, history, and captured
  notes below the three columns. The standalone Data Quality uploads page is
  retired, and existing paired keys are preserved.
- Provide HTTPS upload gateways with request limits and a dedicated application
  disable switch. The exact Development upload route uses pairing credentials.
  The Development portal retains its existing sign-in.
- Preserve files that occupy the Windows addon's installation path when repairing setup.

## Validation

- Check database upgrades from the existing Retail and Forever notes revisions.
- Verify a completed import receipt and the stored note from a saved client export.
- Verify Guild Leader authorization, player assignment, revocation, historical
  compatibility, and the Player Manager browser journey.

## Deployment/Migrations

- Join both database histories, then add upload installations and their
  receipt attribution, durable guild-wide note observations, player assignment,
  and installation audit events. Add home-realm identity for paired Retail guilds.
- Configure the dedicated Nginx endpoint and its HTTPS hostname before
  enabling uploads. See the deployment runbook.

## Rollback

- Retain the source SavedVariables and local roster export when disabling uploads.
- Preserve guild note import evidence before any schema downgrade.

## Known Limitations

- Observations can be captured before website identity links exist. The membership projection requires verified identity, and officer notes remain outside the upload scope.

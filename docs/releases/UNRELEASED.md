# Pull All The Things Unreleased

## Highlights

- Pair Retail and Forever for public guild-note uploads with one Windows installer.

## Fixes/Changes

- Persist every readable public note by configured guild and exact game character ID, including unlinked characters.
- Retry the automatic Forever notes capture when guild information arrives after login.
- Preserve Retail character links and name history when Battle.net returns a new name
  or realm for a known character ID. Skip and log conflicting identities.
- Mark historical public guild-note fields deprecated in project metadata.
- Add scoped storage for Blizzard character name parts and IDs, observed guild
  ranks, and verified Battle.net ownership.
- Import complete configured Retail and Forever rosters directly from Blizzard,
  show observed ranks and unresolved ownership in Player Manager, and verify
  player links against the connected Battle.net account.
- Hold incomplete snapshots and disputed ownership without changing website
  or Discord roles.
- Verify upload HTTPS with the Windows certificate store and hostname checks.
- Give each newly generated pairing code 24 hours for first-time use, then issue
  a revocable credential for website uploads.
- Give each player one pairing code for the guilds selected in Player Manager.
  Setup fetches guild names, regions, rulesets and Retail realms during installation.
  A single WoW account and environment apply to the Retail and Forever folders.
- Show guild-specific receipts in the existing activity panel. Keep previously
  paired single-guild devices usable during the upgrade.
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
  and installation audit events. Add home-realm identity for paired Retail guilds
  and grant one installation access to its selected guilds.
- Apply `scoped_blizzard_identity` to prepare Retail and Forever roster and
  ownership sync. Existing guild notes and Retail links are retained.
- Apply scoped_ownership_conflicts to retain disputes for officer review.
- Configure the dedicated Nginx endpoint and its HTTPS hostname before
  enabling uploads. See the deployment runbook.

## Rollback

- Retain the source SavedVariables and local roster export when disabling uploads.
- Preserve guild note import evidence before any schema downgrade. Use the
  verified rollout backup if database rollback is required after shared keys
  have been issued. The migration does not discard those grants.

## Known Limitations

- Observations can be captured before website identity links exist. The membership projection requires verified identity, and officer notes remain outside the upload scope.

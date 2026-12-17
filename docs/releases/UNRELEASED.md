# Pull All The Things Unreleased

## Highlights

- Document the rank path from WoW through the website to Discord and make
  discrepancies across every configured rank under Role Mismatch in Data Quality (#51).
- Export WoW Forever roster snapshots as local JSON. The automatic addon and
  Windows companion capture during play and publish when WoW saves the roster.
- Restore the hosted pull-request recovery rehearsal with PostgreSQL 16 tools.

## Fixes/Changes

- Record verified Retail character observations separately from effective
  website ranks (#168). A fresh, complete roster can update routine ranks.
  Stale, incomplete, ambiguous, and privileged changes hold for review.
- Show character ranks, guild and source evidence, effective and expected
  ranks, and observed Discord roles in the Role Mismatch card. Officers can record
  decisions and see their Audit Log history (#169).
- Compare current WoW and Discord ranks in scheduled report-only reconciliation.
  The verified role-swap path covers Initiate, Member, Veteran, and Officer.
  Initial role assignment, Guild Leader transitions, ambiguous states, and
  privileged website changes require review (#166).
- Remove the legacy scheduled, generic mitigation, and onboarding Discord rank
  writers. Onboarding continues to prepare website invitations.
- Provide the Windows installer, automatic local roster watcher, and manual
  diagnostic converter with documented JSON schemas and examples (#175, #179,
  #181). Member notes require explicit opt-in.
- Pin PR recovery to PostgreSQL 16 clients and compare the verified backup
  manifest with the candidate application's Alembic head (#177, #168).

## Validation

- The investigation traced current rank sources and writers against scoped
  read-only evidence. Its exact historical Discord actor remains unverified
  (#165).
- Earlier rank checkpoints verified fresh and stale observations, linked alts,
  all-rank review, routine and Officer promotions and demotions, and retry and
  partial-failure behavior. The earlier cumulative Development SHA had five
  Chromium journeys and isolated PostgreSQL 16 validation. The parent and
  cumulative PR record current candidate evidence.
- The Windows installer passed isolated install, automatic JSON, repair, and
  removal checks. The owner walkthrough exported all 222 members in a complete
  snapshot with notes withheld. The companion started at Windows sign-in.
- The prior exact PostgreSQL client fix passed hosted recovery and the automatic
  Test deployment on `main` at Alembic head `0188`.

## Deployment/Migrations

- Migration `0189` adds nullable rank observation, website decision, and
  provenance fields. Existing character rows receive no automatic backfill.
- Rank reviews use the existing player action log. Scheduled Discord jobs
  produce reports during the reconciliation pause.
- The exporter runs locally in WoW Forever and Windows.

## Rollback

- Follow the approved application rollback procedure. The migration fields
  support the previous application. Preserve stored rank evidence before any
  schema downgrade, which would discard it. Retain the scheduled Discord
  reconciliation pause.
- Run the Windows setup executable and choose Remove to stop the local watcher
  and retain roster JSON and SavedVariables.

## Known Limitations

- The recorded historical evidence cannot establish the identity of the last
  Discord writer for the original incident. Configurable Forever and Retail
  guild precedence is tracked in #170.
- The automatic exporter waits for WoW to write SavedVariables and marks
  snapshots partial when roster rows cannot be uniquely identified. The manual
  diagnostic format represents one character.
- Hosted recovery depends on Ubuntu 24.04 providing PostgreSQL 16 client tools.

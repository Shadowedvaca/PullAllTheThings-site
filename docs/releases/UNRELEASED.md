# Pull All The Things Unreleased

## Highlights

- Documented how to trace a guild rank from the WoW roster through the website
  and into Discord during the scheduled reconciliation pause (#51, #165).

## Fixes/Changes

- Recorded current rank writers, the distinction between observations and
  effective access, and the proposed authority and freshness rules for review.
- Pinned the pull-request recovery rehearsal to PostgreSQL 16 client tools
  matching its database service after the hosted runner changed.
- Retail imports now record verified character rank observations separately
  from website rank decisions and update routine website ranks from a fresh
  roster (#168). Unverified observations and privileged changes hold for review.
- Added Rank Review and Audit Log history for discrepancies across every rank
  (#169), including tracked Discord roles, linked characters, and review
  outcomes. Documented that verified in-game Officer promotions are eligible
  for the #166 Discord reconciliation policy. Generic corrections remain paused.
- The synthetic recovery check verifies its backup manifest against the
  application image’s Alembic head for the candidate under test.

- Added report-only Discord reconciliation and a verified role swap for
  Initiate, Member, Veteran, and Officer (#166). Removed legacy Discord rank
  writers that could use stale data. Onboarding still prepares website
  invitations. Officers review initial Discord rank assignments and privileged
  website ranks reached through Data Quality orphan repair or Player Manager links.

## Validation

- Traced the current source and compared it with scoped, read-only production
  rank and audit evidence. The focused scheduler, ingestion, integrity, and
  Discord tests passed (78 tests against isolated PostgreSQL 16). Hosted quality
  and deployment evidence are tracked on #165 and the cumulative pull request.
- For #168, 58 focused synthetic provider, PostgreSQL and authorization tests
  passed locally, including discrepancy evidence across all five configured
  fixture ranks. Three Chromium journeys passed. Migration 0189 upgraded,
  downgraded to 0188, and re-upgraded on isolated PostgreSQL 16.
- For #169, 64 focused audit and rank tests passed on isolated PostgreSQL 16.
  Four Chromium journeys passed, including review of a routine discrepancy
  and recording a decision without a role change.
- For #166, the report-only comparison precedes simulated writes against
  isolated PostgreSQL 16 and a controlled Discord client. Evidence includes
  routine and Officer role exchanges, stale and conflicting inputs, unrelated
  roles, retries, partial failures, and an unknown result in Audit Log.

## Deployment/Migrations

- #165 changes documentation and pull-request validation.
- #168 adds nullable rank provenance and decision fields in migration 0189.
  Existing rows receive no automatic backfill. Scheduled Discord rank
  reconciliation remains paused.
- #169 uses the existing player action log for review records. It adds no schema
  or provider configuration changes.

- #166 requires no migration or new configuration. Reconciliation uses the
  existing guild and rank role mappings, and scheduled jobs run report-only.

## Rollback

- Revert the applicable code or documentation through the documented rollback
  process. The additive fields are compatible with the prior application.
  A schema downgrade discards stored rank evidence, so preserve it before a
  downgrade. Retain the scheduled Discord reconciliation pause.

## Known Limitations

- The retained snapshot cannot establish who last changed the Discord role or
  verify the reported in-game ranks independently. The rank ingestion and
  reconciliation changes use verified observations. The complete configurable
  Forever and Retail flow is tracked in #170.

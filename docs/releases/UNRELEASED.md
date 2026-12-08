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
- The synthetic recovery check verifies its backup manifest against the
  application image’s Alembic head for the candidate under test.

## Validation

- Traced the current source and compared it with scoped, read-only production
  rank and audit evidence. The focused scheduler, ingestion, integrity, and
  Discord tests passed (78 tests against isolated PostgreSQL 16). Hosted quality
  and deployment evidence are tracked on #165 and the cumulative pull request.
- For #168, 58 focused synthetic provider, PostgreSQL and authorization tests
  passed locally, including discrepancy evidence across all five configured
  fixture ranks. Three Chromium journeys passed. Migration 0189 upgraded,
  downgraded to 0188, and re-upgraded on isolated PostgreSQL 16.

## Deployment/Migrations

- #165 changes documentation and pull-request validation.
- #168 adds nullable rank provenance and decision fields in migration 0189.
  Existing rows receive no automatic backfill. Scheduled Discord rank
  reconciliation remains paused.

## Rollback

- Revert the applicable code or documentation through the documented rollback
  process. The additive fields are compatible with the prior application.
  A schema downgrade discards stored rank evidence, so preserve it before a
  downgrade. Retain the scheduled Discord reconciliation pause.

## Known Limitations

- The retained snapshot cannot establish who last changed the Discord role or
  verify the reported in-game ranks independently. The rank ingestion and
  reconciliation changes are tracked in later children of #51.

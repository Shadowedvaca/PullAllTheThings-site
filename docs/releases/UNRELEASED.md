# Pull All The Things Unreleased

## Highlights

- Documented how to trace a guild rank from the WoW roster through the website
  and into Discord during the scheduled reconciliation pause (#51, #165).

## Fixes/Changes

- Recorded current rank writers, the distinction between observations and
  effective access, and the proposed authority and freshness rules for review.

## Validation

- Traced the current source and compared it with scoped, read-only production
  rank and audit evidence. The focused scheduler, ingestion, integrity, and
  Discord tests passed (78 tests against isolated PostgreSQL 16). Hosted quality
  and deployment evidence are tracked on #165 and the cumulative pull request.

## Deployment/Migrations

- Documentation only for #165. No migration or configuration change.

## Rollback

- Revert the documentation changes if needed. Retain the scheduled rank
  reconciliation pause while the incident remains open.

## Known Limitations

- The retained snapshot cannot establish who last changed the Discord role or
  verify the reported in-game ranks independently. The rank ingestion and
  reconciliation changes are tracked in later children of #51.

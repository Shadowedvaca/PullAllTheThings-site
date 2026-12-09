# Pull All The Things Unreleased

## Highlights

- Added a guild-scoped Forever public notes feed with a dedicated companion
  profile and completed-import evidence. This slice supports the notes work
  tracked by #116 and #120.

## Fixes/Changes

- The Forever addon requests roster data from its manual command and can
  export publicly readable notes from the client cache when an event is
  unavailable. The export records its roster source and each character key.
- The website accepts note updates only for verified, active memberships
  in the configured Forever guild. It holds unmatched characters, older
  exports, and conflicting values with the same timestamp.
- The companion records and archives a matching completed website result.
  The Retail addon contract and legacy character records keep their
  existing behavior.

## Validation

- Isolated validation covers same-named Retail and Forever characters, wrong
  guild credentials, unverified and removed characters, stale exports,
  retries, and the companion completion contract.
- The Lua contract tests exercise the manual closed-window request and
  cache fallback in a controlled runtime.

## Deployment/Migrations

- `forever_notes_scope` adds the scoped identity, membership, and import
  evidence tables. Guild-specific configuration and verified membership
  records are required to enable the feed.

## Rollback

- Disable the guild's notes credential or revert the scoped application
  changes through the normal rollback process. A schema downgrade discards
  the scoped tables, so preserve their data before an approved downgrade.

## Known Limitations

- This slice covers public notes and completion evidence. Generalized guild
  setup, full roster authority, player linking, and rank or Discord automation
  use their existing follow-up issues.

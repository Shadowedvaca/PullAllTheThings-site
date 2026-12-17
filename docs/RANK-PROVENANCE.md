# Guild rank provenance

This reference records the approved #165 Retail rank rules and the #168,
#169, and #166 implementation. Use [Role Mismatch in Data Quality](OPERATIONS.md#reviewing-rank-discrepancies)
for discrepancies across all ranks. Scheduled Discord role reconciliation
runs in report-only mode under #51.

## Current rank paths

| Path | Current behavior and evidence |
| --- | --- |
| Blizzard roster import | Records character membership, raw and mapped rank, source guild, observation time, and import time. It uses a unique configured mapping across `common.guild_ranks.wow_rank_index` and `common.rank_wow_mapping`. Missing or conflicting mappings leave the character's mapped rank unknown and hold the website decision. |
| GuildSync and companion upload | The addon exports the rank and export time. The watcher sends rank fields but omits the export time. The API returns the received count before asynchronous processing finishes. The database import matches rows by character name and updates notes and the processing timestamp. |
| Scheduled Discord import and member events | Update observed Discord role and presence fields. The scheduled Blizzard and Discord paths report proposed swaps and held counts without role writes. The separate `sync_discord_roles()` implementation can copy Discord rank to the website. The current repository has no production caller for it. |
| Data Quality | Rank Review compares recorded character, website, and Discord ranks and retains held decisions and failures. Historical role mismatch alerts remain visible. Rank mismatches are reviewed through the dedicated screen during the pause. |
| Player Manager, matching, and setup | Linking or transferring a character can recalculate website rank using stored character ranks or tracked Discord state. Identity matching and orphan mitigation can initialize ranks on player creation. Explicit admin rank overrides and first-run provisioning are separate rank writers. |
| Onboarding | Commands, conversations, and deadline jobs prepare website invites without assigning a Discord role. An officer reviews initial assignments in Discord. |

## Approved rank authority and freshness

1. Use an accepted, complete in-game roster observation from the configured
   guild. Track its source, guild, verified character identity, observation
   time, import time, raw rank, and mapping. A successful upload receipt or
   provider job status alone cannot establish freshness or completeness.
2. For the current Retail repair, choose the highest mapped rank level across
   eligible linked characters in Retail. A character is eligible only with a
   verified link, current membership, a usable mapping, and a rank from the
   current accepted roster. A genuine rank difference between eligible
   characters is audit evidence for each character whose rank differs from the
   resolved person rank. #170 owns configurable guild precedence, with
   Forever PvE first and Retail second after confirmed absence in Forever PvE.
3. Use the latest accepted, complete roster in the current expected refresh
   cycle. Hold when a refresh is overdue, failed, or incomplete, or when
   identities or observations conflict. Confirm absence only from an accepted
   complete roster for the correct guild. Keep older and duplicate observations
   from replacing current evidence. Use GuildSync rank fields for corroboration
   until source time, guild, identity, and completeness can be verified at
   ingestion.
4. With verified absence from every applicable WoW guild, use the highest
   mapped Discord rank already held for continuity. An unresolved WoW source
   requires review. Preserve explicit website rank overrides and keep
   privileged website changes for authorized human review. Discord uses the
   resolved rank as its target and preserves unrelated roles. Its managed
   correction set includes verified Officer promotions under the
   [#166 policy](OPERATIONS.md#reviewing-rank-discrepancies). Officers apply
   in-game corrections in WoW.

## Retail import evidence

- `sync_log` records the guild, observation time, acceptance status, and hold
  reason for each evaluated roster. The importer expects a complete roster
  response with stable, unique character identities. An empty or malformed
  roster, incompatible identity, or older observation holds the import before
  character membership or website permissions change. The freshness window is
  the six-hour Retail refresh interval. Failed profile enrichment preserves the
  roster's observations and cannot imply absence.
- `wow_characters.wow_rank_observation` records the accepted source rank.
  `players.wow_rank_decision` records the winning character, proposed and
  effective website ranks, and why the website rank changed or was held.
  These fields are populated by the next accepted observation. Legacy rows
  start without provenance.
- Compare observed and expected ranks across every configured rank. Include
  each linked character whose observed rank differs from the person’s resolved
  rank, and discrepancies between the expected rank, effective website rank,
  and observed Discord roles. Apply the access policy for each system while
  retaining discrepancies from every rank in the audit and tests.
- The importer uses Battle.net ownership or an officer-confirmed link.
  A fresh routine website rank change revokes existing sessions so the next
  login starts with current permissions. Officers' explicit rank changes are
  recorded as manual overrides unless another source is specified.
  Officer-level website changes and explicit overrides hold for review.
  After verified absence, a currently observed mapped Discord flag can supply
  a continuity recommendation while website
  access is preserved. GuildSync remains a notes import until its rank
  provenance can be verified, and this importer makes no Discord role changes.

## Discord reconciliation evidence

- The report-only pass rechecks the accepted snapshot, current links, raw rank
  mapping, and the tracked role from the configured Discord server. The sync
  logs contain aggregate outcomes. Data Quality shows the underlying discrepancy.
- The correction path requires the existing role and proposed role to be
  uniquely mapped by ID, assignable by the bot, and part of the approved
  Initiate, Member, Veteran, and Officer set. The path fetches the member
  before writing and verifies the result with a fresh read. It modifies only
  the two rank roles and retains unrelated roles.
- A partial response includes the roles subsequently observed, or marks the
  outcome unknown when verification fails. Two tracked roles require officer
  review. A fresh read of a member already holding the target makes a repeat
  attempt a no-op. The bot records attempted changes in Audit Log → Rank
  Reviews. Scheduled workflows only run the report.
- The removed generic Data Quality correction and former scheduler writer
  cannot change roles. The separate Discord-to-website helper remains
  uncalled. Data Quality orphan repair and Player Manager links preserve
  ordinary website provisioning and hold privileged changes for separate
  review. These paths do not provide WoW evidence for a Discord change.
- This delivery uses the configured Retail source. #170 verifies the complete
  cross-guild selection and fallback using configured Forever and Retail
  rosters.

## Incident evidence boundaries

An existing audit finding records a historical mismatch between stored WoW
Member and observed Discord Officer. The latest inspected production snapshot
shows Officer on the website and in the Discord observation, with recent
Blizzard imports of linked characters mapped to Officer or left unmapped. The
addon path never persisted character rank. The stored snapshot cannot verify
the raw current in-game ranks or identify who changed the Discord role. Rank
index 5 was missing from both production mappings and was reported in Blizzard
import logs. The retained logs lack a character attribution for those warnings.

To attribute a discrepancy, correlate a timestamped in-game roster excerpt,
the raw index and mapping, the relevant completed import, and the Discord audit
event covering the role change. If an addon export is involved, compare its
export time and companion upload receipt separately. Keep account and character
identifiers, officer notes, and credentials out of shared evidence. Use
synthetic data for tests and leave scheduled reconciliation paused until the
reviewed rules and end-to-end evidence authorize restoration.

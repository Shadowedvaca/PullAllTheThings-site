# Guild rank provenance

This reference records the Retail rank investigation for #165 and the decision
rules for review before #168, #169, and #166. Scheduled rank reconciliation
remains paused under #51.

## Current rank paths

| Path | Current behavior and evidence |
| --- | --- |
| Blizzard roster import | Writes character membership, mapped rank, and `blizzard_last_sync`. The roster supplies the raw index. Persistence reads `common.guild_ranks.wow_rank_index`, while the separate lookup in `common.rank_wow_mapping` supplies display names. A missing persistence mapping leaves the stored rank unknown. |
| GuildSync and companion upload | The addon exports the rank and export time. The watcher sends rank fields but omits the export time. The API returns the received count before asynchronous processing finishes. The database import matches rows by character name and updates notes and the processing timestamp. |
| Scheduled Discord import and member events | Update observed Discord role and presence fields. The scheduled Blizzard and Discord paths still run mismatch reporting. The separate `sync_discord_roles()` implementation can copy Discord rank to the website. The current repository has no production caller for it. |
| Data Quality | Mismatch detection uses the highest ranked linked character without a removal timestamp. Its selection omits a current membership or freshness check. The manual correction can apply the target stored on an existing issue to Discord. Officers should verify current evidence and the final roles after a correction. |
| Player Manager, matching, and setup | Linking or transferring a character can recalculate website rank using stored character ranks or tracked Discord state. Identity matching and orphan mitigation can initialize ranks on player creation. Explicit admin rank overrides and first-run provisioning are separate rank writers. |
| Onboarding | Provisioning can assign a Discord role based on a linked character rank. The onboarding deadline job and command or conversation flows can still reach provisioning during the scheduler pause. |

## Rank authority and freshness for review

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
   privileged changes and unresolved cases for authorized human review.
   Discord reconciliation uses the resolved rank as its target and preserves
   unrelated roles. Officers apply in-game corrections in WoW.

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

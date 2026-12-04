# 0034. Spark streaming checkpoints are kept without an age rule

- Status: Accepted. Decided by John, Dec 4, 2026. It changes the "Spark checkpoints after 7 days" part of requirement PR-20 and of trip-planner FR-59 and ADR 0016; the rest of [ADR-0019](0019-raw-data-immutable-and-storage-rules.md) stands.
- Date: Dec 4, 2026.

## Context

PR-20 put Spark checkpoints with temporary files: the lake's rule `spark-checkpoints` deleted every object under `checkpoints/` 7 days after it was written. That fits a one-off job's checkpoint, not a stream's. The orbit update stream (trip-planner C14) runs one batch a night and reads its whole checkpoint each time it starts: the offsets it has read, the batches it has committed and its saved state.

The live stream started its `v2` checkpoint on Nov 18, 2026. The rule deleted the first night's files at 00:00 UTC on Nov 26 and more each night after. From Nov 27, `find_changed_satellites` failed every night (incidents INC-2026-11-27-01 to INC-2026-12-04-01), and by Dec 4 only 3 checkpoint files were left. The site was not affected, because the task runs after the trail publish. `orbit_changed_satellite` has no rows for Nov 27 to Dec 4.

## Decision

1. No age rule covers `checkpoints/` in any bucket. A Terraform test fails if a live lake rule expires objects under the stream's checkpoint folder.
2. Spark keeps its checkpoint small itself: it keeps the last 100 batches (`spark.sql.streaming.minBatchesToRetain`, default) and removes older ones. The bucket's `old-versions` rule removes those deleted copies after 30 days.
3. The stream starts again in a new folder, `.../<env>/v3/`, because Spark cannot resume the damaged `v2`. The first night reads what the topic still holds (7 days); the MERGE writes only epochs later than the stored ones, so no row is written twice (AC-1B.2).
4. Dev keeps its 14-day rule on all data, checkpoints included: dev data is meant to be thrown away.

## Alternatives considered

- Narrow the rule to a temporary folder instead of removing it: the same result, with a rule nothing writes to today.
- Restore `v2` by removing the delete markers (the old versions are kept 30 days): rejected; it writes to the live lake by hand and Spark would still face a gap between its saved state and the topic.

## Consequences

- Measured on `v2` (Nov 19 to 26, 2026): about 0.5 MB written a night. With 100 batches kept and 30 days of deleted copies, the folder levels off at about 65 MB, about $0.0015 a month.
- The old `.../live/` folder and the rest of `v2` are no longer removed by age. Together they are under 1 MB; the clean-up work (C24) removes them.
- `docs/Build_Plan_Decisions.docx` still says Spark checkpoints are deleted after 7 days.
- Contract `orbit_update_stream` 0.2.2 (approved by John, Dec 4, 2026) has the v3 path.
- Links: [ADR-0019](0019-raw-data-immutable-and-storage-rules.md); [requirements PR-20](../requirements.md); [operations](../operations.md).

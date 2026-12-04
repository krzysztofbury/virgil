# 0020: Migration 016 seeds the CrossFit movements with an explicit metric

## Context

`EXERCISE_LIBRARY` (`app/exercise_library.py`) is seeded by migration 009,
before the `metric` column exists. Migration 011 then derives `metric` for
every row it finds, and a row it cannot classify becomes `reps`. The CrossFit
movements the WOD parser matches against include cardio and timed movements;
seeded through 009, they would silently become `reps` on every fresh database.

## Decision

- `CROSSFIT_MOVEMENTS` is a separate list, not part of `EXERCISE_LIBRARY`.
- Migration 016 seeds it and writes each row's `metric` explicitly. It reads
  each field by direct indexing, not `.get()`, so a movement added without a
  metric fails the migration loudly instead of defaulting to `reps`.
- 016 inserts these rows with `builtin = 0`: the vocabulary is the user's to
  curate (add, rename, delete), whereas `validate_library_write` in
  `app/library_validation.py` limits a builtin row to being archived.

## Consequences

- A movement added to `CROSSFIT_MOVEMENTS` after 016 shipped reaches existing
  databases only through a new migration (as 021 did for Air Squat).
- A metric mistake shows as a migration failure, not as mistyped history.

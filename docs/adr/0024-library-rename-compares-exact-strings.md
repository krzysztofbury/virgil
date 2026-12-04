# 0024: A library rename is detected by exact string comparison

## Context

Three questions about a movement's name are answered in different places:

- "Is this edit a rename at all?" in `validate_library_write`
  (`app/library_validation.py`);
- "Is this the same movement?" in `_name_taken` and
  `_training_history_exists_for`, which are Unicode-aware;
- "Which training row does this WOD mention?" in `resolve_movement()`
  (`app/services/wod_movements.py`), which matches `training_exercises` by
  name with SQLite's ASCII-only `lower()`.

A review on 2026-07-31 found that the first check used Python's Unicode-aware
`str.lower()`. Capitalising a Polish letter ("ćwiczenie na łydki" to
"Ćwiczenie na łydki") then passed as "not a rename", skipped the collision and
history checks, and still wrote the new spelling. SQLite's `lower()` does not
fold that pair, so the next WOD with the new spelling missed the existing
`training_exercises` row and created a second one, splitting the movement's
Personal Best and volume history across two ids. This was reproduced end to end.

## Decision

- The rename trigger is an exact string comparison: any change counts as a
  rename. It must be at least as loose as the loosest comparison downstream.
  The checks after it decide whether the database treats it as a different
  movement.
- A rename is refused while `training_exercises` still holds history under the
  old name, since `resolve_movement()` would create a second row for the new
  name and split that history.

## Consequences

- A case-only change to a movement with logged history is refused rather than
  silently forking it.

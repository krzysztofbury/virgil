# 0031: The training schedule form validates before writing

## Context

Settings > Configuration saves the training days and the weekly swim target
with two `set_setting` calls. Each call commits on its own (`app/db.py`), so
there is no transaction to roll back. The page sends one checkbox per day; an
older form sent a comma list in `training_days`. Before this decision an
unparseable swim target silently became 0 and reported success, dropping
swimming from the plan on a typo, and a guard built on `str.isdigit()` turned
some inputs into a 500.

## Decision

- Both fields are validated before either is written; a half-valid submission
  is refused before the first write, not repaired after it.
- The checkbox list and the older comma list are read the same way.
- Days that parse to nothing are refused rather than stored as "no training
  days", which would tell the planner the week has no schedule. A blank field
  is the one exception: an explicit "no fixed days", rendered as such.
- The swim target follows the same policy. Blank or absent means 0, the
  documented way to drop swimming. The value is parsed with `int()` in a
  try/except, not `str.isdigit()`, which is true for `²` and for digit
  strings past CPython's int-conversion limit that `int()` rejects; both
  raw values are length-bounded with `truncate()`.
- `parse_swim_per_week` in `app/services/training_schedule.py` keeps its own
  clamp for the read path, which must cope with whatever is already stored.
  It is unreachable from this form, not redundant.

## Consequences

- A typo answers with an error instead of quietly changing the plan.
- A new field on this form is validated with the others before the first
  `set_setting`.

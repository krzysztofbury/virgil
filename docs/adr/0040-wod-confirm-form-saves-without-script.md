# 0040: The WOD confirm form saves without script

## Context

`POST /training/wod/confirm` (`confirm_wod` in `app/routers/training.py`) is
the only route that writes `training_entries`. A plain-HTML log form used to
exist beside it; it no longer does, so anything that keeps the confirm form
from rendering or submitting correctly means no way to record a workout at
all. Two failures did that:

- The form was rendered only when the parser returned rows, so a parse failure
  (an LLM outage) left no form, silently freezing weekly volume and PBs.
- `entry_count` existed only through an Alpine `:value` binding. Alpine is a
  separate script; when it did not run, the field was missing, and
  `confirm_wod` reads `for i in range(entry_count)`, so every set typed was
  lost. The same loop silently drops rows Alpine added if the binding is
  stale. Alpine is now vendored (`app/static/vendor/`), but a script can still
  fail to load or run.

The confirm screen also used to carry four copies of the row markup (a parsed
row, an unmatched row, a seed row and the Alpine template row), each with its
own index arithmetic and each rendering the whole exercise library into a flat
`<select>`.

## Decision

- The form renders whenever there is a row to render. On a parse failure the
  router seeds blank rows (`SEED_ROWS_ON_PARSE_FAILURE`), and none when there
  is no vocabulary: a select whose only option is "skip" cannot write anything.
- `entry_count` carries both a server-rendered `value` and the Alpine
  `:value` binding, and the form's submit handler (`syncCount`) sets the count
  again at submit. The static value is right whenever Alpine has added no rows,
  which is exactly when the binding is absent; the submit handler is a no-op
  when the binding worked and a save when it did not. Neither half is removed.
- The router owns the row numbering (`_confirm_rows`): one numbered list holds
  parsed entries, unmatched names and seed rows, so the template does no index
  arithmetic.
- `app/templates/partials/wod_row.html` keeps two macros that are not copies:
  `server_row` numbers its fields from the row model, `alpine_row` binds its
  field names to an `x-for` index. Both draw their options from one `options`
  macro, so the picker exists once.
- The submitted control is always the native `<select>`, grouped by section
  with `<optgroup>`, so it works without Alpine and can only submit an exact
  library name. A free-text input was rejected: a typo would reach
  `resolve_movement()` and create a junk movement. The search box above it is
  progressive enhancement: it hides options that match neither the name nor a
  tag, and submits nothing itself.

## Consequences

- A parse failure or a script that did not run costs convenience (search,
  adding rows), never the ability to save a set.
- A change to `entry_count`, the row numbering or the picker touches the
  router and both macros together.

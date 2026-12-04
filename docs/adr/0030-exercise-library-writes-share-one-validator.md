# 0030: Exercise library writes share one validator

## Context

The exercise library is written from two surfaces: the REST API
(`app/routers/api.py`, also reached over MCP) and Settings
(`app/routers/settings.py`). Each once carried its own section, metric,
duplicate, rename and builtin checks, and the two drifted apart. CrossFit rows
(tagged `crossfit`, migration 019) are also the WOD parser's closed prompt
vocabulary (`canonical_movements` in `app/services/wod_parser.py`), so a
library edit changes what the parser may recognise in a future note.

## Decision

- Every library write goes through `validate_library_write` in
  `app/library_validation.py`, the one place that accepts or refuses it. The
  API translates a `LibraryWriteError` into `HTTPException(exc.status,
  exc.message)`; Settings renders the same decision as an `?err=` redirect.
  Neither router re-implements a check.
- Builtin (seeded) rows can only be archived or restored, never edited or
  deleted, so app upgrades that reseed them stay clean.
- Renaming does not narrow the parser's vocabulary (the parser reads whatever
  name is current), and a rename that would orphan logged training history is
  refused by the validator's rename guard.
- Tags live in `exercise_library_tags` and sit outside the validator: they
  are free-form labels, not identity or vocabulary, so a builtin row accepts a
  tags-only change. The rest of a request still reaches the validator, so a
  PATCH that mixes `tags` with a frozen field (name, section, metric, reps,
  notes, sets) on a builtin row is refused in full and its tags do not land.
- A Settings form tells an absent field (keep it) from an explicit blank
  (clear it), although FastAPI treats empty optional form strings as absent.

## Consequences

- A new library check is added once, in the validator, and both surfaces
  apply it.
- Editing section or metric, or deleting a CrossFit row, changes what the WOD
  parser can recognise; a client tags a builtin row in its own request.

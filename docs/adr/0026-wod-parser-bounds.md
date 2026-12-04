# 0026: The WOD parser's size bounds

## Context

The WOD parser (`app/services/wod_parser.py`) sends the movement vocabulary to
a paid model and shows its answer on a confirm screen
(`app/routers/training.py`). Both ends can grow without a bound.

## Decision

- **Vocabulary.** The whole vocabulary goes into the system prompt.
  `POST /api/library` is agent-callable, and an agent looping on
  `add_exercise` is exactly what an MCP-writable dictionary invites; every
  extra row is paid for on every later parse, until the prompt passes the
  model's context window and every parse fails. `MAX_LIBRARY_MOVEMENTS = 500`
  fails loudly well before that. When it was set, the library held 73 active
  rows (77 before migration 019 merged four same-name duplicates).
- **Parsed rows.** The confirm screen refuses a submission above
  `MAX_CONFIRM_ENTRIES`, and that refusal costs the user the whole form. The
  parser therefore truncates at `MAX_PARSED_ENTRIES` (200), which a test pins
  to the confirm screen's limit: 200 rows the user can save beat 250 they can
  only discard. The number cut is returned as `dropped` and shown, since a
  silent truncation reads as "this is everything you did".
- **Unmatched rows.** `unmatched` names occupy confirm rows too, so the total
  is bounded, and `unmatched` is cut first: an unmatched name carries no
  numbers, so it is the cheaper row to lose. Bounding entries alone left the
  form unsavable by another route.

## Consequences

- Raising either limit means raising the confirm screen's with it.

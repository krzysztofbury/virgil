# 0032: WOD capture and confirm never lose the note

## Context

A WOD note is captured on `/training`, parsed by a paid LLM job on the worker
(see [0001](0001-paid-llm-calls-run-once.md)), and reviewed on the confirm
screen (`/training/wod/confirm/{id}`) before its entries are written. The
pending parse lives in `training_sessions.wod_parsed`. Double submits, F5,
bfcache replays, stale tabs, corrupt stored values and LLM output past the
form's bounds have each stranded a session or put the raw note at risk.

## Decision

- **One capture per click.** `GET /training` mints a capture token per
  rendered page; a double submit, F5 or bfcache replay carries the same token
  and the unique index refuses the second row. That refusal is a decision:
  the replay is sent to the first session's confirm screen. When no session
  owns the refused token, the cause is something else and no second session is
  written on a guess.
- **Manual entry survives a failed parse.** When the parser produced nothing
  to review, the confirm screen offers several server-rendered blank rows. One
  row was not a manual-entry path: a WOD is never a single set of one
  movement. The add-row buttons are Alpine, loaded deferred from a CDN with no
  vendored fallback, so these rows are the only manual entry that survives the
  script not arriving. Blank rows cost nothing: an empty movement resolves to
  None and is skipped, like the skip option.
- **The confirm GET never fails for good.** A stored parse that is corrupt JSON
  or valid JSON but not an object is cleared on the GET, a deliberate write: it
  is idempotent, repairs local corruption and touches only a value that could
  never be read. Leaving it armed kept the session flagged "Finish" behind a
  link that redirected back, and the only escape, deleting the session, takes
  the raw note with it. A library grown past the vocabulary bound (through
  `POST /api/library`) degrades to an empty picker with the error shown.
- **Discard is always reachable.** "Discard this parse" is the supported way
  to keep the note with no entries; without it, "I reviewed this and want none
  of it" is indistinguishable from "nothing resolved". It is checked before
  every field check, because the parser bounds no reps, weight or duration and
  an out-of-range value rendered back into the form would otherwise refuse
  every submission, discard included (`formnovalidate` only skips the
  browser's check). Discard is conditioned on a pending parse for that id, so
  a stale tab cannot silently discard a parse the user never saw.
- **Consume once, re-arm on nothing.** The confirm POST reads the pending parse,
  then clears it with a conditional UPDATE; a rowcount other than 1 (unknown
  session or a replay) redirects without writing. When no row resolves to a
  movement, the parse is put back (`WHERE wod_parsed IS NULL`) and the user is
  told, since the confirm GET leaves a session with a NULL parse. The guard is
  the write's own postcondition (no resolved rows), not a proxy checked before
  the consume: a name can fail to resolve even when given, for example an
  archived library row never logged before. Re-arming keeps the confirm
  idempotent, and the code asserts the pending value was read, since that read
  runs in autocommit.
- A named movement that does not resolve is reported, unlike a blank skip.

## Consequences

- A user can always reach a confirm screen that saves, discards or explains,
  and the raw note is never deleted to escape a stuck parse.
- New confirm-screen checks go after the discard branch and must not turn a
  stored value into a lasting 500.

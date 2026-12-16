# 0049: Device workouts in the training log

## Context

Oura and Garmin workouts sync into `wearable_workouts` (ADR 0047), but the
training log (`training_sessions` and their sets) held only what the user
logged by hand. A swim recorded on the watch fed experiments and the wearables
page, yet the training page, the weekly count in `/api/summary` and the
training tools over REST and MCP did not know it happened (#362). The user
also logs some sessions by hand, so copying device workouts in blindly would
count one strength session twice, and a sync that rewrites the log would undo
the user's corrections.

## Decision

- **One link row per device workout.** `training_device_links` (migration
  043) names the workout by `(source, source_id)` and the session it is in.
  `origin` says whether the device created the session (`imported`) or joined
  one the user logged by hand (`linked`). The row holds the device's data as
  last synced (activity, times, duration, distance, calories, heart rate,
  training effect and load, RPE, feel), so a reader needs no second table and
  an edited session keeps the data it was edited with. A session gets no
  invented sets, so weekly volume, Personal Bests and the exercise library
  are unchanged by a device session.
- **Main device only.** Only the workouts of `effective_primary_source`
  (Oura while no main device is set) reach the log, as for experiments. A
  date that already holds a link from the other device is not fed by the main
  one, so switching the main device neither logs a workout twice nor rewrites
  or removes what was imported before.
- **Same kind links, another kind is its own session.** Hand-logged sessions
  are gym work (WODs and sets of library movements), so a device workout links
  to one only when its activity is gym work: strength training, HIIT,
  CrossFit, circuit or functional training, indoor cardio and their
  spellings (`app/services/device_training.py` `GYM_ACTIVITIES`). A run, a
  swim, a ride or a walk always becomes its own session. Links are one to one:
  on one date the earliest-starting gym workout joins the hand-logged session
  with the lowest id that has no link yet, and a gym workout left over gets
  its own session. An untouched gym import with no sets moves onto a session
  the user logs by hand on its date later, and the import is removed, because
  the hourly sync usually brings the workout before the user writes it down.
- **The device updates a session until the user edits it.** Each sync
  refreshes an untouched import's date and duration and the device data of
  every untouched link. Any change the user makes to a session (date,
  duration, notes or sets, over the web or the REST API) sets `edited`, and
  no later sync changes that session or its device data.
- **A deleted session stays deleted.** `session_id` is `ON DELETE SET NULL`,
  so deleting a session by any path leaves the link without a session, and a
  link without a live session is never fed again, by the hourly sync or the
  90-day reconnect backfill. A link whose session id names no row counts as
  deleted too, for a database that once ran without foreign keys.
- **Reconcile everything on every sync.** The feed runs after each Oura and
  Garmin sync over all of the main device's workouts, not only the synced
  window. The first sync after an upgrade is therefore the backfill, a failed
  feed catches up on the next sync, and running it again changes nothing. It
  runs in its own transaction after the wearable rows are committed, and a
  failure is logged and rolled back without failing the sync.

## Consequences

- `/api/training`, `/api/training/detail`, `/api/training/sessions/{id}` and
  their MCP tools return `device` for a session with a device workout, null
  otherwise. `GET /api/wearables/workouts` and the MCP tool
  `get_wearable_workouts` read the workouts themselves, with the neutral
  column names and the `training_session_id` each one is in.
- Data exports carry `training_device_links`, deleted markers included. An
  export made before migration 043 imports with no links, and the next sync
  links or imports its device workouts again by the rules above.
- A hand-logged session the user means as a run is still treated as gym work,
  so a run from the device becomes a second session beside it. Every workout
  the main device records reaches the log, including walks Oura detects on
  its own; deleting such a session keeps it out.
- Virgil never writes back to Oura or Garmin, and a workout the device later
  removes leaves its session in the log.

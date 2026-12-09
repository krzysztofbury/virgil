# 0047: Wearable data is source-neutral

## Context

Oura was the only wearable, so its data lived in Oura-shaped tables
(`oura_daily`, `oura_monthly`, `oura_workouts`). Garmin is the second device
(#57). Garmin has no self-serve API: the only way to read an account's data
without an approved business partnership is to sign in as the user. Two devices
on one account also raise the question of which one a page shows when both
have data for the same day.

## Decision

- **Source-neutral tables.** Migration 041 replaces the Oura tables with
  `wearable_daily`, `wearable_monthly`, `wearable_workouts` and
  `wearable_fitness`. Every row names its `source` (`oura`, `garmin`). A
  metric that means the same thing on both devices shares a column; one that
  only looks alike gets its own (Garmin's body battery is not Oura's
  readiness). A column's name fixes its unit, so Oura's stress seconds are
  stored as minutes in `stress_*_min`. Workouts keep the device's id in
  `source_id`, because `experiment_entries.source_ref` names it and
  `uq_entry_source` deduplicates on it. The migration copies every Oura row
  with `source = 'oura'` and drops the old tables; it is one-way like every
  migration (ADR 0021).
- **Primary source.** A reader that shows one value per day (dashboard,
  briefing, baselines, REST "today", MCP) uses the account's primary source,
  set in Settings > Integrations, and falls back to the other source's row
  when the primary has none for that day or none is set. Both rows are always
  kept. The fallback is per row, never per column, and a card says which
  device its row came from when it is not the primary one. Baselines and
  trends compare a value only with earlier days of the same source, because
  the devices score on different scales. Only the primary source's workouts
  feed experiments, and changing the primary source does not rewrite entries
  already added.
- **Garmin through an unofficial library.** Virgil signs in to Garmin Connect
  with `python-garminconnect`, using the user's email, password and, when
  asked, an MFA code, and then keeps only the OAuth token bundle, encrypted
  like Oura's tokens. The password is never stored. The official Garmin
  Health API was not chosen because access is limited to approved business
  partners, and an external pusher was not chosen because syncing would stop
  whenever that machine is off.

## Consequences

- The setting is `wearable_primary_source` (#330). While it is unset, Oura
  comes first, so an account with one device sees no change and no choice.
  A date that already holds experiment entries from one device is not fed
  by the other after a switch, so the switch cannot double those minutes.
- `/api/oura/today` and `/api/summary` keep the pre-041 Oura field names and
  stress seconds for existing API and MCP callers.
- `/api/wearables/today` and the MCP tool `get_wearable_stats` (#335) return
  the newest date's row from the primary source, else the other source's row
  for that date, with the neutral column names; `?source=` asks for one
  device's newest row and never falls back.
- An export made before migration 041 still imports: its `oura_*` tables load
  at their own schema version and the migration moves them.
- Garmin's terms do not sanction the library, and Garmin can break its sign-in
  at any time, which is why Garmin ships labelled Beta. A token refusal stops
  that account's sync until the user reconnects (about every six months); a
  rate limit backs off that account only. A Garmin outage must never affect
  the Oura integration or another account.
